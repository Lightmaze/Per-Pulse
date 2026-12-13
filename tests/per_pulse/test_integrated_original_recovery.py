"""Recover a large saved source through actual HTTP continuations and write a result.

World, Kernel, history, file effects and cold restarts are real. The model
transport is explicitly synthetic and accumulates only the pages it receives.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import hashlib
import json

import httpx

from per_pulse.service import PageService
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from test_tool_history import activate


def test_large_original_read_to_durable_result_after_cold_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("PER_PULSE_RECALL_INTEGRATION_KEY", "synthetic-credential")
    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "16000")
    opening = "Original field observations:\n" + "山川风雨🌍\n" * 1100
    followup = "Recover the original observations and write their digest to a file."
    parts, source_ids, offsets, requests = [], [], [], []
    original_id = None
    shortened = False
    done = False

    def response(delta, finish):
        chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
            content="".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n")

    def tool(name, arguments):
        return response({"tool_calls": [{"index": 0, "id": f"recall-{len(requests)}",
            "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]},
            "tool_calls")

    def handler(request):
        nonlocal shortened, done
        messages = json.loads(request.content)["messages"]
        requests.append(messages)
        current = max(i for i, row in enumerate(messages) if row["role"] == "user")
        task = messages[current]["content"]
        if task == opening:
            return response({"content": "Original source saved."}, "stop")
        assert task == followup, task
        results = [json.loads(m["content"]) for m in messages[current + 1:] if m["role"] == "tool"]
        if not results:
            return tool("read_history", {"message_id": original_id, "role": "user", "offset": 0})
        result = results[-1]
        assert result["status"] == "succeeded", result
        output = result["output"]
        if output.get("kind") != "historical_reference":
            assert len("".join(parts)) == len(opening)
            done = True
            return response({"content": "The source digest file is ready."}, "stop")
        assert output["source"]["message_id"] == original_id
        assert output["total_chars"] == len(opening)
        assert output["offset"] == sum(map(len, parts))
        piece = output["content"]
        assert piece and piece == opening[output["offset"]:output["offset"] + len(piece)]
        offsets.append(output["offset"])
        source_ids.append(output["source"]["message_id"])
        parts.append(piece)
        shortened |= output.get("context_window", {}).get("state") == "historical_page_shortened_for_request"
        if output["next_offset"] is not None:
            assert output["next_offset"] == sum(map(len, parts))
            return tool("read_history", {"message_id": original_id, "role": "user",
                                         "offset": output["next_offset"]})
        digest = hashlib.sha256("".join(parts).encode("utf-8")).hexdigest()
        return tool("mutate_file", {"path": "original-digest.txt", "expected_digest": None,
                                    "content": digest + "\n"})

    def factory(_scope):
        return ChatHTTPModelAdapter(ChatHTTPConfig("https://fixture.invalid/chat/completions",
            "native-recall-fixture", credential_env="PER_PULSE_RECALL_INTEGRATION_KEY"),
            transport=httpx.MockTransport(handler))

    def open_pages():
        return PageService(tmp_path, model_factory=factory, allow_workspace_actions=True,
                           auto_apply_edits=True, posture=False)

    pages = open_pages()
    try:
        created = pages.create_page("Original field observations", opening)
        page = created["page"]["id"]
        original_scope, _ = activate(pages, page, event_id=created["initialMessageId"])
        store = pages.runtime.kernel_service.store
        original = next(row for row in store.transcript_rows(original_scope) if row["role"] == "user")
        assert original["content"] == opening
        original_id = original["message_id"]
    finally:
        assert pages.runtime.close().clean

    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "1024")
    pages = open_pages()
    try:
        current, _ = activate(pages, page, text=followup)
        store = pages.runtime.kernel_service.store
        assert done and shortened
        assert "".join(parts) == opening
        assert len(offsets) >= 2 and offsets == sorted(set(offsets))
        assert set(source_ids) == {original_id}
        actions = store.actions_for_turn(current)
        assert [a.tool_name for a in actions] == ["read_history"] * len(parts) + ["mutate_file"]
        expected = hashlib.sha256(opening.encode("utf-8")).hexdigest() + "\n"
        assert (tmp_path / "workspace" / "original-digest.txt").read_text() == expected
        assert any(row["content"] == opening for row in store.transcript_rows(original_scope))
        saved = [json.loads(row["content"])["output"] for row in store.transcript_rows(current)
                 if row["role"] == "tool"]
        original_receipts = [item for item in saved if item.get("kind") == "historical_reference"]
        assert len(original_receipts) == len(parts)
        assert any(len(item["content"]) > len(piece) for item, piece in zip(original_receipts, parts))
    finally:
        assert pages.runtime.close().clean

    pages = open_pages()
    try:
        assert (tmp_path / "workspace" / "original-digest.txt").read_text() == expected
        store = pages.runtime.kernel_service.store
        assert any(row["content"] == opening for row in store.transcript_rows(original_scope))
        assert [a.tool_name for a in store.actions_for_turn(current)] == ["read_history"] * len(parts) + ["mutate_file"]
    finally:
        assert pages.runtime.close().clean
