"""A two-Work editorial handoff using a scripted model and real files."""
# Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
import json

import httpx

from material_fixture import MaterialFixture
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from test_artifacts import _approve, _wait
from test_directions import edit, identity
from test_pulse_integration import client_for, eventually, page, view, assistant_count


def test_direction_after_restart_guides_a_second_work_using_the_first_approved_file(tmp_path, monkeypatch):
    monkeypatch.setenv("DIRECTION_FILE_KEY", "local-fixture")
    recorded = []
    source = "A train arrives. A blue heron steps onto the ice.\n"
    def factory(scope):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            if "WORK_MATERIAL_JSON" in str(messages):
                return MaterialFixture.response("PASS")
            current = max(i for i, r in enumerate(messages) if r["role"] == "user")
            task = messages[current]["content"]
            results = [json.loads(r["content"]) for r in messages[current+1:] if r["role"] == "tool"]
            directions = [json.loads(r["content"].split("PAGE_DIRECTION_JSON\n", 1)[1])
                          for r in messages if r["role"] == "system" and "PAGE_DIRECTION_JSON\n" in r["content"]]
            recorded.append(directions)
            if "Write the source" in task and not results:
                return MaterialFixture.response(tool="mutate_file", arguments={
                    "path": "trail.txt", "expected_digest": None, "content": source})
            if "Edit the attached" in task:
                reference = json.loads(task.split("[Attached workspace materials]\n")[1].splitlines()[0])["files"][0]
                if not results:
                    return MaterialFixture.response(tool="reading", arguments={
                        "op": "open", "path": reference["path"], "expected_digest": reference["sha256"], "max_chars": 2000})
                if len(results) == 1:
                    passage = results[0]["output"]
                    assert passage["source"]["digest"] == reference["sha256"]
                    content = passage["content"]
                    if directions and directions[0]["text"] == "Open with the heron.":
                        content = content.split(". ", 1)[1]
                    return MaterialFixture.response(tool="mutate_file", sequence=1, arguments={
                        "path": "opening.txt", "expected_digest": None, "content": content})
            return MaterialFixture.response("Ready." if not results else "File produced.")
        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "test", credential_env="DIRECTION_FILE_KEY",
        ), transport=httpx.MockTransport(respond))

    def connect():
        return client_for(tmp_path, model_factory=factory, allow_workspace_actions=True)
    with connect() as c:
        a = page(c, "Draft", "Prepare a winter walk")
        b = page(c, "Edit", "Check the opening")
        for key in (a, b):
            eventually(lambda: view(c, key), lambda v: assistant_count(v) == 1)
        v1 = c.post("/api/directions", headers=identity(c), json=edit([a, b], "Begin at the station.")).json()
        assert c.post(f"/api/pages/{a}/messages", json={"content": "Write the source."}).status_code == 202
        service = c.app.state.pages
        _wait(service.execution, a, lambda v: bool(v["pendingActions"]))
        assert service.artifacts.snapshot(a)["artifacts"] == []
        action = _approve(service.execution, a)
        artifact, = service.artifacts.snapshot(a)["artifacts"]
        link = {"path": artifact["path"], "sha256": artifact["sha256"], "sourcePageId": a, "sourceArtifactId": action}
        material = c.post(f"/api/pages/{b}/materials/reference", json=link, headers=identity(c)).json()["material"]
        assert material["originArtifactId"] == action
        assert recorded[-1] == [{"version": 1, "text": "Begin at the station."}]
    with connect() as c:
        v2 = c.post("/api/directions", headers=identity(c), json=edit([a, b], "Open with the heron.", v1)).json()
        assert v2["version"] == 2
        start = len(recorded)
        assert c.post(f"/api/pages/{b}/messages", json={
            "content": "Edit the attached opening.", "materials": [material["id"]]}).status_code == 202
        service = c.app.state.pages
        next_action = _approve(service.execution, b)
        assert recorded[start:] == [[{"version": 2, "text": "Open with the heron."}]] * 3
        results = c.get("/api/work-results", params={"pages": [a, b]}, headers=identity(c)).json()
        assert [r["artifacts"][0]["id"] for r in results] == [action, next_action]
        final = results[1]["artifacts"][0]
        home = c.post("/api/pages/home/materials/reference", json={
            "path": final["path"], "sha256": final["sha256"], "sourcePageId": b,
            "sourceArtifactId": next_action}, headers=identity(c)).json()["material"]
        download = "/api/pages/home/materials/" + home["id"] + "/download"
        expected = b"A blue heron steps onto the ice.\n"
        assert c.get(download, headers=identity(c)).content == expected
        original, = list(tmp_path.rglob("trail.txt"))
        original.write_text("Unexpected replacement\n")
        assert c.get(f"/api/pages/{a}/artifacts/{action}").json()["state"] == "changed"
        assert c.post(f"/api/pages/{b}/materials/reference", json=link, headers=identity(c)).status_code == 409
        assert c.get(download, headers=identity(c)).content == expected
