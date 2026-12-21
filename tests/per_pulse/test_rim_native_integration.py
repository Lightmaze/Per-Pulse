"""Actual native RIM selection -> TUNNEL -> restart integration.

Adapted from the upstream P-Pulse RIM #44 source-bound acceptance test,
pinned at 0c696b015c9a94961ffddc6ae87c3bd9e56b6506.
The HTTP model transport below is explicitly scripted. It tests real
World/Kernel/SQLite execution, not provider learning or quality improvement.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import json
import random
import threading
import time

import httpx
import pytest

from per_pulse.service import PageService, PageError
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_system.service.kernel_runtime import KernelHarnessFactory
from pulse_system.service.runtime import RuntimeService, RuntimeServiceConfig, ServiceError
from pulse_system.service.execution_preference import choose
from pulse_system.service.shared_contributions import retained as retained_shared, selected_for_inspection
from pulse_harness.core.errors import ScopeConflict


INSTRUCTION = "Inspect the cache warmup and identify the exact source of startup latency."
START = "Select one collaborator with prior work outcomes"
INSPECT = "Inspect the earlier selected consultation in this Work."
DIRECT = "Consult this already-known collaborator on the new Work."


def _stream(delta, finish="stop"):
    chunks = [
        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        {"choices": [], "usage": {"prompt_tokens": 16, "completion_tokens": 8, "total_tokens": 24}},
    ]
    return httpx.Response(
        200, headers={"content-type": "text/event-stream"},
        content="".join("data: " + json.dumps(part) + "\n\n" for part in chunks)
        + "data: [DONE]\n\n",
    )


def _answer(content):
    return _stream({"content": content})


def _model_factory(state, seen):
    def factory(scope):
        def respond(request):
            body = json.loads(request.content)
            seen.append((scope.engram_id, body))
            last = body["messages"][-1]
            if last["role"] == "tool":
                if last.get("tool_call_id") == "rim-approved-file":
                    return _answer("Approved file work completed in the receiving Work.")
                payload = json.loads(last["content"])
                if isinstance(payload, dict) and "output" in payload:
                    state["tool_output"] = payload["output"]
                return _answer("Consultation prepared in the original Work.")
            if last.get("content") == INSPECT:
                return _stream({"tool_calls": [{
                    "index": 0, "id": "rim-inspect", "type": "function",
                    "function": {"name": "team", "arguments": json.dumps({
                        "op": "inspect", "record_id": state["inspect_record_id"],
                    })},
                }]}, finish="tool_calls")
            if last.get("content") == DIRECT:
                return _stream({"tool_calls": [{
                    "index": 0, "id": "ordinary-consult", "type": "function",
                    "function": {"name": "team", "arguments": json.dumps({
                        "op": "consult", "expert_id": state["good"],
                        "instruction": INSTRUCTION,
                    })},
                }]}, finish="tool_calls")
            if last.get("content") == START:
                arguments = {
                    "op": "consult_adaptive",
                    "candidates": {state["bad"]: 0.6, state["good"]: 0.4},
                    "instruction": INSTRUCTION,
                }
                if "reference_record_id" in state:
                    arguments["contributions"] = [{
                        "record_id": state["reference_record_id"],
                        "excerpt": state["reference_excerpt"],
                    }]
                return _stream({"tool_calls": [{
                    "index": 0, "id": "rim-choice", "type": "function",
                    "function": {"name": "team", "arguments": json.dumps(arguments)},
                }]}, finish="tool_calls")
            if last.get("content") == "BUILD_RIM_APPROVED_ARTIFACT":
                # A separate, explicitly scripted model request after the
                # adaptive choice: the user must approve the *real* file
                # operation in the same receiving Work. This is not proof
                # that a provider learned the source material.
                return _stream({"tool_calls": [{
                    "index": 0, "id": "rim-approved-file", "type": "function",
                    "function": {"name": "mutate_file", "arguments": json.dumps({
                        "path": "rim-choice-followup.txt",
                        "expected_digest": None,
                        "content": "A real approval-gated Work artifact from a scripted model fixture.\n",
                    })},
                }]}, finish="tool_calls")
            if (last.get("content") or "").startswith(INSTRUCTION):
                return _answer("A real native TUNNEL contribution about cache warmup.")
            return _answer("The original Work received and used the collaboration.")

        return ChatHTTPModelAdapter(
            ChatHTTPConfig("https://fixture.invalid/chat/completions",
                           "EXPLICIT_SCRIPTED_RIM_FIXTURE",
                           credential_env="PER_PULSE_RIM_TEST_KEY"),
            transport=httpx.MockTransport(respond),
        )
    return factory


def _world(path, factory):
    config = RuntimeServiceConfig(
        db_path=path / "world.db", workspace=path, harness_kind="kernel",
        mock=False, silence_threshold=0, default_max_wait=0,
        base_spontaneous_rate=0, harness_turn_timeout_sec=5,
        runtime_shutdown_timeout_sec=2,
    )
    harness = KernelHarnessFactory(
        db_path=path / "kernel.db", workspace=path / "files",
        model_factory=factory, allow_unconfigured=factory is None,
        allow_mutations=True,
    )
    return RuntimeService(config, harness_factory=harness)


def _tick(world, predicate, *, seconds=12, drain=True):
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, (
            world.storage.native_team_requests(limit=64),
            world.storage.list_delegations(limit=16),
        )
        # Team TUNNEL results are reconciled outside engine.tick().
        # Mirror the native runtime acceptance loop so rated prior
        # delegations actually settle before we inspect their provenance.
        if drain:
            world._native_team.drain()
            world._reconcile_durable_delegations()
            world._native_work.drain()
        world.engine.tick()
        time.sleep(0.01)


def test_real_rated_outcomes_change_native_team_choice_then_recovery_delivers_once(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("P_PULSE_RIM_POLICY", "1")
    monkeypatch.setenv("PER_PULSE_RIM_TEST_KEY", "EXPLICIT_TEST_ONLY")
    monkeypatch.setattr(random.SystemRandom, "random", lambda self: 0.5)
    state, seen = {}, []
    factory = _model_factory(state, seen)

    world = _world(tmp_path, factory)
    owner = world.continuity_engram_id
    front = world.world.create_task_bundle_for_existing_engram(
        "Startup performance investigation", owner
    ).front
    first = world.engrams.create(auto_name=False).id
    second = world.engrams.create(auto_name=False).id
    state["bad"], state["good"] = sorted([first, second])
    for collaborator in (first, second):
        world.storage.add_center_membership(front.center_id, collaborator)
    records = []
    try:
        for collaborator, outcome in (
            (state["bad"], "discarded"), (state["good"], "adopted")
        ):
            record_id = world.delegate(
                INSTRUCTION, to=collaborator, caller_id=owner,
                center_id=front.center_id, idempotency_key="prior-" + collaborator,
            )
            _tick(world, lambda record_id=record_id:
                  world.storage.get_delegation(record_id)["result_summary"] is not None
                  and world.causal_ledger.find_delegation_result_by_record_id(
                      world.world_id, record_id,
                  ) is not None
                  and not world.harness._active)
            assert world._delegation_result_view(
                world.storage.get_delegation(record_id),
            )["outcome_eligible"]
            if not records:
                # A summary alone is not a rated outcome: the recipient
                # must have the source-bound immutable delivery first.
                with monkeypatch.context() as patch:
                    patch.setattr(
                        world.causal_ledger,
                        "find_delegation_result_by_record_id",
                        lambda *args, **kwargs: None,
                    )
                    assert not world._delegation_result_view(
                        world.storage.get_delegation(record_id),
                    )["outcome_eligible"]
                    with pytest.raises(ServiceError) as premature:
                        world.record_delegation_outcome(record_id, outcome)
                    assert premature.value.error == "delegation_outcome_rejected"
            update = world.record_delegation_outcome(record_id, outcome)
            assert update["outcome"] == outcome
            records.append(record_id)

        # A real, separate Work already contains a completed collaborator
        # result. Selecting one exact excerpt is a narrow material handoff,
        # NOT a cross-Work RIM reward or permission to read its transcript.
        reference_work = world.world.create_task_bundle_for_existing_engram(
            "Earlier startup investigation", owner
        ).front
        world.storage.add_center_membership(reference_work.center_id, state["good"])
        reference_id = world.delegate(
            INSTRUCTION, to=state["good"], caller_id=owner,
            center_id=reference_work.center_id, idempotency_key="source-reference",
        )
        _tick(world, lambda: world.storage.get_delegation(reference_id)["result_summary"] is not None
              and world.causal_ledger.find_delegation_result_by_record_id(
                  world.world_id, reference_id) is not None and not world.harness._active)
        source_text = world.storage.get_delegation(reference_id)["result_summary"]
        state["reference_record_id"] = reference_id
        state["reference_excerpt"] = source_text[:96]
        assert source_text.startswith("A real native TUNNEL contribution")
        assert len(world.storage.list_delegations(caller_id=owner)) == 3
        world.send_task_front_message(front.id, START)
        # Hold the native dispatch while persisting exactly one model-selected
        # consultation: an interrupted process must not resample its target.
        _tick(world, lambda: bool(world.storage.native_team_requests())
              and not world.harness._active, drain=False)
        pending = world.storage.native_team_requests()[0]
        preference = pending["preference"]
        assert pending["status"] == "prepared"
        assert preference["selected_expert_id"] == state["good"]
        assert preference["probabilities"][state["good"]] > 0.4
        assert set(item["id"] for item in preference["evidence"]) == set(records)
        assert len(preference["evidence"]) == 2
        assert all(len(item["sources"]) == 2 for item in preference["evidence"])
        assert preference["kl"] <= 0.15 + 1e-12
        assert len(world.storage.list_delegations(caller_id=owner)) == 3
        assert pending["shared_contributions"][0]["source"]["record_id"] == reference_id
        assert pending["shared_contributions"][0]["source"]["work_id"] == reference_work.id
        saved_request_id = pending["request_id"]
        persisted_preference = json.dumps(preference, sort_keys=True)
    finally:
        world.close()

    monkeypatch.setattr(random.SystemRandom, "random", lambda self: 0.0)
    reopened = _world(tmp_path, factory)
    try:
        # A durable delegate's result_summary may arrive before the causal
        # delivery is reconciled. Keep pumping the real native loop until the
        # exact selected record has a settled result anchor too; checking only
        # the SQLite summary would falsely declare the user-visible return done.
        def _returned_with_origin():
            requests = reopened.storage.native_team_requests()
            if not requests or requests[0]["status"] != "delivered":
                return False
            rows = reopened.storage.list_delegations(caller_id=owner)
            if len(rows) != 4 or not all(row["result_summary"] is not None for row in rows):
                return False
            selected = requests[0]["record_id"]
            return reopened.causal_ledger.find_delegation_result_by_record_id(
                reopened.world_id, selected
            ) is not None

        _tick(reopened, _returned_with_origin)
        recovered = reopened.storage.native_team_requests()[0]
        assert recovered["request_id"] == saved_request_id
        assert json.dumps(recovered["preference"], sort_keys=True) == persisted_preference
        new_record = reopened.storage.get_delegation(recovered["record_id"])
        assert new_record["target_id"] == state["good"]
        assert new_record["task"].startswith(INSTRUCTION)
        assert "Selected contributions shared for review" in new_record["task"]
        assert reference_id in new_record["task"]
        assert new_record["outcome"] is None  # completion never becomes reward
        assert reopened.causal_ledger.find_delegation_result_by_record_id(
            reopened.world_id, new_record["id"]
        ) is not None
        original_request = reopened.causal_ledger.get_event(
            recovered["delegation_event_id"]
        )
        # An operator can inspect the original, fixed choice and its native
        # source IDs after restart, without recomputation or unrelated Works.
        inspected_choice = reopened._native_team._retained_adaptive_choice(
            owner, new_record, original_request, front)
        assert inspected_choice == preference
        assert inspected_choice is not recovered["preference"]
        assert {entry["id"] for entry in inspected_choice["evidence"]} == set(records)
        assert reopened._native_team._retained_adaptive_choice(
            owner, new_record, original_request, reference_work) is None
        # Exercise the ordinary model-facing team.inspect action in the same
        # native Work (not only the read helper). A completed tool response is
        # source-bound and must still show the original selection after reboot.
        state["inspect_record_id"] = new_record["id"]
        state.pop("tool_output", None)
        reopened.send_task_front_message(front.id, INSPECT)
        _tick(reopened, lambda: isinstance(state.get("tool_output"), dict)
              and "adaptive_preference" in state["tool_output"]
              and not reopened.harness._active)
        inspected_output = state["tool_output"]
        assert inspected_output["record_id"] == new_record["id"]
        assert inspected_output["adaptive_preference"] == preference
        assert inspected_output["result"].startswith("A real native TUNNEL contribution")
        # Operator-facing Work projection is the same persisted selection,
        # with source references, and cannot become a cross-Work history feed.
        visible = reopened._native_team.adaptive_choices_for_work(owner, front.id)
        assert visible["workId"] == front.id
        assert len(visible["choices"]) == 1
        projected = visible["choices"][0]
        assert projected["recordId"] == new_record["id"]
        assert projected["selectedExpertId"] == preference["selected_expert_id"]
        assert projected["changedFromReference"] == preference["changed"]
        assert {item["recordId"] for item in projected["evidence"]} == set(records)
        assert projected["resultMessageId"] == reopened.causal_ledger.find_delegation_result_by_record_id(
            reopened.world_id, new_record["id"]).id
        assert reopened._native_team.adaptive_choices_for_work(owner, reference_work.id)["choices"] == []
        assert reopened._native_team.adaptive_choices_for_work(state["bad"], front.id)["choices"] == []

        # Reuse the actual product source-link gate with this same native
        # RuntimeService, rather than standing up a second World or provider.
        page_projection = object.__new__(PageService)
        page_projection.runtime = reopened
        page_projection._lock = threading.RLock()
        user_read = page_projection.adaptive_choices(front.id)
        assert len(user_read["choices"]) == 1
        assert user_read["choices"][0]["resultMessageId"] == projected["resultMessageId"]
        assert {item["sourceMessageId"] for item in user_read["choices"][0]["evidence"]} == {
            item["sourceMessageId"] for item in projected["evidence"]
        }
        assert all(item["sourceMessageId"] for item in user_read["choices"][0]["evidence"])
        assert page_projection.adaptive_choices(reference_work.id)["choices"] == []
        assert user_read["choices"][0]["outcome"] is None
        # The exact finished adaptive result exposed to the user is also a
        # legitimate original-Work source for revisable consent, independent
        # of its immutable outcome assessment.
        assert page_projection.collaborator_feedback(front.id, new_record["id"])["revision"] == 0
        with pytest.raises(ServiceError) as foreign_guidance:
            page_projection.collaborator_feedback(reference_work.id, new_record["id"])
        assert foreign_guidance.value.error == "feedback_source_unavailable"
        with pytest.raises(PageError) as wrong_work:
            page_projection.rate_adaptive_choice(reference_work.id, new_record["id"], "adopted")
        assert wrong_work.value.code == "collaboration_outcome_unavailable"
        with pytest.raises(PageError) as wrong_home:
            page_projection.rate_adaptive_choice("home", new_record["id"], "adopted")
        assert wrong_home.value.code == "collaboration_outcome_unavailable"
        with pytest.raises(PageError) as wrong_value:
            page_projection.rate_adaptive_choice(front.id, new_record["id"], "fabricated")
        assert wrong_value.value.code == "collaboration_outcome_invalid"
        assert reopened.storage.get_delegation(new_record["id"])["outcome"] is None

        explicit_sources = retained_shared(reopened, owner, original_request)
        assert len(explicit_sources) == 1
        assert explicit_sources[0]["source"]["record_id"] == reference_id
        assert selected_for_inspection(reopened, recovered, reference_id) == explicit_sources[0]
        with pytest.raises(ScopeConflict):
            selected_for_inspection(reopened, recovered, records[0])

        # Later explicit contrary feedback changes only the NEXT choice.
        written = page_projection.rate_adaptive_choice(front.id, new_record["id"], "discarded")
        assert written["outcome"] == "discarded" and written["changed"]
        again = page_projection.rate_adaptive_choice(front.id, new_record["id"], "discarded")
        assert again["outcome"] == "discarded" and not again["changed"]
        assert page_projection.adaptive_choices(front.id)["choices"][0]["outcome"] == "discarded"
        with pytest.raises(PageError) as conflict:
            page_projection.rate_adaptive_choice(front.id, new_record["id"], "adopted")
        assert conflict.value.code == "collaboration_outcome_conflict"
        selection_scope = reopened.harness.scope_for(owner, "work:" + front.center_id)
        later = choose(reopened._native_team, selection_scope, front, {
            "candidates": {state["bad"]: 0.6, state["good"]: 0.4},
            "instruction": INSTRUCTION,
        })
        # A contrary rated outcome must lower the underlying preference.
        # At the KL bound, two different preference values can project to
        # the same probabilities: an additional negative outcome may not
        # shift an already-saturated candidate distribution.
        assert (later["feedback_values"][state["good"]]
                < preference["feedback_values"][state["good"]])
        assert (later["probabilities"][state["good"]]
                <= preference["probabilities"][state["good"]] + 1e-12)
        if abs(later["probabilities"][state["good"]] - preference["probabilities"][state["good"]]) < 1e-10:
            assert abs(preference["kl"] - 0.15) < 1e-8
            assert abs(later["kl"] - 0.15) < 1e-8
        assert new_record["id"] in {row["id"] for row in later["evidence"]}
        assert recovered["preference"]["selected_expert_id"] == state["good"]
        for _ in range(3):
            reopened._native_team.drain()
        assert len(reopened.storage.list_delegations(caller_id=owner)) == 4

        # Another Work of the same subject learns from these rated outcomes by default.
        other = reopened.world.create_task_bundle_for_existing_engram(
            "Unrelated private investigation", owner
        ).front
        other_scope = reopened.harness.scope_for(owner, "work:" + other.center_id)
        by_default = choose(reopened._native_team, other_scope, other, {
            "candidates": {state["bad"]: 0.6, state["good"]: 0.4},
            "instruction": INSTRUCTION,
        })
        assert by_default["evidence"]
        assert {item["source_work_id"] for item in by_default["evidence"]} == {front.id}

        # A Work-only note keeps an outcome to its original Work.
        details = {"expected_revision": 0, "content": "Use the proven startup evidence.",
                   "scope": "work", "withdrawn": False}
        assert page_projection.collaborator_feedback(front.id, records[1])["revision"] == 0
        with pytest.raises(PageError) as wrong_feedback_home:
            page_projection.collaborator_feedback("home", records[1])
        assert wrong_feedback_home.value.code == "collaboration_feedback_unavailable"
        for record_id in [*records, new_record["id"]]:
            kept = page_projection.update_collaborator_feedback(front.id, record_id, details)
            assert kept["revision"] == 1
        assert page_projection.collaborator_feedback(front.id, records[1])["current"]["scope"] == "work"
        still_private = choose(reopened._native_team, other_scope, other, {
            "candidates": {state["bad"]: 0.6, state["good"]: 0.4},
            "instruction": INSTRUCTION,
        })
        assert still_private["evidence"] == []
        assert still_private["probabilities"] == still_private["prior"]

        # Sharing the note again lets another Work use that one outcome.
        shared = page_projection.update_collaborator_feedback(front.id, records[1], {
            **details, "expected_revision": 1, "scope": "collaborator",
        })
        assert shared["revision"] == 2
        # A long-lived subject may have many more recent, unrated tasks than
        # the fixed scan window. They must not evict a still-valid, explicitly
        # shared outcome from the *actual* native selection and later TUNNEL.
        for index in range(140):
            reopened.storage.create_delegation(
                owner, state["bad"], f"Later unrated work {index}", "durable_pi",
            )
        assert records[1] not in {
            row["id"] for row in reopened.storage.list_delegations(
                caller_id=owner, limit=128,
            )
        }
        transferred = choose(reopened._native_team, other_scope, other, {
            "candidates": {state["bad"]: 0.6, state["good"]: 0.4},
            "instruction": INSTRUCTION,
        })
        assert transferred["changed"]
        assert transferred["probabilities"][state["good"]] > 0.4
        assert transferred["kl"] <= 0.15 + 1e-12
        assert {item["id"] for item in transferred["evidence"]} == {records[1]}
        assert transferred["evidence"][0]["source_work_id"] == front.id
        assert 2 <= transferred["records_scanned"] < 128
        assert not transferred["history_may_be_incomplete"]

        # A new Work actually executes the existing team tool and native
        # TUNNEL with that operator-shared history; no direct synthetic
        # selection is substituted for this delivered request.
        state.pop("reference_record_id", None)
        state.pop("reference_excerpt", None)
        reopened.send_task_front_message(other.id, START)

        def _shared_choice_delivered():
            requests = [row for row in reopened.storage.native_team_requests(limit=64)
                        if row["work_id"] == other.id and row["status"] == "delivered"]
            if len(requests) != 1:
                return False
            selected = reopened.storage.get_delegation(requests[0]["record_id"])
            return (selected is not None and selected["result_summary"] is not None
                    and reopened.causal_ledger.find_delegation_result_by_record_id(
                        reopened.world_id, selected["id"]) is not None)

        _tick(reopened, _shared_choice_delivered)
        new_choice = next(row for row in reopened.storage.native_team_requests(limit=64)
                          if row["work_id"] == other.id)
        assert new_choice["preference"]["changed"]
        assert {item["id"] for item in new_choice["preference"]["evidence"]} == {records[1]}
        assert new_choice["preference"]["evidence"][0]["source_work_id"] == front.id
        other_visible = page_projection.adaptive_choices(other.id)
        assert len(other_visible["choices"]) == 1
        source = other_visible["choices"][0]["evidence"][0]
        assert source["sourceWorkId"] == front.id
        assert source["sourceMessageId"] == transferred["evidence"][0]["sources"][1]
        assert other_visible["choices"][0]["resultMessageId"]

        # The ordinary (non-adaptive) native consult now actually delivers
        # operator-consented guidance to the chosen collaborator. The host
        # does not need the model to request a second special RIM tool.
        # This Work has not invited the known collaborator yet. A revoked,
        # undelivered consultation must not silently add that participant.
        fresh_other = reopened.world.create_task_bundle_for_existing_engram(
            "Independent Work receiving conditional guidance", owner
        ).front
        def fresh_has_collaborator():
            return any(m.engram_id == state["good"] for m in
                       reopened.storage.list_center_memberships(
                           center_id=fresh_other.center_id))
        assert not fresh_has_collaborator()

        def direct_requests():
            return [row for row in reopened.storage.native_team_requests(limit=64)
                    if row["work_id"] in (other.id, fresh_other.id)
                    and row["arguments"]["op"] == "consult"]

        reopened.send_task_front_message(other.id, DIRECT)
        _tick(reopened, lambda: len(direct_requests()) == 1
              and direct_requests()[0]["status"] == "delivered"
              and reopened.storage.get_delegation(direct_requests()[0]["record_id"])["result_summary"] is not None
              and not reopened.harness._active)
        first_direct = direct_requests()[0]
        delivered_with_note = reopened.storage.get_delegation(first_direct["record_id"])
        assert "Current operator guidance for this collaborator" in delivered_with_note["task"]
        assert "Use the proven startup evidence." in delivered_with_note["task"]
        assert records[1] in delivered_with_note["task"]
        assert records[0] not in delivered_with_note["task"]
        assert first_direct["operator_guidance"][0]["source"]["work_id"] == front.id
        assert first_direct["operator_guidance"][0]["scope"] == "collaborator"
        # The product disclosure shows an actually delivered ordinary consult
        # and a navigable original Work source, never a merely prepared note.
        _tick(reopened, lambda: reopened.causal_ledger.find_delegation_result_by_record_id(
            reopened.world_id, delivered_with_note["id"]) is not None)
        used = page_projection.adaptive_choices(other.id)["guidedConsultations"]
        assert len(used) == 1
        assert used[0]["recordId"] == delivered_with_note["id"]
        assert used[0]["resultMessageId"]
        assert len(used[0]["guidance"]) == 1
        assert used[0]["guidance"][0]["sourceWorkId"] == front.id
        assert used[0]["guidance"][0]["sourceRecordId"] == records[1]
        assert used[0]["guidance"][0]["sourceMessageId"]
        assert used[0]["guidance"][0]["content"] == "Use the proven startup evidence."
        # The finished ordinary consultation can now receive the same
        # explicit, immutable operator outcome as an adaptive consultation.
        # This is a rating of the actual result, not inferred model adoption.
        assert used[0]["outcome"] is None
        with pytest.raises(PageError) as foreign_guided_rating:
            page_projection.rate_adaptive_choice(front.id, first_direct["record_id"], "adopted")
        assert foreign_guided_rating.value.code == "collaboration_outcome_unavailable"
        rated_direct = page_projection.rate_adaptive_choice(
            other.id, first_direct["record_id"], "revised")
        assert rated_direct["changed"] and rated_direct["outcome"] == "revised"
        repeat_direct = page_projection.rate_adaptive_choice(
            other.id, first_direct["record_id"], "revised")
        assert not repeat_direct["changed"]
        rated_guidance_history = page_projection.adaptive_choices(other.id)["guidedConsultations"]
        assert rated_guidance_history[0]["outcome"] == "revised"
        with pytest.raises(PageError) as conflicting_guided_rating:
            page_projection.rate_adaptive_choice(other.id, first_direct["record_id"], "discarded")
        assert conflicting_guided_rating.value.code == "collaboration_outcome_conflict"
        assert page_projection.adaptive_choices("home")["guidedConsultations"] == []
        assert page_projection.adaptive_choices(fresh_other.id)["guidedConsultations"] == []

        # Stage an invitation to the untouched Work, but hold the outbox
        # before first dispatch. Withdrawal must block both the note and an
        # implicit membership change in that receiving Work.
        reopened.send_task_front_message(fresh_other.id, DIRECT)
        _tick(reopened, lambda: len(direct_requests()) == 2
              and any(item["status"] == "prepared" for item in direct_requests())
              and not reopened.harness._active, drain=False)
        staged = next(item for item in direct_requests() if item["status"] == "prepared")
        assert staged["work_id"] == fresh_other.id
        assert staged["operator_guidance"][0]["source"]["record_id"] == records[1]
        assert not fresh_has_collaborator()

        # Withdrawal changes only the next computation, not an already
        # delivered and source-audited historical selection.
        revoked = page_projection.update_collaborator_feedback(front.id, records[1], {
            **details, "expected_revision": 2,
            "scope": "collaborator", "withdrawn": True,
        })
        assert revoked["revision"] == 3
        after_withdrawal = choose(reopened._native_team, other_scope, other, {
            "candidates": {state["bad"]: 0.6, state["good"]: 0.4},
            "instruction": INSTRUCTION,
        })
        # Withdrawal removes Work A's shared evidence from *future* choices.
        # The freshly rated ordinary consultation is independent, native Work B
        # experience: its explicit "revised" outcome is neutral (value 0),
        # but must remain visible as evidence instead of being erased.
        assert {item["id"] for item in after_withdrawal["evidence"]} == {
            first_direct["record_id"]
        }
        assert after_withdrawal["evidence"][0]["source_work_id"] == other.id
        assert after_withdrawal["evidence"][0]["value"] == 0.0
        assert after_withdrawal["probabilities"] == after_withdrawal["prior"]
        assert page_projection.adaptive_choices(other.id)["choices"][0]["evidence"][0]["sourceWorkId"] == front.id
        # Withdrawal changes future eligibility, not the historical proof of
        # what was actually delivered in an already-completed consultation.
        assert page_projection.adaptive_choices(other.id)["guidedConsultations"] == rated_guidance_history
        # Simulate a crash after first TUNNEL enqueue but before its local
        # delivery receipt. Current withdrawal must NOT invalidate an
        # already-published historical event on replay.
        reopened._native_team._finish(first_direct, "prepared")
        reopened._native_team.drain()
        replayed = next(item for item in direct_requests()
                        if item["request_id"] == first_direct["request_id"])
        assert replayed["status"] == "delivered"
        assert replayed["record_id"] == delivered_with_note["id"]
        assert next(item for item in direct_requests()
                    if item["request_id"] == staged["request_id"])["status"] == "blocked"
        assert not fresh_has_collaborator(), (
            "revoked consultation must not silently admit a collaborator")
        assert len([row for row in reopened.storage.list_delegations(caller_id=owner)
                    if row["task"].startswith(INSTRUCTION)
                    and "Current operator guidance" in row["task"]]) >= 1
        # A *new* normal consultation into the same previously untouched
        # Work still executes, now without guidance, and only then admits the
        # invited collaborator through its original native TUNNEL.
        reopened.send_task_front_message(fresh_other.id, DIRECT)
        _tick(reopened, lambda: len(direct_requests()) == 3
              and any(item["status"] == "delivered"
                      and item["request_id"] != first_direct["request_id"]
                      for item in direct_requests())
              and not reopened.harness._active)
        plain = next(item for item in direct_requests()
                     if item["status"] == "delivered"
                     and item["request_id"] != first_direct["request_id"])
        assert "operator_guidance" not in plain
        assert reopened.storage.get_delegation(plain["record_id"])["task"] == INSTRUCTION
        assert fresh_has_collaborator()
        _tick(reopened, lambda: reopened.causal_ledger.find_delegation_result_by_record_id(
            reopened.world_id, plain["record_id"]) is not None and not reopened.harness._active)
        plain_history = page_projection.adaptive_choices(fresh_other.id)["guidedConsultations"]
        assert len(plain_history) == 1
        assert plain_history[0]["recordId"] == plain["record_id"]
        assert plain_history[0]["guidance"] == []
        assert plain_history[0]["resultMessageId"]
        assert reopened.storage.get_delegation(first_direct["record_id"])["task"] == delivered_with_note["task"]
        assert len(reopened.storage.list_engrams()) == 3
    finally:
        reopened.close()


@pytest.mark.parametrize("flag", ["0", "1"])
def test_offline_runtime_never_invents_an_adaptive_team_action(tmp_path, monkeypatch, flag):
    monkeypatch.setenv("P_PULSE_RIM_POLICY", flag)
    runtime = _world(tmp_path, None)
    try:
        assert runtime.harness._rim_policy is (flag == "1")
        assert runtime.storage.native_team_requests(limit=64) == []
        assert runtime.storage.list_delegations() == []
    finally:
        runtime.close()

def test_return_to_old_work_after_other_consultations_and_restart(tmp_path, monkeypatch):
    """Unrelated or undelivered outbox history must not hide completed work."""
    monkeypatch.setenv("P_PULSE_RIM_POLICY", "1")
    monkeypatch.setenv("PER_PULSE_RIM_TEST_KEY", "EXPLICIT_TEST_ONLY")
    monkeypatch.setattr(random.SystemRandom, "random", lambda self: 0.8)
    state, seen = {}, []
    factory = _model_factory(state, seen)

    def pages_for(runtime):
        pages = object.__new__(PageService)
        pages.runtime = runtime
        pages._lock = threading.RLock()
        return pages

    def completed(runtime, work_id, op):
        # Query the real outbox during dispatch; the history padding is added
        # only after these original native consultations have completed.
        for row in runtime.storage.native_team_requests(limit=128):
            if (row.get("work_id") == work_id and row.get("status") == "delivered"
                    and row.get("arguments", {}).get("op") == op):
                record = runtime.storage.get_delegation(row["record_id"])
                result = runtime.causal_ledger.find_delegation_result_by_record_id(
                    runtime.world_id, row["record_id"])
                if record and record["result_summary"] is not None and result is not None:
                    return row
        return None

    world = _world(tmp_path, factory)
    try:
        owner = world.continuity_engram_id
        first = world.world.create_task_bundle_for_existing_engram("Original source review", owner).front
        second = world.world.create_task_bundle_for_existing_engram("Later guided review", owner).front
        noise = world.world.create_task_bundle_for_existing_engram("Other Work", owner).front
        state["bad"], state["good"] = sorted(world.engrams.create(auto_name=False).id for _ in range(2))
        for expert in (state["bad"], state["good"]):
            world.storage.add_center_membership(first.center_id, expert)
        world.send_task_front_message(first.id, START)
        _tick(world, lambda: completed(world, first.id, "consult_adaptive") and not world.harness._active)
        original = completed(world, first.id, "consult_adaptive")
        assert original["preference"]["selected_expert_id"] == state["good"]
        pages = pages_for(world)
        source = pages.adaptive_choices(first.id)["choices"][0]
        assert source["resultMessageId"]
        pages.update_collaborator_feedback(first.id, original["record_id"], {
            "expected_revision": 0, "content": "Check actual cache evidence.",
            "scope": "collaborator", "withdrawn": False,
        })
        world.send_task_front_message(second.id, DIRECT)
        _tick(world, lambda: completed(world, second.id, "consult") and not world.harness._active)
        guided = completed(world, second.id, "consult")
        before = pages.adaptive_choices(second.id)["guidedConsultations"][0]
        assert before["recordId"] == guided["record_id"]
        assert before["resultMessageId"] and before["outcome"] is None
        assert before["guidance"][0]["sourceMessageId"] == source["resultMessageId"]
        # Explicit history-padding fixtures: a delivered status alone has
        # no original delegation/result ID and cannot establish source
        # authority. These outbox rows occupy the history window only.
        # The World is closed and reopened below.
        for index in range(130):
            key = f"native-team-v1:history-padding-{index}"
            world.storage.save_component_state(key, {
                "request_id": key, "world_id": world.world_id, "subject": owner,
                "work_id": noise.id, "center_id": noise.center_id, "status": "delivered",
                "record_id": None, "arguments": {"op": "consult"},
            })
        # Even other undelivered requests within the receiving Work must not
        # consume the completed-result history window.
        for index in range(130):
            key = f"native-team-v1:blocked-receiving-{index}"
            world.storage.save_component_state(key, {
                "request_id": key, "world_id": world.world_id, "subject": owner,
                "work_id": second.id, "center_id": second.center_id, "status": "blocked",
                "record_id": None, "arguments": {"op": "consult"},
            })
        assert len(world.storage.native_team_requests(subject=owner, limit=128)) == 128
        assert guided["request_id"] not in {r["request_id"] for r in world.storage.native_team_requests(subject=owner, limit=128)}
    finally:
        world.close()

    reopened = _world(tmp_path, factory)
    try:
        assert reopened.continuity_engram_id == owner
        pages = pages_for(reopened)
        assert pages.adaptive_choices(first.id)["choices"] == [source]
        projection = pages.adaptive_choices(second.id)
        assert projection["guidedConsultations"] == [before]
        assert not projection["historyMayBeIncomplete"]
        assert pages.adaptive_choices(noise.id)["guidedConsultations"] == []
        with pytest.raises(PageError) as foreign:
            pages.rate_adaptive_choice(noise.id, guided["record_id"], "adopted")
        assert foreign.value.code == "collaboration_outcome_unavailable"
        rated = pages.rate_adaptive_choice(second.id, guided["record_id"], "adopted")
        assert rated["changed"] and rated["outcome"] == "adopted"
        assert not pages.rate_adaptive_choice(second.id, guided["record_id"], "adopted")["changed"]
        saved = pages.update_collaborator_feedback(second.id, guided["record_id"], {
            "expected_revision": 0, "content": "Separate cold and warm startup measurements.",
            "scope": "collaborator", "withdrawn": False,
        })
        assert saved["revision"] == 1
        third = reopened.world.create_task_bundle_for_existing_engram("New startup review", owner).front
        reopened.send_task_front_message(third.id, DIRECT)
        _tick(reopened, lambda: completed(reopened, third.id, "consult") and not reopened.harness._active)
        next_request = completed(reopened, third.id, "consult")
        next_record = reopened.storage.get_delegation(next_request["record_id"])
        assert "Separate cold and warm startup measurements." in next_record["task"]
        next_projection = pages.adaptive_choices(third.id)["guidedConsultations"][0]
        assert next_projection["resultMessageId"]
        assert any(note["sourceRecordId"] == guided["record_id"]
                   and note["sourceMessageId"] == before["resultMessageId"]
                   for note in next_projection["guidance"])
        assert reopened.storage.get_delegation(guided["record_id"])["outcome"] == "adopted"
        assert len(reopened.storage.list_delegations(caller_id=owner)) == 3
    finally:
        reopened.close()

def test_guidance_journal_outlives_the_current_read_window(tmp_path, monkeypatch):
    """Saving a new result must not depend on how many old results were reviewed."""
    monkeypatch.setenv("P_PULSE_RIM_POLICY", "1")
    monkeypatch.setenv("PER_PULSE_RIM_TEST_KEY", "EXPLICIT_TEST_ONLY")
    monkeypatch.setattr(random.SystemRandom, "random", lambda self: 0.8)
    # Shrink only the existing bound to reach the same capacity boundary
    # with actual completed consultations instead of fabricated journal rows.
    monkeypatch.setattr("pulse_system.service.collaborator_feedback.MAX_RECORDS", 2)
    state, seen = {}, []
    factory = _model_factory(state, seen)

    def page_service(runtime):
        pages = object.__new__(PageService)
        pages.runtime = runtime
        pages._lock = threading.RLock()
        return pages

    def completed(runtime, work_id, operation):
        for row in runtime.storage.native_team_requests(
            work_id=work_id, delivered_only=True, limit=8,
        ):
            if row["arguments"]["op"] != operation:
                continue
            record = runtime.storage.get_delegation(row["record_id"])
            if (record is not None and record["result_summary"] is not None
                    and runtime.causal_ledger.find_delegation_result_by_record_id(
                        runtime.world_id, record["id"]) is not None
                    and not runtime.harness._active):
                return row
        return None

    def save(pages, work_id, record_id, content, revision=0, withdrawn=False):
        return pages.update_collaborator_feedback(work_id, record_id, {
            "expected_revision": revision, "content": content,
            "scope": "collaborator", "withdrawn": withdrawn,
        })

    sources = []
    journal_sources = []
    notes = [
        "Retired startup assumption.",
        "Separate warm and cold startup.",
        "Verify the original measurement before reporting.",
    ]
    runtime = _world(tmp_path, factory)
    try:
        owner = runtime.continuity_engram_id
        state["bad"], state["good"] = sorted(
            runtime.engrams.create(auto_name=False).id for _ in range(2)
        )
        pages = page_service(runtime)
        for i, note in enumerate(notes):
            front = runtime.world.create_task_bundle_for_existing_engram(
                f"Reviewed startup Work {i}", owner,
            ).front
            if i == 0:
                for expert in (state["bad"], state["good"]):
                    runtime.storage.add_center_membership(front.center_id, expert)
            runtime.send_task_front_message(front.id, START)
            _tick(runtime, lambda: completed(runtime, front.id, "consult_adaptive"))
            row = completed(runtime, front.id, "consult_adaptive")
            source = pages.adaptive_choices(front.id)["choices"][0]
            assert source["recordId"] == row["record_id"]
            assert source["selectedExpertId"] == state["good"]
            assert source["resultMessageId"]
            saved = save(pages, front.id, row["record_id"], note)
            assert saved["revision"] == 1
            sources.append((front.id, row["record_id"], source["resultMessageId"]))
            # The journal binds the expert-side causal result; the Work link
            # addresses the separate delivered result in the owner\'s history.
            journal_source = saved["source"]
            assert journal_source["work_id"] == front.id
            assert journal_source["record_id"] == row["record_id"]
            event = runtime.causal_ledger.get_event(journal_source["result_event_id"])
            assert event is not None and event.parent_event_id == journal_source["request_event_id"]
            assert event.content == runtime.storage.get_delegation(row["record_id"])["result_summary"]
            journal_sources.append(journal_source)
            if i == 0:
                # The retained withdrawn journal must not occupy a lifetime
                # write slot for unrelated later feedback.
                assert save(pages, front.id, row["record_id"], note, 1, True)["revision"] == 2
        first_work, first_record, _ = sources[0]
        # The journal can hold more active sources than the bounded model read.
        assert save(pages, first_work, first_record, notes[0], 2)["revision"] == 3
        read = runtime._native_team.feedback.applicable(owner, None, state["good"])
        assert len(read["feedback"]) == 2 and read["more"]
        assert save(pages, first_work, first_record, notes[0], 3, True)["revision"] == 4
    finally:
        runtime.close()

    reopened = _world(tmp_path, factory)
    try:
        assert reopened.continuity_engram_id == owner
        pages = page_service(reopened)
        for i, (work_id, record_id, message_id) in enumerate(sources):
            saved = pages.collaborator_feedback(work_id, record_id)
            assert saved["source"] == journal_sources[i]
            assert pages.adaptive_choices(work_id)["choices"][0]["resultMessageId"] == message_id
            assert saved["current"]["content"] == notes[i]
            assert saved["current"]["withdrawn"] is (i == 0)
            assert saved["revision"] == (4 if i == 0 else 1)
        read = reopened._native_team.feedback.applicable(owner, None, state["good"])
        assert not read["more"]
        assert {item["content"] for item in read["feedback"]} == set(notes[1:])

        receiving = reopened.world.create_task_bundle_for_existing_engram(
            "Later Work applying current guidance", owner,
        ).front
        reopened.send_task_front_message(receiving.id, DIRECT)
        _tick(reopened, lambda: completed(reopened, receiving.id, "consult"))
        row = completed(reopened, receiving.id, "consult")
        result = reopened.storage.get_delegation(row["record_id"])
        assert all(note in result["task"] for note in notes[1:])
        assert notes[0] not in result["task"]
        guided = pages.adaptive_choices(receiving.id)["guidedConsultations"][0]
        assert guided["resultMessageId"]
        assert {(item["sourceWorkId"], item["sourceRecordId"], item["sourceMessageId"])
                for item in guided["guidance"]} == set(sources[1:])
        assert len(reopened.storage.list_delegations(caller_id=owner)) == 4
    finally:
        reopened.close()



def test_ordinary_consultation_validates_only_guidance_it_can_use(tmp_path, monkeypatch):
    """A growing journal does not multiply source checks for a four-note consultation."""
    monkeypatch.setenv("P_PULSE_RIM_POLICY", "1")
    monkeypatch.setenv("PER_PULSE_RIM_TEST_KEY", "EXPLICIT_TEST_ONLY")
    monkeypatch.setattr(random.SystemRandom, "random", lambda self: 0.8)
    state, seen = {}, []
    factory = _model_factory(state, seen)

    def pages_for(runtime):
        pages = object.__new__(PageService)
        pages.runtime = runtime
        pages._lock = threading.RLock()
        return pages

    def completed(runtime, work_id):
        for row in runtime.storage.native_team_requests(
            work_id=work_id, delivered_only=True, limit=8,
        ):
            record = runtime.storage.get_delegation(row["record_id"])
            if (record is not None and record["result_summary"] is not None
                    and runtime.causal_ledger.find_delegation_result_by_record_id(
                        runtime.world_id, record["id"]) is not None
                    and not runtime.harness._active):
                return row
        return None

    sources = []
    runtime = _world(tmp_path, factory)
    try:
        owner = runtime.continuity_engram_id
        state["bad"], state["good"] = sorted(
            runtime.engrams.create(auto_name=False).id for _ in range(2)
        )
        pages = pages_for(runtime)
        for i in range(7):
            work = runtime.world.create_task_bundle_for_existing_engram(
                f"Startup review {i}", owner,
            ).front
            if i == 0:
                for expert in (state["bad"], state["good"]):
                    runtime.storage.add_center_membership(work.center_id, expert)
            runtime.send_task_front_message(work.id, DIRECT)
            _tick(runtime, lambda: completed(runtime, work.id))
            row = completed(runtime, work.id)
            record_id = row["record_id"]
            note = f"Review note {i}: confirm the measured startup interval."
            saved = pages.update_collaborator_feedback(work.id, record_id, {
                "expected_revision": 0, "content": note,
                "scope": "collaborator", "withdrawn": False,
            })
            assert saved["revision"] == 1
            sources.append((work.id, record_id, note))
        # Withdrawal keeps the source but makes the latest annotation ineligible.
        work_id, record_id, note = sources[-1]
        pages.update_collaborator_feedback(work_id, record_id, {
            "expected_revision": 1, "content": note,
            "scope": "collaborator", "withdrawn": True,
        })
    finally:
        runtime.close()

    reopened = _world(tmp_path, factory)
    try:
        assert reopened.continuity_engram_id == owner
        receiving = reopened.world.create_task_bundle_for_existing_engram(
            "Later startup Work", owner,
        ).front
        native = reopened._native_team
        feedback = native.feedback
        checked = []
        original_source = feedback._source

        def track_source(work_id, record_id):
            checked.append((work_id, record_id))
            return original_source(work_id, record_id)

        monkeypatch.setattr(feedback, "_source", track_source)
        # The explicit full read must retain every applicable, verified note.
        full = feedback.applicable(owner, receiving.id, state["good"])
        assert len(full["feedback"]) == 6 and not full["more"]
        assert len(checked) == 6
        expected = [(entry["source"]["work_id"], entry["source"]["record_id"])
                    for entry in full["feedback"][:4]]
        assert set(expected) == {(work_id, record_id) for work_id, record_id, _ in sources[2:6]}

        # Measure the real selection calls at admission and delivery, rather than
        # replacing their source resolver or fabricating journal rows.
        validations = []
        original_guidance = native._consultation_guidance

        def track_guidance(*args):
            checked.clear()
            result = original_guidance(*args)
            validations.append(list(checked))
            return result

        monkeypatch.setattr(native, "_consultation_guidance", track_guidance)
        reopened.send_task_front_message(receiving.id, DIRECT)
        _tick(reopened, lambda: completed(reopened, receiving.id))
        row = completed(reopened, receiving.id)
        record = reopened.storage.get_delegation(row["record_id"])
        assert len(validations) >= 2
        assert all(call == expected for call in validations)
        for i, (_, _, note) in enumerate(sources):
            assert (note in record["task"]) is (2 <= i <= 5)
        guided = pages_for(reopened).adaptive_choices(receiving.id)["guidedConsultations"][0]
        assert guided["resultMessageId"]
        assert {(entry["sourceWorkId"], entry["sourceRecordId"])
                for entry in guided["guidance"]} == set(expected)
        assert len(reopened.storage.list_delegations(caller_id=owner)) == 8
    finally:
        reopened.close()


def test_first_ordinary_result_can_teach_next_work_after_restart(tmp_path, monkeypatch):
    """A person can correct a completed direct consult without bootstrapping RIM."""
    monkeypatch.setenv("P_PULSE_RIM_POLICY", "1")
    monkeypatch.setenv("PER_PULSE_RIM_TEST_KEY", "EXPLICIT_TEST_ONLY")
    state, seen = {}, []
    factory = _model_factory(state, seen)

    def pages_for(runtime):
        pages = object.__new__(PageService)
        pages.runtime = runtime
        pages._lock = threading.RLock()
        return pages

    def completed(runtime, work_id):
        for row in runtime.storage.native_team_requests(
                subject=runtime.continuity_engram_id, work_id=work_id,
                delivered_only=True, limit=16):
            if row["arguments"]["op"] != "consult":
                continue
            record = runtime.storage.get_delegation(row["record_id"])
            result = runtime.causal_ledger.find_delegation_result_by_record_id(
                runtime.world_id, row["record_id"])
            if record and record["result_summary"] is not None and result is not None:
                return row
        return None

    note = "Distinguish observed cold-start timing from an estimate."
    world = _world(tmp_path, factory)
    try:
        owner = world.continuity_engram_id
        first = world.world.create_task_bundle_for_existing_engram(
            "First ordinary source review", owner).front
        other = world.world.create_task_bundle_for_existing_engram(
            "Next ordinary review", owner).front
        state["good"] = world.engrams.create(auto_name=False).id
        world.storage.add_center_membership(first.center_id, state["good"])
        world.send_task_front_message(first.id, DIRECT)
        _tick(world, lambda: completed(world, first.id) and not world.harness._active)
        row = completed(world, first.id)
        assert "operator_guidance" not in row
        record_id = row["record_id"]
        pages = pages_for(world)
        assert pages.adaptive_choices(first.id)["choices"] == []
        shown = pages.adaptive_choices(first.id)["guidedConsultations"]
        assert len(shown) == 1 and shown[0]["recordId"] == record_id
        assert shown[0]["guidance"] == [] and shown[0]["resultMessageId"]
        source_message = shown[0]["resultMessageId"]
        assert shown[0]["outcome"] is None
        assert pages.collaborator_feedback(first.id, record_id)["revision"] == 0
        with pytest.raises(PageError) as foreign:
            pages.rate_adaptive_choice(other.id, record_id, "revised")
        assert foreign.value.code == "collaboration_outcome_unavailable"
        assert pages.rate_adaptive_choice(first.id, record_id, "revised")["changed"]
        saved = pages.update_collaborator_feedback(first.id, record_id, {
            "expected_revision": 0, "content": note, "scope": "collaborator",
            "withdrawn": False,
        })
        assert saved["revision"] == 1
    finally:
        world.close()

    reopened = _world(tmp_path, factory)
    try:
        assert reopened.continuity_engram_id == owner
        pages = pages_for(reopened)
        original = pages.adaptive_choices(first.id)["guidedConsultations"][0]
        assert original["resultMessageId"] == source_message
        assert original["guidance"] == [] and original["outcome"] == "revised"
        reopened.send_task_front_message(other.id, DIRECT)
        _tick(reopened, lambda: completed(reopened, other.id) and not reopened.harness._active)
        row = completed(reopened, other.id)
        assert note in reopened.storage.get_delegation(row["record_id"])["task"]
        next_result = pages.adaptive_choices(other.id)["guidedConsultations"]
        assert len(next_result) == 1 and next_result[0]["resultMessageId"]
        assert next_result[0]["guidance"] == [{
            "sourceWorkId": first.id, "sourceRecordId": record_id,
            "sourceMessageId": source_message, "revision": 1, "content": note,
        }]
        assert len(reopened.storage.list_delegations(caller_id=owner)) == 2
    finally:
        reopened.close()
