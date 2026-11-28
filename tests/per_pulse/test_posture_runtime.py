"""Mechanism checks for attributed posture memory and native semantic work.

All model output here is an explicitly synthetic transport fixture. These
tests establish routing, privacy, persistence, and accounting, not taste.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event

import httpx
import pytest

from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.core import HarnessScope, HarnessStore, TranscriptStore, TurnRunner, TurnStatus
from pulse_harness.core.provider import CancellationRequested, ModelRequest
from pulse_harness.core.response_review import CombinedResponseReviewer, RESPONSE_REVIEW_PREFIX, ResponseReview, decode_review_envelope, encode_review_envelope, review_receipts
from pulse_harness.core.turn_advice import TURN_ADVICE_PREFIX, decode_advice
from pulse_harness.plugins.posture import pack_posture_materials
from pulse_harness.plugins.expert_work import make_work_prompt, WorkMaterialBudgetExceeded
from per_pulse.selected_source_advice import SelectedSourceTurnAdvisor, source_context
from pulse_system.service.expert_computation import ExpertRuntime, recorded_expert_usage
from pulse_system.service.posture import PostureMemory, posture_enabled
from pulse_system.substrate.storage import Storage


def episode(**changes):
    result = {
        "subject_id": "subject", "context_id": "origin", "title": "First useful experience",
        "lesson": "Let a visitor experience the central value before asking for setup.",
        "encounter": {"situation": "PRIVATE_SITUATION_MARKER", "action": "PRIVATE_ACTION_MARKER",
                      "outcome": "PRIVATE_OUTCOME_MARKER"},
        "conditions": {"all": ["The user is seeking an experience",
                                {"any": ["An immediate attempt is feasible", "A concrete preview is feasible"]},
                                {"not": "Registration is the requested value"}]},
        "counterexamples": ["An event attendance register should remain a simple form."],
        "shift": {"understanding": "Identify what the visitor can do first.",
                  "candidates": "Offer a direct attempt or a concrete preview.",
                  "delivery": "Inspect the first usable result, not the promise of one."},
        "source": {"kind": "synthetic_fixture", "message_id": "PRIVATE_SOURCE_MARKER"},
        "record_type": "constructed_fixture",
    }
    result.update(changes)
    return result


def test_original_encounter_persists_without_becoming_a_second_session_store(tmp_path):
    path = tmp_path / "world.db"
    storage = Storage(path)
    memory = PostureMemory(storage, "world")
    saved = memory.add_experience(**episode())
    storage.close()
    reopened = Storage(path)
    try:
        memory = PostureMemory(reopened, "world")
        assert memory.get_experience(saved["id"]) == saved
        assert memory.materials(subject_id="subject", context_id="origin")["episodes"][0]["encounter"] == saved["encounter"]
        assert PostureMemory(reopened, "another-world").list_experiences(subject_id="subject") == []
    finally:
        reopened.close()


def test_default_context_and_explicit_transfer_have_different_disclosure():
    storage = Storage()
    memory = PostureMemory(storage, "world")
    try:
        saved = memory.add_experience(**episode())
        assert memory.materials(subject_id="subject", context_id="new-task")["episodes"] == []
        shared = memory.revise_experience(saved["id"], expected_revision=1, changes={"scope": "subject"})
        packet = memory.materials(subject_id="subject", context_id="new-task")
        offered = packet["episodes"][0]
        assert offered["revision"] == 2
        assert offered["lesson"] == saved["lesson"]
        assert "encounter" not in offered
        assert "PRIVATE_" not in json.dumps(packet)
        assert shared["history"][0] == {key: value for key, value in saved.items() if key != "history"}
        assert memory.materials(subject_id="someone-else", context_id="origin")["episodes"] == []
    finally:
        storage.close()



def test_single_cited_experience_lookup_is_bounded_private_and_revisable():
    """A known source remains cheap to revisit after a lifelong journal grows."""
    storage = Storage()
    memory = PostureMemory(
        storage, "world",
        history_lineage=lambda subject: ("ancestor",) if subject == "successor" else (),
    )
    try:
        for i in range(80):
            memory.add_experience(**episode(
                experience_id=f"older-{i:03d}", subject_id="ancestor", scope="subject",
            ))
        target = memory.add_experience(**episode(
            experience_id="cited-source", subject_id="ancestor", scope="subject",
        ))
        memory.add_experience(**episode(
            experience_id="private-work", subject_id="ancestor", scope="context",
        ))
        memory.add_experience(**episode(
            experience_id="other-subject", subject_id="outsider", scope="subject",
        ))
        seen_sql = []
        with storage._lock:
            storage._conn.set_trace_callback(seen_sql.append)
        selected = memory.material_experience(
            subject_id="successor", context_id="later-work", experience_id="cited-source",
        )
        with storage._lock:
            storage._conn.set_trace_callback(None)
        statements = [sql for sql in seen_sql if sql.lstrip().upper().startswith("SELECT")]
        assert len(statements) <= 5, statements
        assert selected == next(item for item in memory.materials(
            subject_id="successor", context_id="later-work")["episodes"]
            if item["id"] == "cited-source")
        assert "PRIVATE_" not in json.dumps(selected)
        assert selected["encounter_available"] is False
        assert memory.material_experience(
            subject_id="successor", context_id="later-work",
            experience_id="private-work") is None
        assert memory.material_experience(
            subject_id="successor", context_id="later-work",
            experience_id="other-subject") is None
        assert memory.material_experience(
            subject_id="successor", context_id="later-work",
            experience_id="no-such-source") is None
        local = memory.material_experience(
            subject_id="ancestor", context_id="origin", experience_id="cited-source")
        assert local["encounter"] == target["encounter"]
        assert local["source"]["evidence"] == target["source"]
        memory.revise_experience("cited-source", expected_revision=1,
                                 changes={"active": False})
        assert memory.material_experience(
            subject_id="successor", context_id="later-work",
            experience_id="cited-source") is None
    finally:
        with storage._lock:
            storage._conn.set_trace_callback(None)
        storage.close()


def test_native_empty_home_context_can_retain_and_reuse_experience():
    storage = Storage()
    memory = PostureMemory(storage, "world")
    try:
        saved = memory.add_experience(**episode(context_id=""))
        assert saved["context_id"] == ""
        assert memory.materials(subject_id="subject", context_id="")["episodes"][0]["id"] == saved["id"]
        assert memory.materials(subject_id="subject", context_id="home")["episodes"] == []
    finally:
        storage.close()


def test_only_host_lineage_can_inherit_ancestor_experience():
    storage = Storage()
    memory = PostureMemory(storage, "world", history_lineage=lambda subject: ("ancestor",) if subject == "successor" else ())
    try:
        saved = memory.add_experience(**episode(subject_id="ancestor"))
        assert memory.owns_subject("successor", "ancestor")
        assert not memory.owns_subject("unrelated", "ancestor")
        assert memory.materials(subject_id="successor", context_id="origin")["episodes"][0]["id"] == saved["id"]
        assert memory.materials(subject_id="successor", context_id="another-context")["episodes"] == []
        assert memory.materials(subject_id="unrelated", context_id="origin")["episodes"] == []
        assert PostureMemory(storage, "world").materials(subject_id="successor", context_id="origin")["episodes"] == []
    finally:
        storage.close()


def test_feedback_is_revisioned_reversible_and_privately_attributed():
    storage = Storage()
    memory = PostureMemory(storage, "world")
    try:
        first = memory.add_experience(**episode(scope="subject"))
        stopped = memory.record_feedback(first["id"], expected_revision=1, verdict="harmful",
                                         evidence="PRIVATE_FEEDBACK_MARKER: this task needed direct registration.",
                                         source={"kind": "operator_report", "message_id": "feedback-source"})
        assert stopped["revision"] == 2 and not stopped["active"]
        assert len(stopped["history"]) == 1
        assert memory.materials(subject_id="subject", context_id="origin")["episodes"] == []
        with pytest.raises(ValueError, match="revision conflict"):
            memory.revise_experience(first["id"], expected_revision=1, changes={"active": True})
        resumed = memory.revise_experience(first["id"], expected_revision=2, changes={
            "active": True, "lesson": "Offer direct experience only when registration is not itself the purpose.",
        })
        local = memory.materials(subject_id="subject", context_id="origin")["episodes"][0]
        remote = memory.materials(subject_id="subject", context_id="new-task")["episodes"][0]
        assert local["feedback"][0]["evidence"].startswith("PRIVATE_FEEDBACK_MARKER")
        assert remote["feedback"] == [{"verdict": "harmful", "revision": 1}]
        assert "PRIVATE_FEEDBACK_MARKER" not in json.dumps(remote)
        assert resumed["history"][-1]["active"] is False
        assert resumed["revision"] == 3
    finally:
        storage.close()


@pytest.mark.parametrize("change", [
    {"source": {}}, {"counterexamples": []}, {"conditions": {"any": []}},
    {"conditions": {"all": ["a"], "not": "b"}}, {"shift": {"candidates": "Only a slogan"}},
    {"scope": "everybody"}, {"record_type": "learned_by_assertion"},
    {"scope": []}, {"record_type": []}, {"title": "invalid\ud800"},
])
def test_invalid_experience_does_not_partially_write(change):
    storage = Storage()
    memory = PostureMemory(storage, "world")
    try:
        with pytest.raises(ValueError):
            memory.add_experience(**episode(**change))
        assert storage.load_component_state(memory.component) is None
    finally:
        storage.close()


def test_concurrent_revisions_require_fresh_observation():
    storage = Storage()
    one = PostureMemory(storage, "world")
    two = PostureMemory(storage, "world")
    try:
        saved = one.add_experience(**episode())
        def change(memory, title):
            try:
                return memory.revise_experience(saved["id"], expected_revision=1, changes={"title": title})
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(lambda args: change(*args), [(one, "One"), (two, "Two")]))
        assert sum(value is not None for value in outcomes) == 1
        assert one.get_experience(saved["id"])["revision"] == 2
    finally:
        storage.close()


def test_invalid_revision_type_does_not_advance_or_write():
    storage = Storage()
    memory = PostureMemory(storage, "world")
    try:
        saved = memory.add_experience(**episode())
        with pytest.raises(ValueError, match="scope"):
            memory.revise_experience(saved["id"], expected_revision=1, changes={"scope": []})
        assert memory.get_experience(saved["id"]) == saved
    finally:
        storage.close()


def test_byte_packing_never_changes_conditions_or_counterexamples():
    storage = Storage()
    memory = PostureMemory(storage, "world")
    try:
        memory.add_experience(**episode(lesson="Value " * 500))
        materials = memory.materials(subject_id="subject", context_id="origin")
        packed = pack_posture_materials(materials)
        assert packed["episodes"][0]["conditions"] == materials["episodes"][0]["conditions"]
        assert packed["episodes"][0]["counterexamples"] == materials["episodes"][0]["counterexamples"]
        assert "lesson" in packed["episodes"][0]["clipped_fields"]
        tiny = pack_posture_materials(materials, byte_budget=10)
        assert tiny["episodes"] == []
        assert tiny["omitted_posture_revisions"] == packed["offered_posture_revisions"]
    finally:
        storage.close()


class NoTools:
    def descriptors(self):
        return ()
    def execute(self, call, cancellation):
        raise AssertionError("This transport fixture has no tools.")


def model_fixture(monkeypatch, requests, *, correction=False, all_contributions=False):
    monkeypatch.setenv("POSTURE_TEST_KEY", "synthetic-transport-key")
    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        text = json.dumps(body["messages"])
        if "UNTRUSTED_REVIEW_DATA_JSON" in text:
            answer = '{"mode":"none"}'
        elif "WORK_MATERIAL_JSON" in text:
            if all_contributions or (correction and "candidate_response" in text):
                answer = "Use the direct worked example already available before the setup form."
            else:
                answer = "PASS"
        else:
            answer = "SYNTHETIC_FINAL_CANDIDATE"
        chunks = [
            {"choices": [{"index": 0, "delta": {"content": answer}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 10, "completion_tokens": 3}},
        ]
        stream = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)
    return ChatHTTPModelAdapter(
        ChatHTTPConfig("https://fixture.invalid/chat/completions", "posture-transport-fixture", credential_env="POSTURE_TEST_KEY"),
        transport=httpx.MockTransport(handler))


def run_with_posture(tmp_path, monkeypatch, *, learned=False, correction=False, prompt=None):
    requests = []
    storage = Storage(tmp_path / "world.db")
    memory = PostureMemory(storage, "world")
    if learned:
        memory.add_experience(**episode(scope="subject"))
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None,
                           posture_memory=memory, expert_active=False)
    store = HarnessStore(tmp_path / "kernel.db")
    scope = HarnessScope("world", "subject", "session", 0, "owner", context_id="new-task", turn_id="turn")
    model = model_fixture(monkeypatch, requests, correction=correction)
    runner = TurnRunner(store, model_adapter=model, tool_provider=NoTools(),
                        turn_advisor=expert.advisor(store, model, scope),
                        response_reviewer=expert.posture_reviewer(store, model, scope))
    try:
        outcome = runner.run(scope, prompt=prompt or "Build a useful first experience for a language practice page.")
        expert.record_outcome(store, scope, outcome)
        transcript = list(TranscriptStore(store).messages(scope))
        usage = recorded_expert_usage(store, scope, trace=expert.trace)
        decisions = expert.store.turn_decisions(scope.as_dict())
        return requests, outcome, transcript, usage, decisions
    finally:
        runner.close()
        expert.close()
        store.close()
        storage.close()


def test_posture_only_without_eligible_experience_makes_no_extra_request(tmp_path, monkeypatch):
    requests, outcome, transcript, (usage, accounted), decisions = run_with_posture(tmp_path, monkeypatch)
    assert outcome.status is TurnStatus.SUCCEEDED
    assert len(requests) == 1
    assert not any(m.item_id.startswith(TURN_ADVICE_PREFIX) for m in transcript)
    assert usage["provider_requests"] == 0 and accounted
    assert decisions == []
    assert "POSTURE" not in json.dumps(requests[0]["messages"])


def test_long_work_b_action_reaches_native_preaction_fork_and_main_model(tmp_path, monkeypatch):
    """The actual TurnRunner exposes the next task, not just a clipped source lead."""
    source = (
        "SELECTED_WORK_A_RESULT: the prior page found the original artifact.\\n"
        + ("SOURCE_MIDDLE_REQUIRES_SEPARATE_READING. " * 500)
        + "\\nWORK_B_ACTUAL_NEXT_ACTION: read the saved file before revising the deliverable."
    )
    requests, outcome, transcript, usage, decisions = run_with_posture(
        tmp_path, monkeypatch, learned=True, prompt=source,
    )
    assert outcome.status is TurnStatus.SUCCEEDED
    assert len(requests) == 3
    advisory = next(
        json.dumps(request["messages"], ensure_ascii=False)
        for request in requests
        if "WORK_MATERIAL_JSON" in json.dumps(request["messages"])
        and "candidate_response" not in json.dumps(request["messages"])
    )
    assert "SELECTED_WORK_A_RESULT" in advisory
    assert "WORK_B_ACTUAL_NEXT_ACTION: read the saved file" in advisory
    assert "WORK_MESSAGE_MIDDLE_OMITTED" in advisory
    assert "SOURCE_MIDDLE_REQUIRES_SEPARATE_READING. " * 500 not in advisory
    main = next(request for request in requests if "WORK_MATERIAL_JSON"
                not in json.dumps(request["messages"]))
    assert "WORK_B_ACTUAL_NEXT_ACTION: read the saved file" in json.dumps(
        main["messages"], ensure_ascii=False,
    )
    assert any(source == message.content for message in transcript if message.role == "user")
    assert len(decisions) == 2


@pytest.mark.parametrize("withdraw_during_review", [False, True])
def test_revised_work_source_reaches_preaction_fork_and_main_decision(
        tmp_path, monkeypatch, withdraw_during_review):
    """A native turn carries the selected revision to action and delivery."""
    requests = []
    storage = Storage(tmp_path / "world.db")
    memory = PostureMemory(storage, "world")
    memory.add_experience(**episode(scope="subject"))
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None,
                           posture_memory=memory, expert_active=False)
    store = HarnessStore(tmp_path / "kernel.db")
    scope = HarnessScope("world", "subject", "session", 0, "owner",
                         context_id="work:work-b", turn_id="decision")
    model = model_fixture(monkeypatch, requests)
    source = {
        "id": "origin-experience", "revision": 1, "currentRevision": 2,
        "status": "revised", "selected": {
            "id": "origin-experience", "revision": 2, "title": "Revised tool choice",
            "lesson": "REVISED_SOURCE_CHOICE: read the original artifact before editing.",
            "source_kind": "native_correction_lesson",
            "conditions": {"all": ["The original artifact exists"]},
            "counterexamples": ["A new artifact with no predecessor."],
        },
    }
    def read_source(request_scope):
        if withdraw_during_review and any(
                "candidate_response" in json.dumps(row["messages"])
                for row in requests):
            return {"id": source["id"], "revision": 1, "currentRevision": 3,
                    "status": "withdrawn"}
        return source

    expert.bind_selected_source_material(
        lambda request_scope: source_context(read_source(request_scope), include_current=True))
    advisor = SelectedSourceTurnAdvisor(
        store, read_source, expert.advisor(store, model, scope))
    runner = TurnRunner(store, model_adapter=model, tool_provider=NoTools(),
                        turn_advisor=advisor,
                        response_reviewer=expert.posture_reviewer(store, model, scope))
    try:
        outcome = runner.run(scope, prompt="Make the actual Work B file deliverable.")
        assert outcome.status is TurnStatus.SUCCEEDED
        preaction = next(r for r in requests if
                         "WORK_MATERIAL_JSON" in json.dumps(r["messages"]))
        preaction_text = next(
            item["content"] for item in preaction["messages"]
            if isinstance(item.get("content"), str)
            and "WORK_MATERIAL_JSON" in item["content"]
        )
        packet = json.loads(preaction_text.split("WORK_MATERIAL_JSON\n", 1)[1])
        current = packet["current_selected_source"]
        assert current["evidence"] == "native_world_verified_selected_source"
        assert "REVISED_SOURCE_CHOICE" in current["content"]
        assert '"currentRevision": 2' in current["content"]
        assert all("REVISED_SOURCE_CHOICE" not in row["content"]
                   for row in packet["current_work"]["messages"])
        main = next(r for r in requests if
                    "WORK_MATERIAL_JSON" not in json.dumps(r["messages"]))
        assert "REVISED_SOURCE_CHOICE" in json.dumps(main["messages"])
        forks = [r for r in requests if "WORK_MATERIAL_JSON" in json.dumps(r["messages"])]
        assert len(forks) == 2
        delivery_text = next(item["content"] for item in forks[1]["messages"]
                             if "WORK_MATERIAL_JSON" in item.get("content", ""))
        delivery = json.loads(delivery_text.split("WORK_MATERIAL_JSON\n", 1)[1])
        assert delivery["current_selected_source"] == current
        assert "candidate_response" in delivery
        assert all("REVISED_SOURCE_CHOICE" not in row["content"]
                   for row in delivery["current_work"]["messages"])
        transcript = list(TranscriptStore(store).messages(scope))
        assert not any("REVISED_SOURCE_CHOICE" in m.content and m.role == "user"
                       for m in transcript)
        review = next(decode_review_envelope(m.content) for m in transcript
                      if m.item_id.startswith(RESPONSE_REVIEW_PREFIX))
        if withdraw_during_review:
            assert review["receipt"]["reason"] == "selected_source_changed_during_review"
            assert review["receipt"]["status"] == "suppressed_before_admission"
            assert "withdrawn" in review["context"]
            assert "REVISED_SOURCE_CHOICE" not in review["context"]
            assert len(requests) == 4  # two forks, original and continuation
            assert "withdrawn" in json.dumps(requests[-1]["messages"])
        else:
            assert review["context"] is None
            assert len(requests) == 3
        usage, accounted = recorded_expert_usage(store, scope, trace=expert.trace)
        assert accounted and usage["provider_requests"] == 2
    finally:
        runner.close()
        expert.close()
        store.close()
        storage.close()


def test_cached_preaction_cannot_reuse_old_selected_source_revision(tmp_path, monkeypatch):
    requests = []
    storage = Storage(tmp_path / "world.db")
    memory = PostureMemory(storage, "world")
    memory.add_experience(**episode(scope="subject"))
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None,
                           posture_memory=memory, expert_active=False)
    store = HarnessStore(tmp_path / "kernel.db")
    scope = HarnessScope("world", "subject", "session", 0, "owner",
                         context_id="work:work-b", turn_id="pending")
    model = model_fixture(monkeypatch, requests)
    store.create_session(scope.session_scope())
    store.create_turn(scope, "Continue Work B")
    request = ModelRequest(scope, ({
        "role": "user", "content": "Continue Work B",
        "item_id": "opening", "transcript_seq": 1,
    },), (), 0)
    advisor = expert.advisor(store, model, scope)
    try:
        old = advisor.advise_with_source(
            request, source_material="Verified source revision 1", cancel_event=Event())
        assert old is not None
        assert len(requests) == 1
        new = advisor.advise_with_source(
            request, source_material="Verified source revision 2", cancel_event=Event())
        assert new.receipt["status"] == "source_changed_before_admission"
        assert new.context is None
        assert len(requests) == 1
    finally:
        expert.close()
        store.close()
        storage.close()

def test_semantic_pass_preserves_main_request_and_records_real_fork_cost(tmp_path, monkeypatch):
    requests, outcome, transcript, (usage, accounted), decisions = run_with_posture(tmp_path, monkeypatch, learned=True)
    assert outcome.status is TurnStatus.SUCCEEDED
    assert len(requests) == 3
    main = next(r for r in requests if "WORK_MATERIAL_JSON" not in json.dumps(r["messages"]))
    assert "POSTURE_WORK_CONTRIBUTION" not in json.dumps(main["messages"])
    assert "PRIVATE_" not in json.dumps(requests)
    assert usage == {"input_tokens": 20, "output_tokens": 6, "cached_tokens": 0,
                     "cache_write_tokens": 0, "provider_requests": 2}
    assert accounted
    assert {d["computation"]["checkpoint"] for d in decisions} == {"before_action", "delivery"}
    assert all(d["context"] is None and d["outcome"]["status"] == "succeeded" for d in decisions)
    review = next(decode_review_envelope(m.content) for m in transcript if m.item_id.startswith(RESPONSE_REVIEW_PREFIX))
    assert review["context"] is None
    assert review["receipt"]["fork"]["contribution_status"] == "pass"
    assert review["receipt"]["offered_posture_revisions"]


def test_delivery_contribution_continues_once_and_does_not_self_certify(tmp_path, monkeypatch):
    requests, outcome, transcript, (usage, accounted), decisions = run_with_posture(tmp_path, monkeypatch, learned=True, correction=True)
    assert outcome.status is TurnStatus.SUCCEEDED
    assert len(requests) == 4
    main = [r for r in requests if "WORK_MATERIAL_JSON" not in json.dumps(r["messages"])]
    assert len(main) == 2
    assert "single pre-publication" not in json.dumps(main[0]["messages"])
    assert "POSTURE_WORK_CONTRIBUTION" in json.dumps(main[1]["messages"])
    reviews = [decode_review_envelope(m.content) for m in transcript if m.item_id.startswith(RESPONSE_REVIEW_PREFIX)]
    assert len(reviews) == 1 and reviews[0]["receipt"]["continuation_limit"] == 1
    assert reviews[0]["candidate_text"] == "SYNTHETIC_FINAL_CANDIDATE"
    assert usage["provider_requests"] == 2 and accounted


def test_posture_does_not_silently_use_numerical_retrieval(tmp_path, monkeypatch):
    monkeypatch.setenv("P_PULSE_EXPERT_MODE", "retrieval_baseline")
    storage = Storage()
    try:
        with pytest.raises(ValueError, match="requires.*semantic"):
            ExpertRuntime(tmp_path / "expert.db", guard=lambda: None,
                          posture_memory=PostureMemory(storage, "world"), expert_active=False)
        assert not (tmp_path / "expert.db").exists()
    finally:
        storage.close()


def test_posture_switch_is_explicit(monkeypatch):
    monkeypatch.delenv("PER_PULSE_POSTURE", raising=False)
    assert not posture_enabled()
    monkeypatch.setenv("PER_PULSE_POSTURE", "1")
    assert posture_enabled()
    monkeypatch.setenv("PER_PULSE_POSTURE", "sometimes")
    with pytest.raises(ValueError, match="0 or 1"):
        posture_enabled()


def test_retired_or_revised_experience_cannot_return_through_previous_work(tmp_path):
    storage = Storage()
    memory = PostureMemory(storage, "world")
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None, posture_memory=memory, expert_active=False)
    scope = HarnessScope("world", "subject", "session", 0, "owner", context_id="origin", turn_id="next")
    try:
        retired = memory.add_experience(**episode(experience_id="retired"))
        current = memory.add_experience(**episode(experience_id="current", title="A different boundary"))
        for identity, refs, marker in (
            ("old-A", [{"id": retired["id"], "revision": 1}], "RETIRED_WORK_MARKER"),
            ("old-B", [{"id": current["id"], "revision": 1}], "CURRENT_WORK_MARKER"),
            ("old-unattributed", [], "UNATTRIBUTED_WORK_MARKER"),
        ):
            expert.store.record_computation(
                decision_id=identity, owner="world:subject", situation="Synthetic past task",
                source={"scope": scope.for_turn(identity).as_dict()}, context=marker,
                computation={"method": "synthetic_fixture", "offered_posture_revisions": refs})
        memory.record_feedback(retired["id"], expected_revision=1, verdict="withdrawn", evidence="The earlier generalization failed.")
        material = expert.work_materials(scope, expert.posture_materials(scope))
        prompt = make_work_prompt({}, material, model_round=0, posture_packet=expert.posture_materials(scope))
        assert "RETIRED_WORK_MARKER" not in prompt
        assert "UNATTRIBUTED_WORK_MARKER" not in prompt
        assert "CURRENT_WORK_MARKER" in prompt
        assert set(material["omitted_stale_posture_decisions"]) == {"old-A", "old-unattributed"}
        memory.revise_experience(current["id"], expected_revision=1, changes={"lesson": "A corrected narrower lesson."})
        material = expert.work_materials(scope, expert.posture_materials(scope))
        assert not material["previous_computations"]
    finally:
        expert.close()
        storage.close()



@pytest.mark.parametrize("change", ["revise", "withdraw"])
def test_selected_reply_outside_posture_packet_cannot_revive_old_work_after_restart(
        tmp_path, monkeypatch, change):
    """The selected source and a bounded posture packet are separate inputs."""
    world_path = tmp_path / "world.db"
    expert_path = tmp_path / "expert.db"
    kernel_path = tmp_path / "kernel.db"
    scope = HarnessScope("world", "subject", "session", 0, "owner",
                         context_id="work:work-b", turn_id="first")
    storage = Storage(world_path)
    memory = PostureMemory(storage, "world")
    # A newer large example fills most of the posture packet. The explicitly
    # selected example is still an independent source of the expert's advice.
    old = memory.add_experience(**episode(
        experience_id="selected-observation", representation="example",
        title="Stored field observation", scope="subject",
        lesson=None, conditions=None, counterexamples=None, shift=None,
        excerpt="ORIGINAL_OBSERVATION " + "a" * 6900, note="Use the stored reading.",
    ))
    memory.add_experience(**episode(
        experience_id="local-observation", context_id=scope.context_id,
        representation="example", title="Local sample", lesson=None,
        conditions=None, counterexamples=None, shift=None,
        excerpt="z" * 7900, note="q" * 3900,
    ))

    def read_source(request_scope):
        current = memory.get_experience(old["id"])
        visible = memory.material_experience(
            subject_id=request_scope.engram_id, context_id=request_scope.context_id,
            experience_id=old["id"])
        status = ("withdrawn" if visible is None else
                  "current" if current["revision"] == 1 else "revised")
        result = {"id": old["id"], "revision": 1,
                  "currentRevision": current["revision"], "status": status}
        if visible is not None:
            result["selected"] = {key: visible[key] for key in
                                  ("id", "revision", "title", "excerpt", "note", "record_type")}
        return result

    def bind(expert):
        def projections(request_scope):
            source = read_source(request_scope)
            return (source_context(source), source_context(source, include_current=True))
        expert.bind_selected_source_material(
            lambda request_scope: source_context(read_source(request_scope), include_current=True),
            projections=projections)

    def forks(requests):
        return [json.loads(item["content"].split("WORK_MATERIAL_JSON\n", 1)[1])
                for request in requests for item in request["messages"]
                if isinstance(item.get("content"), str)
                and "WORK_MATERIAL_JSON\n" in item["content"]]

    def run(expert, store, turn, requests, prompt):
        model = model_fixture(monkeypatch, requests, all_contributions=True)
        runner = TurnRunner(
            store, model_adapter=model, tool_provider=NoTools(),
            turn_advisor=SelectedSourceTurnAdvisor(
                store, read_source, expert.advisor(store, model, turn)),
            response_reviewer=expert.posture_reviewer(store, model, turn))
        try:
            outcome = runner.run(turn, prompt=prompt)
            assert outcome.status is TurnStatus.SUCCEEDED
            expert.record_outcome(store, turn, outcome)
        finally:
            runner.close()

    expert = ExpertRuntime(expert_path, guard=lambda: None,
                           posture_memory=memory, expert_active=False)
    store = HarnessStore(kernel_path)
    bind(expert)
    try:
        requests = []
        run(expert, store, scope, requests, "Proceed.")
        packets = forks(requests)
        assert len(packets) == 2
        assert all(old["id"] not in {ref["id"] for ref in
                   packet["posture_experiences"]["offered_posture_revisions"]}
                   for packet in packets)
        assert "ORIGINAL_OBSERVATION" in packets[1]["current_selected_source"]["content"]
        earlier = expert.store.turn_decisions(scope.as_dict())
        earlier_ids = {record["id"] for record in earlier}
        assert len(earlier_ids) == 2
        # The short pre-action and full delivery projections differ, yet
        # neither should discard valid previous local work.
        assert len({record["computation"]["selected_source_digest"]
                    for record in earlier}) == 2
        assert {record["id"] for record in expert.work_materials(
            scope, expert.posture_materials(scope))["previous_computations"]} == earlier_ids
    finally:
        expert.close()
        store.close()
        storage.close()

    storage = Storage(world_path)
    memory = PostureMemory(storage, "world")
    expert = ExpertRuntime(expert_path, guard=lambda: None,
                           posture_memory=memory, expert_active=False)
    store = HarnessStore(kernel_path)
    bind(expert)
    try:
        next_turn = scope.for_turn("next")
        assert {record["id"] for record in expert.work_materials(
            next_turn, expert.posture_materials(next_turn))["previous_computations"]} == earlier_ids
        if change == "revise":
            memory.revise_experience(old["id"], expected_revision=1,
                                     changes={"note": "Obtain a fresh reading instead."})
        else:
            memory.record_feedback(old["id"], expected_revision=1, verdict="withdrawn",
                                   evidence="The stored observation has expired.")
        requests = []
        run(expert, store, next_turn, requests, "Continue.")
        packets = forks(requests)
        assert len(packets) == 2
        for packet in packets:
            assert not earlier_ids.intersection(
                record["id"] for record in packet["previous_local_work"])
            assert f'"status": "{change + "d" if change == "revise" else "withdrawn"}"' in (
                packet["current_selected_source"]["content"])
        # Historical evidence remains inspectable; only its new admission changes.
        assert {record["id"] for record in
                expert.store.turn_decisions(scope.as_dict())} == earlier_ids
        assert memory.get_experience(old["id"])["excerpt"] == old["excerpt"]
    finally:
        expert.close()
        store.close()
        storage.close()


def test_disabling_posture_retains_ordinary_expert_history_without_reviving_posture(tmp_path):
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None, expert_active=True)
    scope = HarnessScope("world", "subject", "session", 0, "owner", context_id="origin", turn_id="next")
    try:
        for identity, refs, marker in (
            ("old-posture", [{"id": "former-experience", "revision": 1}], "DISABLED_POSTURE_MARKER"),
            ("ordinary-expert", [], "ORDINARY_EXPERT_MARKER"),
        ):
            decision = expert.store.record_computation(
                decision_id=identity, owner="world:subject", situation="Synthetic past task",
                source={"scope": scope.for_turn(identity).as_dict()}, context=marker,
                computation={"method": "synthetic_fixture", "offered_posture_revisions": refs})
            if refs:
                from pulse_harness.core.turn_advice import TurnAdvice
                cached = expert.current_advice(scope, TurnAdvice(context=marker, receipt=decision["computation"]))
                assert cached.context is None
                assert cached.receipt["reason"] == "posture_revision_no_longer_eligible"
        material = expert.work_materials(scope, None)
        prompt = make_work_prompt({}, material, model_round=0)
        assert "DISABLED_POSTURE_MARKER" not in prompt
        assert "ORDINARY_EXPERT_MARKER" in prompt
    finally:
        expert.close()


def test_review_context_is_turn_local_even_after_plugin_is_disabled(tmp_path, monkeypatch):
    from pulse_harness.core.response_review import ResponseReview

    class Correction:
        def review(self, request, response_text, *, round_id, cancel_event):
            return ResponseReview(context="OLD_REVIEW_MARKER: supply the missing result.",
                                  receipt={"plugin": "synthetic_review_fixture"})

    store = HarnessStore(tmp_path / "kernel.db")
    requests = []
    scope = HarnessScope("world", "subject", "session", 0, "owner", turn_id="first")
    first = TurnRunner(store, model_adapter=model_fixture(monkeypatch, requests),
                       tool_provider=NoTools(), response_reviewer=Correction())
    try:
        assert first.run(scope, prompt="First task").status is TurnStatus.SUCCEEDED
        assert len(requests) == 2
        assert "OLD_REVIEW_MARKER" in json.dumps(requests[-1]["messages"])
    finally:
        first.close()
    second = TurnRunner(store, model_adapter=model_fixture(monkeypatch, requests), tool_provider=NoTools())
    try:
        assert second.run(scope.for_turn("second"), prompt="An ordinary later task").status is TurnStatus.SUCCEEDED
        assert len(requests) == 3
        assert "OLD_REVIEW_MARKER" not in json.dumps(requests[-1]["messages"])
        assert any("OLD_REVIEW_MARKER" in message.content for message in TranscriptStore(store).messages(scope.session_scope()))
    finally:
        second.close()
        store.close()


def test_pending_review_resumes_after_restart_even_without_active_reviewer(tmp_path, monkeypatch):
    from pulse_harness.core.response_review import ResponseReview

    class SimulatedPowerLoss(BaseException):
        pass

    complete_round = TurnRunner._complete_model_round
    def crash_after_review_commit(self, *args, **kwargs):
        result = complete_round(self, *args, **kwargs)
        if kwargs.get("review_context"):
            raise SimulatedPowerLoss()
        return result

    class Correction:
        def review(self, request, response_text, *, round_id, cancel_event):
            return ResponseReview(context="PENDING_REVIEW_MARKER: use the available result.",
                                  receipt={"plugin": "synthetic_review_fixture"})

    requests = []
    path = tmp_path / "kernel.db"
    store = HarnessStore(path)
    scope = HarnessScope("world", "subject", "session", 0, "owner", turn_id="pending")
    first = TurnRunner(store, model_adapter=model_fixture(monkeypatch, requests),
                       tool_provider=NoTools(), response_reviewer=Correction())
    try:
        with monkeypatch.context() as fault:
            fault.setattr(TurnRunner, "_complete_model_round", crash_after_review_commit)
            with pytest.raises(SimulatedPowerLoss):
                first.run(scope, prompt="Complete the first task.")
        assert len(requests) == 1
    finally:
        first.close()
        store.close()
    reopened = HarnessStore(path)
    second = TurnRunner(reopened, model_adapter=model_fixture(monkeypatch, requests), tool_provider=NoTools())
    try:
        assert second.resume(scope).status is TurnStatus.SUCCEEDED
        assert len(requests) == 2
        assert "PENDING_REVIEW_MARKER" in json.dumps(requests[-1]["messages"])
        assert len([m for m in TranscriptStore(reopened).messages(scope) if m.item_id.startswith(RESPONSE_REVIEW_PREFIX)]) == 1
    finally:
        second.close()
        reopened.close()


@pytest.mark.parametrize("broken_neighbor", [False, True])
def test_combined_review_keeps_each_real_fork_cost_and_partial_failure(tmp_path, monkeypatch, broken_neighbor):
    from pulse_harness.plugins.coverme import WikiEntry, WikiIndex
    from pulse_system.service.coverme import CoverMeRuntime, recorded_fork_usage

    class BrokenReview:
        def review(self, *args, **kwargs):
            raise ValueError("A synthetic neighboring plugin failure")

    requests = []
    storage = Storage()
    memory = PostureMemory(storage, "world")
    memory.add_experience(**episode(scope="subject"))
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None, posture_memory=memory, expert_active=False)
    cover = CoverMeRuntime(tmp_path / "coverme.db", WikiIndex((WikiEntry(
        "fixture", "SYNTHETIC_FINAL_CANDIDATE", "A synthetic source used only for accounting.",
        "https://example.invalid/synthetic-source"),)), guard=lambda: None)
    store = HarnessStore(tmp_path / "kernel.db")
    scope = HarnessScope("world", "subject", "session", 0, "owner", context_id="new-task", turn_id="turn")
    model = model_fixture(monkeypatch, requests)
    neighbors = [("CoverMe", cover.reviewer(store, model, scope))]
    if broken_neighbor:
        neighbors.insert(0, ("broken_fixture", BrokenReview()))
    neighbors.append(("expert_computation", expert.posture_reviewer(store, model, scope)))
    runner = TurnRunner(store, model_adapter=model, tool_provider=NoTools(),
                        turn_advisor=expert.advisor(store, model, scope),
                        response_reviewer=CombinedResponseReviewer(tuple(neighbors)))
    try:
        assert runner.run(scope, prompt="Produce the requested first experience.").status is TurnStatus.SUCCEEDED
        assert len(requests) == 4
        expert_usage, expert_accounted = recorded_expert_usage(store, scope, trace=expert.trace)
        cover_usage, cover_accounted = recorded_fork_usage(store, scope, trace=cover.store)
        assert recorded_fork_usage(store, scope) == (cover_usage, cover_accounted)
        assert expert_usage["provider_requests"] == 2 and expert_usage["input_tokens"] == 20
        assert cover_usage["provider_requests"] == 1 and cover_usage["input_tokens"] == 10
        assert expert_accounted is (not broken_neighbor)
        assert cover_accounted is (not broken_neighbor)
        envelope = next(decode_review_envelope(m.content) for m in TranscriptStore(store).messages(scope)
                        if m.item_id.startswith(RESPONSE_REVIEW_PREFIX))
        receipts = review_receipts(envelope["receipt"])
        assert {r["plugin"] for r in receipts} >= {"CoverMe", "expert_computation"}
        if broken_neighbor:
            assert next(r for r in receipts if r["plugin"] == "broken_fixture")["accounting_incomplete"]
    finally:
        runner.close()
        expert.close()
        cover.close()
        store.close()
        storage.close()


def test_cancelled_posture_boundary_never_calls_provider(tmp_path, monkeypatch):
    requests = []
    storage = Storage()
    memory = PostureMemory(storage, "world")
    memory.add_experience(**episode(context_id=""))
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None, posture_memory=memory, expert_active=False)
    store = HarnessStore(tmp_path / "kernel.db")
    scope = HarnessScope("world", "subject", "session", 0, "owner", turn_id="turn")
    model = model_fixture(monkeypatch, requests)
    request = ModelRequest(scope, messages=(), tools=(), cursor=0)
    cancelled = Event()
    cancelled.set()
    try:
        with pytest.raises(CancellationRequested):
            expert.advisor(store, model, scope).advise(request, cancel_event=cancelled)
        with pytest.raises(CancellationRequested):
            expert.posture_reviewer(store, model, scope).review(request, "Candidate", round_id="round", cancel_event=cancelled)
        assert requests == []
        assert expert.store.decisions() == []
    finally:
        expert.close()
        model.close()
        store.close()
        storage.close()


@pytest.mark.parametrize("checkpoint", ["before_action", "delivery"])
@pytest.mark.parametrize("revision_change", ["withdrawn", "revised"])
def test_unadmitted_saved_computation_respects_feedback_after_restart(tmp_path, monkeypatch, checkpoint, revision_change):
    requests = []
    storage = Storage(tmp_path / "world.db")
    memory = PostureMemory(storage, "world")
    record = memory.add_experience(**episode(context_id=""))
    path = tmp_path / "expert.db"
    expert = ExpertRuntime(path, guard=lambda: None, posture_memory=memory, expert_active=False)
    store = HarnessStore(tmp_path / "kernel.db")
    scope = HarnessScope("world", "subject", "session", 0, "owner", turn_id="unadmitted")
    store.create_session(scope.session_scope())
    store.create_turn(scope, "A task interrupted before advice admission.")
    request = ModelRequest(scope, messages=(), tools=(), cursor=0)
    model = model_fixture(monkeypatch, requests, all_contributions=True)

    def compute(runtime):
        if checkpoint == "before_action":
            return runtime.advisor(store, model, scope).advise(request, cancel_event=Event())
        return runtime.posture_reviewer(store, model, scope).review(
            request, "A synthetic candidate", round_id="source-round", cancel_event=Event())

    try:
        first = compute(expert)
        assert first.context and len(requests) == 1
        assert not any(message.item_id.startswith((TURN_ADVICE_PREFIX, RESPONSE_REVIEW_PREFIX))
                       for message in TranscriptStore(store).messages(scope))
        expert.close()
        if revision_change == "withdrawn":
            memory.record_feedback(record["id"], expected_revision=1, verdict="withdrawn",
                                   evidence="A later actual result contradicted the original generalization.")
        else:
            memory.revise_experience(record["id"], expected_revision=1,
                                     changes={"lesson": "A newly narrowed lesson requires fresh consideration."})
        expert = ExpertRuntime(path, guard=lambda: None, posture_memory=memory, expert_active=False)
        recovered = compute(expert)
        assert recovered.context is None
        assert recovered.receipt["status"] == "suppressed_before_admission"
        assert recovered.receipt["suppressed_posture_revisions"] == [{"id": record["id"], "revision": 1}]
        assert recovered.receipt["fork"] == first.receipt["fork"]
        assert len(requests) == 1
        assert expert.store.decision(first.receipt["decision_id"])["context"] == first.context
    finally:
        expert.close()
        model.close()
        store.close()
        storage.close()


class ReviewFixture:
    def __init__(self, context=None, receipt=None):
        self.context, self.receipt = context, receipt if receipt is not None else {}

    def review(self, *args, **kwargs):
        return ResponseReview(context=self.context, receipt=self.receipt)


def test_invalid_neighbor_receipt_does_not_erase_valid_review_or_cost():
    valid = {"plugin": "valid_fixture", "provider_usage": {"input_tokens": 7}}
    reviewer = CombinedResponseReviewer((
        ("invalid_fixture", ReviewFixture("Invalid sibling", {"plugin": "invalid_fixture", "score": float("nan")})),
        ("valid_fixture", ReviewFixture("VALID_REVIEW_MARKER", valid)),
    ))
    result = reviewer.review(None, "Candidate", round_id="round", cancel_event=Event())
    assert result.context == "VALID_REVIEW_MARKER"
    receipts = review_receipts(result.receipt)
    assert receipts[0]["accounting_incomplete"]
    assert receipts[1]["provider_usage"] == valid["provider_usage"]


def test_invalid_review_context_keeps_its_receipt_and_valid_neighbor():
    reviewer = CombinedResponseReviewer((
        ("invalid_context", ReviewFixture(["not text"], {"plugin": "invalid_context", "provider_usage": {"input_tokens": 5}})),
        ("valid_fixture", ReviewFixture("VALID_NEIGHBOR_MARKER", {"plugin": "valid_fixture"})),
    ))
    result = reviewer.review(None, "Candidate", round_id="round", cancel_event=Event())
    assert result.context == "VALID_NEIGHBOR_MARKER"
    omitted = review_receipts(result.receipt)[0]
    assert omitted["context_reason"] == "invalid_context"
    assert omitted["provider_usage"]["input_tokens"] == 5
    assert not omitted.get("accounting_incomplete")


def test_combined_review_budgets_exact_host_envelope_and_keeps_whole_contexts():
    # Each text separately fits. Escaping plus the retained private candidate
    # and receipt metadata makes the first combination too large.
    reviewer = CombinedResponseReviewer((
        ("large_fixture", ReviewFixture('"' * 700, {"plugin": "large_fixture", "provider_usage": {"input_tokens": 5}})),
        ("small_fixture", ReviewFixture("COMPLETE_SMALL_CONTRIBUTION", {"plugin": "small_fixture"})),
    ), max_payload_bytes=1600)
    candidate = "Candidate " + "\\" * 100
    result = reviewer.review(None, candidate, round_id="round", cancel_event=Event())
    assert result.context == "COMPLETE_SMALL_CONTRIBUTION"
    receipts = review_receipts(result.receipt)
    assert receipts[0]["context_reason"] == "review_envelope_budget"
    assert receipts[0]["provider_usage"]["input_tokens"] == 5
    encoded = encode_review_envelope(round_id="round", response_id="round:response",
                                    response_digest="0" * 64, candidate_text=candidate,
                                    context=result.context, receipt=result.receipt)
    assert len(encoded.encode()) <= 1600


def test_unrepresentable_combined_receipt_budget_is_explicitly_unaccounted():
    reviewer = CombinedResponseReviewer(tuple(
        (f"reviewer_{index}", ReviewFixture(receipt={"plugin": f"reviewer_{index}", "metadata": "x" * 850}))
        for index in range(8)
    ), max_payload_bytes=1024)
    result = reviewer.review(None, "Candidate", round_id="round", cancel_event=Event())
    assert result.context is None
    assert any(receipt.get("accounting_incomplete") for receipt in review_receipts(result.receipt))
    encoded = encode_review_envelope(round_id="round", response_id="round:response", response_digest="0" * 64,
                                    candidate_text=None, context=None, receipt=result.receipt)
    assert len(encoded.encode()) <= 1024


def test_parallel_context_updates_do_not_overwrite_each_other():
    storage = Storage()
    memories = [PostureMemory(storage, "world"), PostureMemory(storage, "world")]
    try:
        def add(index):
            return memories[index].add_experience(**episode(context_id=f"context-{index}"))
        with ThreadPoolExecutor(max_workers=2) as executor:
            saved = list(executor.map(add, range(2)))
            changed = list(executor.map(lambda index: memories[index].revise_experience(
                saved[index]["id"], expected_revision=1, changes={"title": f"Revised in context {index}"}), range(2)))
        assert {record["id"] for record in memories[0].list_experiences(subject_id="subject")} == {record["id"] for record in saved}
        for index in range(2):
            local = memories[index].materials(subject_id="subject", context_id=f"context-{index}")["episodes"]
            assert len(local) == 1 and local[0]["revision"] == 2
            assert local[0]["title"] == changed[index]["title"]
    finally:
        storage.close()


def test_fence_between_read_and_write_does_not_save_prepared_revision():
    from pulse_harness.core.errors import LeaseFenced

    storage = Storage()
    memory = PostureMemory(storage, "world")
    saved = memory.add_experience(**episode())
    calls = 0

    def guard():
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise LeaseFenced("The host writer lease was revoked before persistence.")

    fenced = PostureMemory(storage, "world", guard=guard)
    try:
        with pytest.raises(LeaseFenced):
            fenced.record_feedback(saved["id"], expected_revision=1, verdict="withdrawn",
                                   evidence="A correction prepared by a now-fenced turn.")
        assert calls == 2
        assert memory.get_experience(saved["id"]) == saved
    finally:
        storage.close()


@pytest.mark.parametrize("record_count", [1, 129])
def test_world_publication_revoke_before_physical_commit_rolls_back_posture(monkeypatch, record_count):
    from pulse_system.core.runtime.publication import RuntimePublicationError, RuntimePublicationGate

    storage = Storage()
    memory = PostureMemory(storage, "world")
    saved = memory.add_experience(**episode())
    for index in range(record_count - 1):
        memory.add_experience(**episode(experience_id=f"additional-{index}"))
    gate = RuntimePublicationGate("owner", 1)
    storage.bind_runtime_publication_permit(gate.publication_permit)
    ready, proceed = Event(), Event()
    connection_type = type(storage._conn)
    actual_commit = connection_type.commit

    def pause_after_mutation(connection):
        if connection is storage._conn:
            ready.set()
            assert proceed.wait(5), "The test did not release the physical commit boundary."
        return actual_commit(connection)

    try:
        with monkeypatch.context() as fault:
            fault.setattr(connection_type, "commit", pause_after_mutation)
            with ThreadPoolExecutor(max_workers=1) as executor:
                pending = executor.submit(memory.record_feedback, saved["id"], expected_revision=1,
                                          verdict="withdrawn", evidence="A write racing with native shutdown.")
                try:
                    assert ready.wait(5), "The write did not reach its physical commit boundary."
                    assert gate.snapshot().active_publication_transactions == 1
                    gate.revoke(reason="test_posture_shutdown")
                finally:
                    proceed.set()
                with pytest.raises(RuntimePublicationError):
                    pending.result(timeout=5)
        assert memory.get_experience(saved["id"]) == saved
        assert not storage._conn.in_transaction
        assert gate.snapshot().active_publication_transactions == 0
    finally:
        proceed.set()
        storage.close()


def test_parent_cancellation_during_provider_stream_closes_fork_without_learning(tmp_path, monkeypatch):
    monkeypatch.setenv("POSTURE_TEST_KEY", "synthetic-transport-key")
    cancelled, stream_closed = Event(), Event()
    requests = []

    class CancellingStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"choices":[{"index":0,"delta":{"content":"Unfinished work"},"finish_reason":null}]}\n\n'
            cancelled.set()
            yield b'data: [DONE]\n\n'

        def close(self):
            stream_closed.set()

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=CancellingStream())

    storage = Storage()
    memory = PostureMemory(storage, "world")
    memory.add_experience(**episode(context_id=""))
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None, posture_memory=memory, expert_active=False)
    store = HarnessStore(tmp_path / "kernel.db")
    scope = HarnessScope("world", "subject", "session", 0, "owner", turn_id="cancel-mid-stream")
    store.create_session(scope.session_scope())
    store.create_turn(scope, "A task cancelled while the optional computation runs.")
    request = ModelRequest(scope, messages=(), tools=(), cursor=0)
    model = ChatHTTPModelAdapter(
        ChatHTTPConfig("https://fixture.invalid/chat/completions", "posture-cancellation-fixture", credential_env="POSTURE_TEST_KEY"),
        transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(CancellationRequested):
            expert.advisor(store, model, scope).advise(request, cancel_event=cancelled)
        assert len(requests) == 1 and stream_closed.is_set()
        assert expert.store.decisions() == []
        assert not any(message.item_id.startswith(TURN_ADVICE_PREFIX) for message in TranscriptStore(store).messages(scope))
        sessions = expert.trace.sessions_for_world("world")
        assert len(sessions) == 1
        rounds = expert.trace.model_rounds_for_session(sessions[0].scope)
        assert len(rounds) == 1 and rounds[0].status.value == "cancelled"
        usage, accounted = recorded_expert_usage(store, scope, trace=expert.trace)
        assert usage["provider_requests"] == 1 and not accounted
        assert usage["input_tokens"] == usage["output_tokens"] == 0  # Unknown, not certified free.
        expert.close()
        expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None, posture_memory=memory, expert_active=False)
        assert recorded_expert_usage(store, scope, trace=expert.trace) == (usage, accounted)
        other = HarnessScope("world", "subject", "other-session", 0, "owner", turn_id="another-task")
        store.create_session(other.session_scope())
        store.create_turn(other, "An unrelated task in the same subject and context.")
        other_usage, other_accounted = recorded_expert_usage(store, other, trace=expert.trace)
        assert other_usage["provider_requests"] == 0 and other_accounted
        assert expert.store.decisions() == []
    finally:
        expert.close()
        model.close()
        store.close()
        storage.close()


@pytest.mark.parametrize("completed_coverme_first", [False, True])
def test_cancelled_delivery_fork_is_metered_before_host_review_admission_and_after_restart(
    tmp_path, monkeypatch, completed_coverme_first,
):
    from pulse_harness.plugins.coverme import WikiEntry, WikiIndex
    from pulse_system.service.coverme import CoverMeRuntime, recorded_fork_usage

    monkeypatch.setenv("POSTURE_TEST_KEY", "synthetic-transport-key")
    requests, current_cancel = [], {}

    class CancellingReviewStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"choices":[{"index":0,"delta":{"content":"Partial review"},"finish_reason":null}]}\n\n'
            current_cancel["event"].set()
            yield b'data: [DONE]\n\n'

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if "WORK_MATERIAL_JSON" in json.dumps(body["messages"]):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=CancellingReviewStream())
        is_coverme = "UNTRUSTED_REVIEW_DATA_JSON" in json.dumps(body["messages"])
        chunks = [
            {"choices": [{"index": 0, "delta": {"content": '{"mode":"none"}' if is_coverme else "A synthetic candidate"}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 7 if is_coverme else 10, "completion_tokens": 3}},
        ]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content="".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n")

    storage = Storage()
    memory = PostureMemory(storage, "world")
    memory.add_experience(**episode(context_id=""))
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None, posture_memory=memory, expert_active=False)
    index = WikiIndex((WikiEntry("fixture", "synthetic candidate", "A synthetic source for cancellation accounting.",
                                 "https://example.invalid/synthetic-source"),))
    cover = (CoverMeRuntime(tmp_path / "coverme.db", index, guard=lambda: None)
             if completed_coverme_first else None)
    store = HarnessStore(tmp_path / "kernel.db")
    scope = HarnessScope("world", "subject", "session", 0, "owner", turn_id="delivery-cancel")
    model = ChatHTTPModelAdapter(
        ChatHTTPConfig("https://fixture.invalid/chat/completions", "posture-review-cancellation-fixture", credential_env="POSTURE_TEST_KEY"),
        transport=httpx.MockTransport(handler))
    actual_stream = model.stream

    def observe_cancellation(request, *, cancel_event=None):
        current_cancel["event"] = cancel_event
        return actual_stream(request, cancel_event=cancel_event)

    monkeypatch.setattr(model, "stream", observe_cancellation)
    reviewer = expert.posture_reviewer(store, model, scope)
    if cover is not None:
        reviewer = CombinedResponseReviewer((("CoverMe", cover.reviewer(store, model, scope)),
                                             ("expert_computation", reviewer)))
    runner = TurnRunner(store, model_adapter=model, tool_provider=NoTools(),
                        response_reviewer=reviewer)
    try:
        assert runner.run(scope, prompt="A task cancelled in its delivery review.").status is TurnStatus.CANCELLED
        assert len(requests) == 2 + completed_coverme_first
        usage, accounted = recorded_expert_usage(store, scope, trace=expert.trace)
        assert usage["provider_requests"] == 1 and not accounted
        if cover is not None:
            cover_usage, cover_accounted = recorded_fork_usage(store, scope, trace=cover.store)
            assert cover_usage == {"input_tokens": 7, "output_tokens": 3, "cached_tokens": 0,
                                   "cache_write_tokens": 0, "provider_requests": 1}
            assert cover_accounted
        assert expert.store.decisions() == []
        assert not any(message.item_id.startswith(RESPONSE_REVIEW_PREFIX) for message in TranscriptStore(store).messages(scope))
        runner.close()
        expert.close()
        if cover is not None:
            cover.close()
        store.close()
        store = HarnessStore(tmp_path / "kernel.db")
        expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None, posture_memory=memory, expert_active=False)
        assert recorded_expert_usage(store, scope, trace=expert.trace) == (usage, accounted)
        if cover is not None:
            cover = CoverMeRuntime(tmp_path / "coverme.db", index, guard=lambda: None)
            assert recorded_fork_usage(store, scope, trace=cover.store) == (cover_usage, cover_accounted)
            other = HarnessScope("world", "subject", "session", 0, "owner", turn_id="unrelated-task")
            store.create_turn(other, "An unrelated task in the same session.")
            other_usage, other_accounted = recorded_fork_usage(store, other, trace=cover.store)
            assert other_usage["provider_requests"] == 0 and other_accounted
        assert len(requests) == 2 + completed_coverme_first and expert.store.decisions() == []
    finally:
        runner.close()
        expert.close()
        if cover is not None:
            cover.close()
        store.close()
        storage.close()


def test_complete_prompt_budget_preserves_experience_boundaries_and_exposes_omissions():
    storage = Storage()
    memory = PostureMemory(storage, "world")
    try:
        memory.add_experience(**episode(
            conditions={"all": ["Relevant condition " + "x" * 700 for _ in range(8)]},
            counterexamples=["Preserve exact task scope " + "y" * 1800 for _ in range(3)],
        ))
        posture = pack_posture_materials(memory.materials(subject_id="subject", context_id="origin"))
        assert len(posture["episodes"]) == 1
        posture["omitted_posture_revisions"] = [{"id": str(index) + "z" * 155, "revision": 1} for index in range(127)]
        before = json.dumps(posture, sort_keys=True)
        view = {"messages": [{"role": "user", "content": "q" * 4300} for _ in range(4)],
                "latest_tool_results": '"' * 6000}
        materials = {
            "episodes": [{"text": "u" * 1700} for _ in range(5)],
            "previous_computations": [{"id": f"past-{index}", "source": {}, "situation": "s" * 1000,
                                       "context": "c" * 1800, "outcome": {"result": "o" * 1400},
                                       "judgment": {"text": "j" * 1200}} for index in range(4)],
        }
        prompt = make_work_prompt(view, materials, model_round=1, posture_packet=posture,
                                  review_candidate='"' * 16000, byte_budget=64 * 1024)
        assert len(prompt.encode()) <= 64 * 1024
        packet = json.loads(prompt.split("WORK_MATERIAL_JSON\n", 1)[1])
        visible = packet["posture_experiences"]
        assert visible["episodes"] == posture["episodes"]
        assert visible["offered_posture_revisions"] == posture["offered_posture_revisions"]
        assert visible["omitted_posture_revision_count"] == 127
        assert len(visible["omitted_posture_revisions_digest"]) == 64
        assert "omitted_posture_revisions" not in visible
        assert packet["candidate_response_clipped"]
        assert packet["omitted_previous_computations"] == len(materials["previous_computations"])
        assert packet["omitted_episodes"] == len(materials["episodes"])
        assert json.dumps(posture, sort_keys=True) == before
        with pytest.raises(WorkMaterialBudgetExceeded):
            make_work_prompt({}, {"episodes": [], "previous_computations": []}, model_round=0,
                             posture_packet=posture, byte_budget=1024)
    finally:
        storage.close()


def test_unfit_complete_prompt_skips_both_checkpoints_without_provider_call(tmp_path, monkeypatch):
    storage = Storage()
    memory = PostureMemory(storage, "world")
    saved = memory.add_experience(**episode(context_id=""))
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None, posture_memory=memory, expert_active=False)
    expert.trace.max_payload_bytes = 1024
    store = HarnessStore(tmp_path / "kernel.db")
    scope = HarnessScope("world", "subject", "session", 0, "owner", turn_id="bounded")
    store.create_session(scope.session_scope())
    store.create_turn(scope, "A task with a deliberately insufficient material budget.")
    request = ModelRequest(scope, messages=(), tools=(), cursor=0)
    requests = []
    model = model_fixture(monkeypatch, requests)
    try:
        before = expert.advisor(store, model, scope).advise(request, cancel_event=Event())
        delivery = expert.posture_reviewer(store, model, scope).review(
            request, "A synthetic candidate", round_id="round", cancel_event=Event())
        for result in (before, delivery):
            assert result.context is None
            assert result.receipt["status"] == "materials_exceed_budget"
            assert result.receipt["offered_posture_revisions"] == []
            assert result.receipt["omitted_posture_revisions"] == [{"id": saved["id"], "revision": 1}]
        assert requests == [] and expert.store.decisions() == []
    finally:
        expert.close()
        model.close()
        store.close()
        storage.close()


def test_compacted_work_still_computes_posture_before_action_and_delivery(tmp_path, monkeypatch):
    """A continuing Work must not silently lose both expert checkpoints."""
    requests = []
    kernel_path = tmp_path / "kernel.db"
    scope = HarnessScope("world", "subject", "session", 0, "owner",
                         context_id="work:continuing", turn_id="opening")
    model = model_fixture(monkeypatch, requests)
    store = HarnessStore(kernel_path)
    first = TurnRunner(store, model_adapter=model, tool_provider=NoTools())
    try:
        assert first.run(scope, prompt="Prepare a first useful practice page.").status is TurnStatus.SUCCEEDED
        assert first.run(scope.for_turn("long-history"), prompt="Earlier observations. " * 600).status is TurnStatus.SUCCEEDED
    finally:
        first.close()
        store.close()

    requests.clear()
    # TurnRunner.close() owns the previous provider's lifetime. Reopen the
    # transport along with the Kernel, as a restarted process would.
    model = model_fixture(monkeypatch, requests)
    store = HarnessStore(kernel_path)
    storage = Storage(tmp_path / "world.db")
    memory = PostureMemory(storage, "world")
    memory.add_experience(**episode(scope="subject"))
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None,
                           posture_memory=memory, expert_active=False)
    current = scope.for_turn("later")
    runner = TurnRunner(store, model_adapter=model, tool_provider=NoTools(),
                        turn_advisor=expert.advisor(store, model, current),
                        response_reviewer=expert.posture_reviewer(store, model, current),
                        max_context_tokens=1000)
    try:
        outcome = runner.run(current, prompt="Continue the language practice experience.")
        assert outcome.status is TurnStatus.SUCCEEDED
        decisions = expert.store.turn_decisions(current.as_dict())
        assert {d["computation"]["checkpoint"] for d in decisions} == {"before_action", "delivery"}
        forks = [body for body in requests if "WORK_MATERIAL_JSON" in json.dumps(body["messages"])]
        assert len(forks) == 2
        for body in forks:
            text = next(m["content"] for m in body["messages"]
                        if "WORK_MATERIAL_JSON" in m["content"])
            packet = json.loads(text.split("WORK_MATERIAL_JSON\n", 1)[1])
            rows = packet["current_work"]["messages"]
            assert any(row["item_id"] == "context-window:omitted" for row in rows)
            assert any("Continue the language practice experience." in row["content"] for row in rows)
            assert "Let a visitor experience the central value" in text
        usage, accounted = recorded_expert_usage(store, current, trace=expert.trace)
        assert accounted and usage["provider_requests"] == 2
        assert any(m.content == "Earlier observations. " * 600
                   for m in TranscriptStore(store).messages(current.session_scope()))
    finally:
        runner.close()
        expert.close()
        store.close()
        storage.close()
