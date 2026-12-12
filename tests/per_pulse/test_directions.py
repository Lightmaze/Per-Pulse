"""Direction revisions across real page, World, Kernel and HTTP boundaries."""
from __future__ import annotations

import json
from uuid import uuid4

import httpx

from material_fixture import MaterialFixture
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from test_pulse_integration import client_for, eventually, page, view, assistant_count


def identity(client):
    boot = client.get("/api/bootstrap").json()
    return {"X-Per-Pulse-World": boot["workspaceId"],
            "X-Per-Pulse-Service-Instance": boot["serviceInstanceId"]}


def edit(page_ids, text, previous=None, source=None):
    return {"requestId": uuid4().hex, "id": previous and previous["id"],
            "version": previous["version"] if previous else 0,
            "text": text, "pageIds": page_ids, "source": source}


def test_atomic_membership_source_conflicts_and_history(tmp_path):
    with client_for(tmp_path, model_factory=None) as c:
        a, b = page(c, "Music", "PRIVATE"), page(c, "Story", "One day in winter")
        h = identity(c)
        src = {"pageId": a, "messageId": view(c, a)["messages"][0]["id"]}
        def save(body):
            return c.post("/api/directions", json=body, headers=h)
        first = edit(["home", a], "Follow the river.", source=src)
        assert c.post("/api/directions", json=first).status_code == 409
        assert save(dict(first, source=dict(src, pageId=b))).status_code == 404
        assert save(dict(first, pageIds=[a, "unknown"])).status_code == 404
        v1 = save(first).json()
        assert v1["version"] == 1 and save(first).json() == v1
        assert save(dict(first, text="Conflicting")).status_code == 409
        assert save(edit([b, a], "Do not replace another group.")).status_code == 409
        v2 = save(edit([b], "Follow the ice.", v1)).json()
        assert save(edit([b], "Stale tab", v1)).status_code == 409
        assert save(first).json() == v2
        assert save(edit([a], "A second independent project")).status_code == 200
        assert save(edit([], "Finished", v2)).json()["pageIds"] == []
        path = "/api/directions/" + v1["id"]
        assert c.get(path, headers=h, params={"before": 3}).json() == [v2, v1]
        assert all(len(view(c, key)["messages"]) == 1 for key in (a, b))
    with client_for(tmp_path, model_factory=None) as c:
        assert c.get(path, headers=h).status_code == 409
        assert c.get(path, headers=identity(c)).json()[-1] == v1


def test_real_next_decision_reads_one_revision_after_restart_and_pressure(tmp_path, monkeypatch):
    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "2048")
    monkeypatch.setenv("DIRECTION_TEST_KEY", "synthetic")
    requests = []
    def factory(scope):
        def respond(request):
            rows = json.loads(request.content)["messages"]
            requests.append(rows)
            return MaterialFixture.response("Draft " + "example " * 500)
        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "test", credential_env="DIRECTION_TEST_KEY",
        ), transport=httpx.MockTransport(respond))
    def wait(key, n):
        eventually(lambda: view(c, key), lambda v: assistant_count(v) == n)
    def send(key, n):
        assert c.post(f"/api/pages/{key}/messages", json={"content": "Another pass."}).status_code == 202
        wait(key, n)
        return "\n".join(m["content"] for m in requests[-1])
    with client_for(tmp_path, model_factory=factory) as c:
        a = page(c, "Sound", "PRIVATE_SOUND")
        wait(a, 1)
        b = page(c, "Story", "PRIVATE_STORY")
        wait(b, 1)
        v1 = c.post("/api/directions", headers=identity(c),
                    json=edit([a, b], "Use a train.")).json()
        assert len(requests) == 2
        assert "Use a train." in send(a, 2)
        assert "PAGE_DIRECTION_JSON" not in send("home", 1)
        assert c.post("/api/directions", headers=identity(c),
                      json=edit([a, b], "Use the ice.", v1)).status_code == 200
    with client_for(tmp_path, model_factory=factory) as c:
        for key, n, private in [(b, 2, "PRIVATE_SOUND"), (a, 3, "PRIVATE_STORY")]:
            body = send(key, n)
            assert body.count("Use the ice.") == 1 and "Use a train." not in body and private not in body
            assert '"version":2' in body
        route = "/api/directions/" + v1["id"] + "/results"
        current = c.get(route, params={"version": 2}, headers=identity(c)).json()
        previous = c.get(route, params={"version": 1}, headers=identity(c)).json()
        for key in (a, b):
            row = next(r for r in current if r["pageId"] == key)
            answers = [m["id"] for m in view(c, key)["messages"] if m["role"] == "assistant"]
            assert row["after"]["messageId"] == answers[-1]
            assert row["before"]["messageId"] == answers[-2]
            assert row["after"]["longer"]
            earlier = next(r for r in previous if r["pageId"] == key)
            assert earlier["after"] == (row["before"] if key == a else None)


