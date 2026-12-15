"""A complete native reading observation should survive the next decision.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
import json

import pytest

from pulse_harness.core.continuity import ChapterIndex
from pulse_harness.core.context_window import estimate_tokens


def row(seq, role, content, **kwargs):
    return dict(transcript_seq=seq, role=role, content=content,
                item_id=f"item-{seq}", message_id=f"message-{seq}", **kwargs)


def batch(*, size=3400, tool="reading", status="succeeded", action="action-1",
          receipt_id="action-1", addressed=True, advice=True):
    calls = [{"name": tool, "tool_call_id": "call-1", "action_request_id": "action-1",
              "arguments": {"op": "open", "path": "source.txt"}},
             {"name": "inspect", "tool_call_id": "call-2", "action_request_id": "action-2",
              "arguments": {}}]
    payload = {"tool_call_id": "call-1", "action_request_id": action, "status": status,
               "output": {"kind": "pulse.reading-passage.v1", "receipt_id": receipt_id,
                          "content": "é" * size, "position": {"start_char": 0, "end_char": size,
                            "total_chars": size + 1}, "source": {"digest": "source-digest"},
                          "next": {"op": "continue", "receipt_id": receipt_id}}}
    rows = [row(1, "user", "Read the source and inspect its location."),
            row(2, "assistant", json.dumps({"tool_calls": calls}), tool_call_count=2),
            row(3, "tool", json.dumps(payload, ensure_ascii=False)),
            row(4, "tool", json.dumps({"tool_call_id": "call-2", "action_request_id": "action-2",
                "status": "succeeded", "output": {"path": "source.txt"}}))]
    if not addressed:
        rows[2].pop("message_id")
    if advice:
        rows.append(row(5, "system", "Use source coordinates.") | {"item_id": "turn-advice:round:1"})
    return rows


def test_cached_mixed_batch_preserves_full_reading_and_its_sibling_under_existing_allowance():
    rows = batch()
    original = [dict(r) for r in rows]
    index = ChapterIndex()
    index.extend(rows)
    result = index.compile(rows, 1024, auxiliary_tokens=100)
    assert rows[2] in result and rows[3] in result and rows[1] in result
    assert rows[-1] in result
    assert sum(map(estimate_tokens, result)) + 100 <= 1024 + 2048
    assert rows == original
    fresh = ChapterIndex()
    fresh.extend(original)
    assert fresh.compile(original, 1024, auxiliary_tokens=100) == result


@pytest.mark.parametrize("options", [dict(tool="inspect"), dict(status="failed"),
    dict(action="other"), dict(receipt_id="other"), dict(addressed=False)])
def test_nonmatching_result_is_not_given_reading_preference(options):
    from pulse_harness.core.continuity import _fresh_reading
    assert _fresh_reading(batch(**options)) == ()


def test_oversize_passage_uses_existing_durable_paging_without_inventing_position():
    rows = batch(size=9000)
    index = ChapterIndex()
    index.extend(rows)
    result = index.compile(rows, 1024)
    assert rows[2] not in result
    projected = next(r for r in result if r.get("message_id") == rows[2]["message_id"])
    window = json.loads(projected["content"])["output"]["context_window"]
    assert window["state"] == "saved_result_available_by_page"
    assert window["message_id"] == rows[2]["message_id"]
    assert rows[3] in result
    assert sum(map(estimate_tokens, result)) <= 1024 + 2048


def test_cross_work_reading_delivers_without_immediate_json_recall(tmp_path, monkeypatch):
    """Actual file effects and cold restart; model decisions are scripted HTTP."""
    import hashlib
    import httpx
    from material_fixture import MaterialFixture
    from per_pulse.service import PageService
    from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
    from test_tool_history import activate

    monkeypatch.setenv("FRESH_READING_FIXTURE_KEY", "synthetic-credential")
    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "64000")
    source = "Field observation café 🌍\n" * 350
    digest = hashlib.sha256(source.encode()).hexdigest()
    parts, requests, recall = [], [], []

    def handler(request):
        rows = json.loads(request.content)["messages"]
        current = max(i for i, r in enumerate(rows) if r["role"] == "user")
        task = rows[current]["content"]
        receipts = [json.loads(r["content"]) for r in rows[current + 1:] if r["role"] == "tool"]
        if task == "Save the field notes.":
            if not receipts:
                return MaterialFixture.response(tool="mutate_file", arguments={
                    "path": "field.txt", "expected_digest": None, "content": source})
            return MaterialFixture.response("Source saved.")
        assert task == "Read field.txt and write its digest."
        requests.append(len(request.content))
        def tool(name, arguments):
            return MaterialFixture.response(tool=name, arguments=arguments, sequence=len(requests))
        if not receipts:
            return tool("reading", {"op": "open", "path": "field.txt", "expected_digest": digest, "max_chars": 900})
        assert receipts[-1]["status"] == "succeeded"
        output = receipts[-1]["output"]
        if output.get("context_window", {}).get("state") == "saved_result_available_by_page":
            recall.clear()
            return tool("read_history", {"role": "tool", "message_id": output["context_window"]["message_id"],
                                         "offset": 0, "max_chars": 600})
        if output.get("kind") == "historical_reference":
            assert output["offset"] == sum(map(len, recall))
            recall.append(output["content"])
            if output["next_offset"] is not None:
                return tool("read_history", {"role": "tool", "message_id": output["source"]["message_id"],
                                             "offset": output["next_offset"], "max_chars": 600})
            output = json.loads("".join(recall))["output"]
        if output.get("kind") != "pulse.reading-passage.v1":
            assert "".join(parts) == source
            return MaterialFixture.response("Digest saved.")
        pos = output["position"]
        assert pos["start_char"] == sum(map(len, parts))
        assert output["content"] == source[pos["start_char"]:pos["end_char"]]
        assert output["source"]["digest"] == digest
        parts.append(output["content"])
        if output["next"]:
            return tool("reading", {**output["next"], "max_chars": 900})
        return tool("mutate_file", {"path": "digest.txt", "expected_digest": None,
                                    "content": hashlib.sha256("".join(parts).encode()).hexdigest() + "\n"})

    def factory(_scope):
        return ChatHTTPModelAdapter(ChatHTTPConfig("https://fixture.invalid/chat/completions", "native-reading-fixture",
            credential_env="FRESH_READING_FIXTURE_KEY"), transport=httpx.MockTransport(handler))

    def open_pages():
        return PageService(tmp_path, model_factory=factory, allow_workspace_actions=True,
                           auto_apply_edits=True, posture=False)

    pages = open_pages()
    try:
        a = pages.create_page("Source", "Save the field notes.")
        a_scope, _ = activate(pages, a["page"]["id"], event_id=a["initialMessageId"])
        assert (tmp_path / "workspace" / "field.txt").read_bytes() == source.encode()
    finally:
        assert pages.runtime.close().clean
    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "1024")
    pages = open_pages()
    try:
        b = pages.create_page("Digest", "Read field.txt and write its digest.")
        b_scope, _ = activate(pages, b["page"]["id"], event_id=b["initialMessageId"])
        store = pages.runtime.kernel_service.store
        assert "".join(parts) == source
        assert (tmp_path / "workspace" / "digest.txt").read_text() == digest + "\n"
        assert [a.tool_name for a in store.actions_for_turn(a_scope)] == ["mutate_file"]
        assert [a.tool_name for a in store.actions_for_turn(b_scope)] == ["reading"] * len(parts) + ["mutate_file"]
        assert len(requests) == len(parts) + 2
    finally:
        assert pages.runtime.close().clean
    pages = open_pages()
    try:
        assert (tmp_path / "workspace" / "digest.txt").read_text() == digest + "\n"
        assert (tmp_path / "workspace" / "field.txt").read_bytes() == source.encode()
    finally:
        assert pages.runtime.close().clean
