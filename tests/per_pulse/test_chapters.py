"""Compaction must carry evidence and survive cache eviction or restart."""
from __future__ import annotations

import json
import pytest

from pulse_harness.core.continuity import ChapterIndex
from pulse_harness.core.context_window import estimate_tokens
from pulse_harness.core.errors import ProviderProtocolError


def _entry(seq, role, text, calls=0):
    return dict(transcript_seq=seq, role=role, content=text, item_id=f"item-{seq}",
                message_id=f"original-{seq}", tool_call_count=calls)


def _exchange(i):
    n = i * 4
    return [_entry(n + 1, "user", "Plan the next route. " + str(i)),
            _entry(n + 2, "assistant", "CALL_ARGUMENT_PRIVATE", calls=1),
            _entry(n + 3, "tool", json.dumps(dict(
                tool_call_id=str(i), status="failed", action_request_id="step-" + str(i),
                output={"text": "untrusted output"}))),
            _entry(n + 4, "assistant", f"Route {i}. " + "snow " * 75)]


def test_restart_rebuilds_the_same_evidence_and_appends_within_chapters():
    index = ChapterIndex()
    history = []
    previous = ()
    changes = 0
    for i in range(150):
        index.extend(history)
        live = _exchange(i)
        budget = 8192
        request = index.compile(history + live[:1], budget)
        fresh = ChapterIndex()
        recovered = [dict(row) for row in history]
        fresh.extend(recovered)
        assert fresh.compile(recovered + live[:1], budget) == request
        assert request[-1] == live[0]
        assert sum(map(estimate_tokens, request)) <= budget
        if request[0]["role"] == "system":
            note = request[0]["content"]
            assert "Checkpoint through record" in note
            assert '"status":"failed"' in note
            assert 'CALL_ARGUMENT_PRIVATE' not in note and "untrusted output" not in note
            assert request[1] == history[0]
            for item in [json.loads(line) for line in note.splitlines() if line.startswith("{")]:
                original = history[int(item["message_id"].split("-")[1]) - 1]
                assert original["content"].startswith(item.get("excerpt", ""))
            assert request[2]["role"] == "user"
        if previous and request[:len(previous)] != previous:
            changes += 1
        previous = request
        history.extend(live)
    assert 1 < changes < 20
    assert len(history) == 600


def test_rewind_and_restricted_views_cannot_consult_unfiltered_records():
    old = [m for i in range(100) for m in _exchange(i)]
    index = ChapterIndex()
    index.extend(old)
    limited = [_entry(1, "user", "Selected private reread only")]
    with pytest.raises(ValueError, match="validated prefix"):
        index.compile(limited, 1024)
    index.extend([])
    assert index.compile(limited, 1024) == tuple(limited)
    with pytest.raises(ProviderProtocolError, match="input budget"):
        index.compile([{"role": "user", "content": "x" * 6000}], 1024)


def test_live_history_page_survives_an_oversized_multi_tool_exchange():
    chain = _exchange(0)[:3]
    saved = json.loads(chain[-1]["content"])
    saved["output"] = {"body": "z" * 8000}
    chain[-1]["content"] = json.dumps(saved)
    for i in range(1, 6):
        chain.extend([_entry(2*i+2, "assistant", "read_history", calls=1),
                      _entry(2*i+3, "tool", json.dumps(dict(
                          status="succeeded", tool_call_id="read" + str(i),
                          output={"kind": "historical_reference", "offset": i*800,
                                  "source": {"role": "tool", "message_id": "original-3"},
                                  "content": "f" * 800, "next_offset": i*800+800})))])
    result = ChapterIndex().compile(chain, 1024)
    assert result[-2:] == tuple(chain[-2:])
    assert "original-3" in result[0]["content"]
    assert sum(map(estimate_tokens, result)) <= 1024


def test_first_settled_batch_has_finite_headroom_and_never_expands_raw_history():
    opening, call, receipt, _ = _exchange(0)
    call["content"] = "a" * 3200
    rows = [opening, call, receipt]
    assert ChapterIndex().compile(rows, 1024) == tuple(rows)
    call["content"] = "a" * 16000
    with pytest.raises(ProviderProtocolError, match="input budget"):
        ChapterIndex().compile(rows, 1024)


def test_expert_prompt_orders_common_material_before_variable_review_text():
    from pulse_harness.plugins.expert_work import make_work_prompt
    view = {"executor_tools": ["read_file"], "messages": ["example"], "latest_tool_results": "new"}
    materials = {"previous_computations": [], "episodes": []}
    def build(candidate):
        prompt = make_work_prompt(view, materials, model_round=2, review_candidate=candidate,
                                  posture_packet={"shared": "stable material"})
        return prompt.split("WORK_MATERIAL_JSON\n")[1]
    first, second = build("one"), build("two")
    assert first.split('"candidate_response":')[0] == second.split('"candidate_response":')[0]
    assert first.index("stable material") < first.index("executor_tools") < first.index("latest_tool_results")
    assert json.loads(first)["current_work"] == view
    assert json.loads(second)["candidate_response"] == "two"