def test_result_shelf_is_bounded_read_only_and_checks_the_service(tmp_path):
    with client_for(tmp_path, model_factory=None) as c:
        a = page(c, "Outline", "Do not treat a request as an answer")
        h = identity(c)
        url = "/api/work-results"
        assert c.get(url, params={"pages": [a]}).status_code == 409
        assert c.get(url, params={"pages": [a] * 13}, headers=h).status_code == 422
        assert c.get(url, params={"pages": [a, "unknown"]}, headers=h).status_code == 404
        result = c.get(url, params={"pages": [a, a, "home"]}, headers=h).json()
        assert [row["pageId"] for row in result] == [a, "home"]
        assert all(not r["artifacts"] and r["reply"] is None for r in result)
        assert len(view(c, a)["messages"]) == 1
    with client_for(tmp_path, model_factory=None) as c:
        assert c.get(url, params={"pages": [a]}, headers=h).status_code == 409
        files = f"/api/pages/{a}/artifacts"
        for path in (files, files + "/earlier", files + "/earlier/download"):
            assert c.get(path, headers=h).status_code == 409
        assert c.get(files, headers=identity(c)).status_code == 200
        assert c.get(files).status_code == 200


def test_direction_changed_during_a_request_reaches_next_tool_round(tmp_path, monkeypatch):
    from threading import Event
    entered, resume = Event(), Event()
    requests = []
    monkeypatch.setenv("DIRECTION_TEST_KEY", "synthetic")
    def factory(scope):
        def respond(request):
            rows = json.loads(request.content)["messages"]
            requests.append(rows)
            if len(requests) == 1:
                entered.set()
                assert resume.wait(timeout=8)
                return MaterialFixture.response(tool="read_file", arguments={"path": "notes.txt"})
            return MaterialFixture.response("A changed answer")
        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "test", credential_env="DIRECTION_TEST_KEY",
        ), transport=httpx.MockTransport(respond))
    with client_for(tmp_path, model_factory=factory, allow_workspace_actions=True) as c:
        h = identity(c)
        v1 = c.post("/api/directions", headers=h, json=edit(["home"], "The old plan")).json()
        assert c.post("/api/pages/home/messages", json={"content": "Review my notes"}).status_code == 202
        try:
            assert entered.wait(timeout=5)
            change = c.post("/api/directions", headers=h, json=edit(["home"], "The new plan", v1))
            assert change.status_code == 200
        finally:
            resume.set()
        eventually(lambda: view(c, "home"), lambda v: assistant_count(v) == 1)
        assert len(requests) == 2
        assert "The old plan" in str(requests[0]) and "The new plan" not in str(requests[0])
        assert "The new plan" in str(requests[1]) and "The old plan" not in str(requests[1])
        assert any(r["role"] == "tool" for r in requests[1])
        result, = c.get("/api/work-results", params={"pages": ["home"]}, headers=h).json()
        assert result["reply"]["text"] == "A changed answer"


def test_excerpt_sources_survive_restart_and_retries_cannot_redirect(tmp_path):
    with client_for(tmp_path, model_factory=None) as c:
        a, b = page(c, "Music", "One"), page(c, "Story", "Two")
        def first(key):
            return view(c, key)["messages"][0]["id"]
        a_id, b_id = first(a), first(b)
        body = {"requestId": uuid4().hex, "content": "Compare these",
                "references": [{"targetPageId": a, "targetMessageId": b_id, "label": "Music"}]}
        url = "/api/pages/home/messages"
        assert c.post(url, json=body).status_code == 404
        body["references"][0]["targetMessageId"] = a_id
        assert c.post(url, json=body).status_code == 202
    with client_for(tmp_path, model_factory=None) as c:
        assert c.post(url, json=body).status_code == 202
        del body["references"][0]["targetMessageId"]
        assert c.post(url, json=body).status_code == 409
        message, = view(c, "home")["messages"]
        ref, = message["references"]
        assert (ref["targetPageId"], ref["targetMessageId"]) == (a, a_id)
