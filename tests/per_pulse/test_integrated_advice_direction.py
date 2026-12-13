"""Native source recovery under changing direction and continuing advice.

The provider and additional advisor are explicit fixtures. Source history,
direction revisions, tool actions, report delivery and restart are native.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import hashlib
import json
from uuid import uuid4

import httpx

from per_pulse.service import PageService
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.core.turn_advice import TurnAdvice
from test_tool_history import activate


def test_changing_advice_and_direction_do_not_block_original_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("PER_PULSE_ADVICE_INTEGRATION_KEY", "synthetic-credential")
    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "64000")
    original = "".join(f"{i:05d}:测量🌍\n" for i in range(2600))
    task = "Recover the original observations and deliver a verified digest."
    first_direction = "Initial direction: prepare the observations."
    final_direction = "Revised direction: deliver the verified digest."
    parts, requests, observed_offsets = [], [], []
    source_id = None
    revision = None
    done = False
    omissions = 0

    def stream(delta, finish):
        chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
            content="".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n")

    def tool(identity, name, args):
        return stream({"tool_calls": [{"index": 0, "id": identity, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}]}, "tool_calls")

    def handler(request):
        nonlocal revision, done, omissions
        messages = json.loads(request.content)["messages"]
        current = max(i for i, m in enumerate(messages) if m["role"] == "user")
        instruction = messages[current]["content"]
        if instruction == original:
            return stream({"content": "Original observations saved."}, "stop")
        assert instruction == task, instruction
        round_index = len(requests)
        requests.append(messages)
        text = "\n".join(m["content"] for m in messages if isinstance(m.get("content"), str))
        assert f"Integration contribution {round_index}." in text
        assert "Integration initial presentation preference." in text
        if round_index == 0:
            assert text.count(first_direction) == 1 and final_direction not in text
            revision = pages.directions.revise(key=revision["id"], version=revision["version"],
                text=final_direction, page_ids=[page, "home"], source=None, request_id=uuid4().hex)
            return tool("source-0", "read_history", {"message_id": source_id,
                "role": "user", "offset": 0, "max_chars": 2400})
        assert text.count(final_direction) == 1 and first_direction not in text
        if "Earlier completed-round advice is omitted" in text:
            omissions += 1
        latest = next(m for m in reversed(messages[current+1:]) if m["role"] == "tool")
        result = json.loads(latest["content"])
        assert result["status"] == "succeeded", result
        if latest["tool_call_id"] == "report-digest":
            done = True
            return stream({"content": "The verified digest is delivered."}, "stop")
        if latest["tool_call_id"] == "write-digest":
            return tool("report-digest", "work", {"op": "report", "kind": "result",
                "note": "The verified digest is ready.", "artifact_path": "verified-digest.txt"})
        output = result["output"]
        assert output["kind"] == "historical_reference", output
        assert output["source"]["message_id"] == source_id
        assert output["offset"] == sum(map(len, parts))
        piece = output["content"]
        assert piece and piece == original[output["offset"]:output["offset"] + len(piece)]
        observed_offsets.append(output["offset"])
        parts.append(piece)
        offset = output["next_offset"]
        if offset is not None:
            assert offset == sum(map(len, parts))
            return tool(f"source-{round_index}", "read_history", {"message_id": source_id,
                "role": "user", "offset": offset, "max_chars": 2400})
        assert len("".join(parts)) == len(original)
        digest = hashlib.sha256("".join(parts).encode("utf-8")).hexdigest()
        return tool("write-digest", "mutate_file", {"path": "verified-digest.txt",
            "expected_digest": None, "content": digest + "\n" + final_direction + "\n"})

    def factory(_scope):
        return ChatHTTPModelAdapter(ChatHTTPConfig("https://fixture.invalid/chat/completions",
            "continuing-advice-fixture", credential_env="PER_PULSE_ADVICE_INTEGRATION_KEY"),
            transport=httpx.MockTransport(handler))

    def open_pages(with_advice=False):
        service = PageService(tmp_path, model_factory=factory, allow_workspace_actions=True,
                              auto_apply_edits=True, posture=False)
        if with_advice:
            kernel = service.runtime.kernel_service
            previous = kernel._turn_advisor_factory

            class RoundAdvisor:
                continues = True

                def __init__(self, store, wrapped):
                    self.store, self.wrapped = store, wrapped

                def advise(self, request, *, cancel_event):
                    contribution = self.wrapped.advise(request, cancel_event=cancel_event) if self.wrapped else None
                    index = self.store.next_model_round_index(request.scope)
                    context = f"Integration contribution {index}. " + "Use current observations to choose next action. " * 12
                    if not index:
                        context += "\nIntegration initial presentation preference."
                    if contribution and contribution.context:
                        context += "\n" + contribution.context
                    return TurnAdvice(context=context, receipt=dict(contribution.receipt) if contribution else {})

            def make_advisor(store, adapter, scope):
                wrapped = previous(store, adapter, scope) if previous else None
                return RoundAdvisor(store, wrapped)

            kernel._turn_advisor_factory = make_advisor
        return service

    pages = open_pages()
    try:
        created = pages.create_page("Original observations", original)
        page = created["page"]["id"]
        source_scope, _ = activate(pages, page, event_id=created["initialMessageId"])
        store = pages.runtime.kernel_service.store
        saved = next(r for r in store.transcript_rows(source_scope) if r["role"] == "user")
        assert saved["content"] == original
        source_id = saved["message_id"]
    finally:
        assert pages.runtime.close().clean

    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "1024")
    pages = open_pages(with_advice=True)
    try:
        revision = pages.directions.revise(key=None, version=0, text=first_direction,
            page_ids=[page, "home"], source=None, request_id=uuid4().hex)
        current, _ = activate(pages, page, text=task)
        assert done and omissions
        assert "".join(parts) == original
        assert observed_offsets == sorted(set(observed_offsets))
        assert revision["version"] == 2
        store = pages.runtime.kernel_service.store
        actions = store.actions_for_turn(current)
        assert [a.tool_name for a in actions] == ["read_history"] * len(parts) + ["mutate_file", "work"]
        expected = hashlib.sha256(original.encode("utf-8")).hexdigest() + "\n" + final_direction + "\n"
        assert (tmp_path / "workspace" / "verified-digest.txt").read_text() == expected
        assert sum("Integration contribution" in r["content"] for r in store.transcript_rows(current)
                   if r["role"] == "system") >= len(requests)
        pages.runtime._native_work.drain()
        report, = [r for r in pages.runtime.storage.native_work_requests(limit=32)
                   if r["arguments"]["op"] == "report"]
        assert report["status"] == "delivered"
        artifact, = pages.artifacts.snapshot(page)["artifacts"]
        home_result, = [r for r in pages.view("home")["messages"] if r["id"] == report["event_id"]]
        assert home_result["sourcePageId"] == page
        assert home_result["reportedArtifact"]["artifactId"] == artifact["id"]
        assert pages.artifacts.read(page, artifact["id"])["content"] == expected
    finally:
        assert pages.runtime.close().clean

    pages = open_pages()
    try:
        store = pages.runtime.kernel_service.store
        assert any(r["content"] == original for r in store.transcript_rows(source_scope))
        assert [a.tool_name for a in store.actions_for_turn(current)] == ["read_history"] * len(parts) + ["mutate_file", "work"]
        assert pages.directions.heads()[revision["id"]]["version"] == 2
        home_result, = [r for r in pages.view("home")["messages"] if r["id"] == report["event_id"]]
        assert home_result["reportedArtifact"]["artifactId"] == artifact["id"]
        assert pages.artifacts.read(page, artifact["id"])["content"] == expected
    finally:
        assert pages.runtime.close().clean