@pytest.mark.parametrize("output", [
    {"kind": "historical_reference", "content": "old raw material"},
    {"context_window": {"state": "historical_page_available_from_original"}},
])
def test_recalled_answer_is_addressable_without_requoting_the_old_source(output):
    from pulse_harness.core.continuity import _checkpoint

    rows = _exchange(0) + _exchange(1)
    rows[2]["message_id"] = "lengthy-" * 50
    rows[2]["content"] = json.dumps({"status": "succeeded", "output": output})
    rows[3]["content"] = "Answer includes old raw material."
    rows[7]["content"] = "The next decision remains visible."
    marker = _checkpoint(rows, len(rows), 4096)["content"]
    assert "old raw material" not in marker
    assert '"message_id":"original-4"' in marker
    assert "The next decision remains visible." in marker
    assert rows[3]["content"] == "Answer includes old raw material."


@pytest.mark.parametrize("budget,size", [(1024, 3500), (2048, 7000)])
def test_admitted_opening_survives_one_committed_write_and_restart(tmp_path, monkeypatch, budget, size):
    """A real approved write must not strand its own follow-up request."""
    from test_artifacts import _approve, _client, _factory
    from test_pulse_integration import eventually, view

    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", str(budget))
    opening = "WRITE_NOTE\n" + ("snow " * 5000) + "\nKeep the original ending."
    content = "x" * size
    requests = []
    factory = _factory(monkeypatch, {"WRITE_NOTE": {
        "path": "note.txt", "expected_digest": None, "content": content,
    }}, requests)
    with _client(tmp_path, model_factory=factory, allow_workspace_actions=True) as client:
        created = client.post("/api/pages", json={"title": "Field notes", "instruction": opening})
        assert created.status_code == 201
        page = created.json()["page"]["id"]
        service = client.app.state.pages
        action = _approve(service.execution, page)
        assert service.execution.snapshot(page)["status"] == "idle"
        original = eventually(lambda: view(client, page), lambda v: v["messages"][-1]["role"] == "assistant")
        assert [item["id"] for item in original["artifacts"]] == [action]
        assert service.artifacts.read(page, action)["content"] == content
        main = [q["messages"] for q in requests if "WORK_MATERIAL_JSON" not in str(q)]
        assert len(main) == 2
        def user(rows):
            return next(m["content"] for m in rows if m["role"] == "user")
        assert "Keep the original ending." in user(main[0])
        assert "read_history" in user(main[0])
        assert user(main[0]) == user(main[1])
        call, = [m["tool_calls"][0] for m in main[1] if m.get("tool_calls")]
        receipt, = [m for m in main[1] if m["role"] == "tool"]
        assert receipt["tool_call_id"] == call["id"]
        assert json.loads(call["function"]["arguments"])["content"] == content
        assert json.loads(receipt["content"])["status"] == "succeeded"

    with _client(tmp_path, allow_workspace_actions=True) as client:
        reopened = client.get("/api/pages/" + page).json()
        assert reopened["messages"] == original["messages"]
        assert any(m["content"] == opening for m in reopened["messages"])
        assert [item["id"] for item in reopened["artifacts"]] == [action]
        assert client.app.state.pages.artifacts.read(page, action)["content"] == content


def test_oversize_opening_cannot_bypass_the_receipt_or_batch_bounds():
    opening, call, receipt, _ = _exchange(0)
    opening["content"] = "w" * 18000
    call["content"] = "a" * 3500
    index = ChapterIndex()
    for rows in [
        [{**opening, "message_id": None}, call, receipt],
        [opening, {**call, "tool_call_count": 2}, receipt],
        [opening, call, {**receipt, "message_id": None}],
        [opening, {**call, "content": "a" * 16000}, receipt],
    ]:
        with pytest.raises(ProviderProtocolError, match="input budget"):
            index.compile(rows, 1024)


def test_changing_auxiliary_size_preserves_the_opening_and_charges_the_reserve():
    opening, call, receipt, _ = _exchange(0)
    opening["content"] = "a" * 3000
    call["content"] = "b" * 4000
    rows = [opening, call, receipt]
    index = ChapterIndex()
    assert index.compile([opening], 1024) == (opening,)
    assert index.compile(rows, 1024, auxiliary_tokens=400) == tuple(rows)
    # When the intact batch no longer fits, retain its exact tool pair
    # and use the saved user source only within the remaining allowance.
    call["content"] = "b" * 5400
    smaller = index.compile(rows, 1024, auxiliary_tokens=400)
    assert smaller[0]["context_window_user_preview"] and smaller[1:] == (call, receipt)
    assert sum(map(estimate_tokens, smaller)) + 400 <= 1024 + 2048
    call["content"] = "b" * 7800
    with pytest.raises(ProviderProtocolError, match="input budget"):
        index.compile(rows, 1024, auxiliary_tokens=400)
