"""A long page keeps working once its history outgrows the model's context.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.

The HTTP model transport is scripted and records each request; World/Kernel
persistence is real.
"""
from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient
import httpx

from per_pulse.app import create_app
from per_pulse.execution import PageExecution
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.core.context_window import OMITTED_NOTE

BUDGET = 2048
TURNS = 8


def test_older_turns_leave_the_request_but_stay_in_the_page(tmp_path, monkeypatch):
    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", str(BUDGET))
    monkeypatch.setenv("PER_PULSE_CONTEXT_KEY", "synthetic-test-credential")
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body["messages"])
        answer = f"Answer {len(requests)}: " + "detail " * 300
        events = [
            {"choices": [{"index": 0, "delta": {"content": answer}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]
        data = "".join("data: " + json.dumps(event) + "\n\n" for event in events) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=data)

    def factory(_scope):
        return ChatHTTPModelAdapter(
            ChatHTTPConfig("https://fixture.invalid/chat/completions", "context-fixture",
                           credential_env="PER_PULSE_CONTEXT_KEY"),
            transport=httpx.MockTransport(handler),
        )

    def replies(client, page_id):
        return [m for m in client.get(f"/api/pages/{page_id}").json()["messages"] if m["role"] == "assistant"]

    def wait_for(client, page_id, count):
        execution = PageExecution(client.app.state.pages.runtime)
        deadline = time.monotonic() + 20
        while len(replies(client, page_id)) < count:
            assert execution.snapshot(page_id)["status"] != "error", "a turn failed"
            assert time.monotonic() < deadline, "no reply"
            time.sleep(0.05)

    with TestClient(create_app(tmp_path, model_factory=factory), base_url="http://localhost") as client:
        opening = "OPENING: plan the field study. " + "context " * 200
        page_id = client.post("/api/pages", json={"title": "Study", "instruction": opening}).json()["page"]["id"]
        wait_for(client, page_id, 1)
        for index in range(2, TURNS + 1):
            sent = client.post(f"/api/pages/{page_id}/messages",
                               json={"content": f"Message {index}. " + "more " * 300})
            assert sent.status_code == 202, sent.text
            wait_for(client, page_id, index)

        assert len(replies(client, page_id)) == TURNS  # the page keeps everything
        last = requests[-1]
        contents = [message.get("content") or "" for message in last]
        assert any(content.startswith(OMITTED_NOTE) for content in contents)
        # Real persisted user turns have original addressable source IDs. The
        # ordinary long-running request exposes recent omitted user input,
        # rather than offering only a generic suggestion to search history.
        note = next(content for content in contents if OMITTED_NOTE in content)
        assert "Recent omitted user messages" in note
        source_entries = [json.loads(line) for line in note.splitlines()
                          if line.startswith('{"message_id":')]
        assert source_entries
        assert all(entry["message_id"] and entry["excerpt"]
                   and "Message " in entry["excerpt"] for entry in source_entries)
        assert all("Message 2." not in content for content in contents)
        assert any(content.startswith("OPENING:") for content in contents)
        assert any(content.startswith(f"Message {TURNS}.") for content in contents)
        assert not any(content.startswith("Message 2.") for content in contents)
        page_text = "".join(m["content"] for m in client.get(f"/api/pages/{page_id}").json()["messages"])
        assert len(page_text.encode("utf-8")) // 3 > 2 * BUDGET  # the whole history would not fit
        assert len("".join(contents).encode("utf-8")) // 3 <= BUDGET
        # A request that still fit had no note.
        assert OMITTED_NOTE not in [message.get("content") for message in requests[0]]



def test_reopened_work_reads_omitted_deliverable_and_returns_real_file(tmp_path, monkeypatch):
    """The later ordinary request selects a file using the actual saved task ending."""
    from material_fixture import MaterialFixture
    from per_pulse.service import PulseSettings
    from test_pulse_integration import client_for, eventually, page, view

    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "2048")
    monkeypatch.setenv("PER_PULSE_CONTEXT_KEY", "synthetic-test-credential")
    task = "Background: " + "reference material " * 100 + "FILE=corrected.txt; CONTENT=Verified result."
    active = False
    work_context = None
    recalled = []

    def factory(scope):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            if not active or scope.context_id != work_context:
                if any("FILE=" in (row.get("content") or "") for row in messages
                       if row["role"] == "user"):
                    return MaterialFixture.response("LONG_RESULT " + "x" * 9000)
                return MaterialFixture.response("Ready.")
            current = max(i for i, row in enumerate(messages) if row["role"] == "user")
            results = [json.loads(row["content"]) for row in messages[current + 1:]
                       if row["role"] == "tool"]
            if not results:
                note = next(row["content"] for row in messages
                            if row["role"] == "system" and OMITTED_NOTE in row["content"])
                entries = [json.loads(line) for line in note.splitlines()
                           if line.startswith('{"message_id":')]
                entry = next(item for item in entries if "FILE=" in item.get("end_excerpt", ""))
                assert all("FILE=" not in row["content"] for row in messages
                           if row["role"] == "user")
                return MaterialFixture.response(tool="read_history", arguments={
                    "role": "user", "message_id": entry["message_id"],
                    "offset": entry["end_offset"], "max_chars": 256,
                })
            assert all(result["status"] == "succeeded" for result in results), results
            if len(results) == 1:
                original = results[0]["output"]
                recalled.append(original)
                ending = original["content"].split("FILE=", 1)[1]
                path, content = ending.split("; CONTENT=", 1)
                return MaterialFixture.response(tool="mutate_file", sequence=1, arguments={
                    "path": path, "expected_digest": None, "content": content + "\n",
                })
            if len(results) == 2:
                return MaterialFixture.response(tool="work", sequence=2, arguments={
                    "op": "report", "kind": "result", "note": "Completed the original deliverable.",
                    "artifact_id": results[1]["output"]["action_request_id"],
                })
            return MaterialFixture.response("DELIVERABLE_RETURNED")

        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "omitted-task-fixture",
            credential_env="PER_PULSE_CONTEXT_KEY", max_retries=0),
            transport=httpx.MockTransport(respond))

    options = dict(model_factory=factory, pulse=PulseSettings(enabled=False), posture=False,
                   allow_workspace_actions=True, auto_apply_edits=True)

    def reply(client, work, marker):
        return eventually(lambda: view(client, work), lambda state:
            state["page"]["status"] == "idle" and any(
                row["role"] == "assistant" and marker in row["content"]
                for row in state["messages"]), timeout=20)

    with client_for(tmp_path, **options) as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        identity = (runtime.world_id, runtime.continuity_engram_id)
        work = page(client, "Later report", "Start.")
        work_context = "work:" + pages._front(work).center_id
        reply(client, work, "Ready.")
        sent = client.post(f"/api/pages/{work}/messages", json={"content": task})
        assert sent.status_code == 202, sent.text
        reply(client, work, "LONG_RESULT")

    active = True
    with client_for(tmp_path, **options) as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == identity
        sent = client.post(f"/api/pages/{work}/messages", json={"content": "Finish it."})
        assert sent.status_code == 202, sent.text
        settled = reply(client, work, "DELIVERABLE_RETURNED")
        original, = recalled
        assert original["source"]["role"] == "user"
        assert original["content"] == task[original["offset"]:]
        artifact, = pages.artifacts.snapshot(work)["artifacts"]
        assert artifact["path"] == "corrected.txt"
        assert pages.artifacts.read(work, artifact["id"])["content"] == "Verified result.\n"
        report = eventually(lambda: view(client, "home"), lambda state: any(
            (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"]
            for row in state["messages"]), timeout=20)
        returned = next(row for row in report["messages"]
                        if (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"])
        result_id = next(row["id"] for row in settled["messages"]
                         if row["role"] == "assistant" and "DELIVERABLE_RETURNED" in row["content"])
        assert (returned["sourcePageId"], returned["sourceMessageId"]) == (work, result_id)

    with client_for(tmp_path, **options) as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == identity
        assert pages.artifacts.read(work, artifact["id"])["content"] == "Verified result.\n"
        assert len(recalled) == 1
