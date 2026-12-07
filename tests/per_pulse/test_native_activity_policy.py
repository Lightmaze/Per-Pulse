"""Real native policy journeys with explicit HTTP model-response fixtures.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import json
import random
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_system.core.pulse import activity_policy
from test_pulse_integration import eventually
from test_weekly_host import _settled


def work(id, instruction, steps=1):
    return {"id": id, "kind": "work", "instruction": instruction, "weight": 1,
            "min_steps": steps, "max_steps": steps}


def rest(seconds):
    return {"id": "rest", "kind": "rest", "weight": 1,
            "min_seconds": seconds, "max_seconds": seconds}


def fixture_app(tmp_path, monkeypatch, decide, *, limit=4, rounds=4, spontaneous_rate=0,
                adaptive_connections=True, include_history=False, request_trace=None):
    monkeypatch.setenv("PER_PULSE_PLAN_FIXTURE_KEY", "synthetic-credential")
    requests = []

    def factory(scope):
        def handler(request):
            messages = json.loads(request.content)["messages"]
            current = messages[max((i for i, m in enumerate(messages) if m["role"] == "user"), default=0):]
            results = [json.loads(m["content"]) for m in current if m["role"] == "tool"]
            requests.append((scope, json.dumps(current[0])))
            action = decide(json.dumps(current if include_history else current[0]), results)
            if request_trace is not None:
                # This opt-in trace is limited to the synthetic provider fixture.
                # Preserve the actual model-visible history and emitted action,
                # not just the first user message (identical across rounds).
                request_trace.append({
                    "scope": repr(scope), "request_index": len(requests),
                    "messages": messages, "decision": action,
                })
            if action:
                name, arguments = action
                delta = {"tool_calls": [{"index": 0, "id": f"fixture-{len(requests)}",
                    "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}
                finish = "tool_calls"
            else:
                delta, finish = {"content": "Completed this fixture step."}, "stop"
            frames = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                      {"choices": [], "usage": {"prompt_tokens": 32, "completion_tokens": 8, "total_tokens": 40}}]
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content="".join(
                "data: " + json.dumps(f) + "\n\n" for f in frames) + "data: [DONE]\n\n")
        return ChatHTTPModelAdapter(ChatHTTPConfig("https://fixture.invalid/chat/completions",
            "native-plan-fixture", credential_env="PER_PULSE_PLAN_FIXTURE_KEY", max_retries=0),
            transport=httpx.MockTransport(handler))

    def app(*, posture=False):
        return create_app(tmp_path, pulse=PulseSettings(enabled=True, spontaneous_rate=spontaneous_rate,
            refractory_seconds=0, check_interval_seconds=.01, max_background_pulses_per_hour=limit,
            adaptive_connections=adaptive_connections,
            max_background_provider_tokens_per_hour=800, background_provider_token_reservation=60,
            max_background_main_model_rounds_per_turn=rounds),
            posture=posture, model_factory=factory, allow_workspace_actions=True, auto_apply_edits=True)
    return app, requests


def local_plan(client, center):
    return next((p for p in client.get("/api/pulse").json().get("activityPlans", [])
                 if p["center_id"] == center), None)


def test_sampled_rest_survives_restart_then_native_work_creates_and_returns_artifact(tmp_path, monkeypatch):
    rng = random.Random(0)  # actual scaled-weight sampler: rest, then work
    original = activity_policy.sample
    monkeypatch.setattr(activity_policy, "sample", lambda options, now, seq: original(options, now, seq, rng))
    options = [work("synthesis", "ACTIVITY_SYNTHESIZE"), rest(4)]

    def decide(text, results):
        if "ACTIVITY_SYNTHESIZE" in text:
            if not results:
                return "read_file", {"path": "verified-source.md"}
            if len(results) == 1:
                assert "Verified measurement: 42." in json.dumps(results[-1])
                return "mutate_file", {"path": "verified-result.md", "expected_digest": None,
                                       "content": "Measured result: 42.\n"}
            if len(results) == 2:
                return "work", {"op": "report", "kind": "result", "note": "Verified result ready.",
                                "artifact_path": "verified-result.md"}
        elif "BUILD_SOURCE" in text and not results:
            return "mutate_file", {"path": "verified-source.md", "expected_digest": None,
                                   "content": "Verified measurement: 42.\n"}
        elif "SET_ACTIVITY_PLAN" in text and not results:
            return "attention", {"op": "plan", "options": options}
        return None

    app, requests = fixture_app(tmp_path, monkeypatch, decide, limit=1)
    with TestClient(app(), base_url="http://localhost") as client:
        source = client.post("/api/pages", json={"title": "Measurement", "instruction": "BUILD_SOURCE"}).json()["page"]["id"]
        _settled(client, source)
        assert (tmp_path / "workspace" / "verified-source.md").read_text() == "Verified measurement: 42.\n"
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 8}).status_code == 200
        target = client.post("/api/pages", json={"title": "Synthesis", "instruction": "SET_ACTIVITY_PLAN"}).json()["page"]["id"]
        runtime = client.app.state.pages.runtime
        center = runtime.world.get_task_front(target).center_id
        world, subject = runtime.world_id, runtime.continuity_engram_id
        plan = eventually(lambda: local_plan(client, center), lambda p: p and (p.get("selected") or {}).get("kind") == "rest")
        wake_at = plan["selected"]["wake_at"]
        source_action = plan["sourceActionId"]
        assert source_action and plan["sourceEventId"]
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        before = len(requests)
    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert runtime.world_id == world and runtime.continuity_engram_id == subject
        assert local_plan(client, center)["selected"]["wake_at"] == wake_at
        assert local_plan(client, center)["sourceActionId"] == source_action
        assert len(requests) == before
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        home = eventually(lambda: client.get("/api/pages/home").json(),
            lambda v: any(m.get("reportedArtifact") and m.get("sourcePageId") == target for m in v["messages"]), timeout=20)
        plan = local_plan(client, center)
        assert plan["lastWake"]["reason"] == "biological_clock"
        assert plan["lastWake"]["plannedAt"] == wake_at
        assert plan["lastWake"]["observedAt"] >= wake_at
        assert plan["lastWake"]["policy_source"]["sourceActionId"] == source_action
        assert "outcome_preference" not in plan["lastWake"]
        report = next(m for m in home["messages"] if m.get("sourcePageId") == target and m.get("reportedArtifact"))
        assert report["sourceMessageId"] and report["reportedArtifact"]["path"] == "verified-result.md"
        artifact = next(a for a in client.get(f"/api/pages/{target}").json()["artifacts"] if a["path"] == "verified-result.md")
        assert client.get(f"/api/pages/{target}/artifacts/{artifact['actionId']}/download").content == b"Measured result: 42.\n"
        roots = [e for e in runtime.causal_ledger.list_events(world_id=world, limit=100)
                 if e.metadata.get("context_pulse") == "intended_activity"]
        assert len(roots) == 1
        assert roots[0].center_id == center and roots[0].engram_id == subject
        assert roots[0].metadata["activity_selection"]["policy_source"]["sourceActionId"] == source_action
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] >= 3
        assert all(scope.engram_id == subject for scope, _ in requests)


def test_replacing_policy_cancels_only_queued_previous_activation(tmp_path, monkeypatch):
    def decide(text, results):
        if "SET_OLD" in text and not results:
            return "attention", {"op": "plan", "options": [work("old", "ACTIVITY_OLD", 2)]}
        if "SET_NEW" in text and not results:
            return "attention", {"op": "plan", "options": [work("new", "ACTIVITY_NEW")]}
        if "ACTIVITY_NEW" in text and not results:
            return "mutate_file", {"path": "new-plan.md", "expected_digest": None, "content": "New choice.\n"}
        return None
    app, requests = fixture_app(tmp_path, monkeypatch, decide)
    with TestClient(app(), base_url="http://localhost") as client:
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 1}).status_code == 200
        target = client.post("/api/pages", json={"title": "Choice", "instruction": "SET_OLD"}).json()["page"]["id"]
        runtime = client.app.state.pages.runtime
        center = runtime.world.get_task_front(target).center_id
        def queued_old():
            return next((e for e in runtime.causal_ledger.list_events(world_id=runtime.world_id, limit=100)
                         if e.metadata.get("context_pulse") == "intended_activity" and e.status.value == "queued"
                         and e.content == "ACTIVITY_OLD"), None)
        old = eventually(queued_old, lambda e: e is not None and
            client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 1 and
            any(r.status.value == "settled" and r.content == "ACTIVITY_OLD"
                for r in runtime.causal_ledger.list_events(world_id=runtime.world_id, limit=100)), timeout=15)
        assert sum("ACTIVITY_OLD" in text for _, text in requests if "SET_OLD" not in text) == 1
        assert client.post(f"/api/pages/{target}/messages", json={"content": "SET_NEW"}).status_code == 202
        plan = eventually(lambda: local_plan(client, center), lambda p: p and p["version"] == 2)
        assert plan["options"][0]["id"] == "new"
        assert runtime.causal_ledger.get_event(old.id).status.value == "cancelled"
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 4}).status_code == 200
        eventually(lambda: (tmp_path / "workspace" / "new-plan.md").exists(), bool, timeout=15)
        assert (tmp_path / "workspace" / "new-plan.md").read_text() == "New choice.\n"
        assert runtime.causal_ledger.get_event(old.id).status.value == "cancelled"


@pytest.mark.parametrize("options", [[work("x", "test", 0)], [dict(rest(1), weight=True)],
    [dict(rest(1), weight=0)], [rest(1), rest(1)], [dict(rest(1), max_seconds=86401)],
    [dict(rest(1), rated_experience_id="x")],
    [dict(work("x", "test"), rated_experience_id="")],
    [dict(work("x", "test"), rated_experience_id="x" * 129)]])
def test_policy_validation(options):
    with pytest.raises(ValueError):
        activity_policy.validate_options(options)


def test_scaled_weights_and_zero_weight():
    from datetime import datetime, timezone
    rng = random.Random(8)
    opts = [dict(work("a", "test"), weight=1e308), dict(work("b", "test"), weight=1e308),
            dict(rest(1), weight=0)]
    activity_policy.validate_options(opts)
    counts = {"a": 0, "b": 0}
    for _ in range(1000):
        counts[activity_policy.sample(opts, datetime.now(timezone.utc), 0, rng)["id"]] += 1
    assert 400 < counts["a"] < 600


def test_plan_step_follows_native_round_slice_receipt(tmp_path, monkeypatch):
    def decide(text, results):
        if "SET_SLICE" in text and not results:
            return "attention", {"op": "plan", "options": [work("write", "ACTIVITY_SLICE")]}
        if "ACTIVITY_SLICE" in text and not results:
            return "mutate_file", {"path": "slice.md", "expected_digest": None, "content": "Once.\n"}
        return None
    app, requests = fixture_app(tmp_path, monkeypatch, decide, limit=2, rounds=1)
    with TestClient(app(), base_url="http://localhost") as client:
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 2}).status_code == 200
        target = client.post("/api/pages", json={"title": "Sliced work", "instruction": "SET_SLICE"}).json()["page"]["id"]
        runtime = client.app.state.pages.runtime
        center = runtime.world.get_task_front(target).center_id
        plan = eventually(lambda: local_plan(client, center), lambda p: p and p.get("lastCompleted"), timeout=20)
        completed = plan["lastCompleted"]
        assert completed["rootEventId"] != completed["terminalEventId"]
        root = runtime.causal_ledger.get_event(completed["rootEventId"])
        child = runtime.causal_ledger.get_event(completed["terminalEventId"])
        assert child.parent_event_id == root.id and child.status.value == "settled"
        assert child.metadata["context_pulse"] == "provider_continuation"
        assert (tmp_path / "workspace" / "slice.md").read_text() == "Once.\n"
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 2
        # Continuation input retains the activity text. Check physical effects
        # and actual requests, not substring occurrences in its transcript.
        import sqlite3
        with sqlite3.connect(tmp_path / "kernel.db") as conn:
            assert conn.execute("SELECT COUNT(*) FROM actions WHERE tool_name='mutate_file'").fetchone()[0] == 1
        assert len(requests) == 4
        from per_pulse.background_results import background_result_message
        answer_id = background_result_message(runtime, child.id, center)
        assert answer_id
        answer = runtime.causal_ledger.get_event(answer_id)
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        before = len(requests)

    # Enable the existing journal when reopening the same World. Saving the
    # actual result must recover the original activity, not the continuation
    # prompt or a later selected activity. No provider request is necessary.
    with TestClient(app(posture=True), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        from pulse_system.service.native_posture import capture_result_anchor
        anchor = capture_result_anchor(runtime, runtime.continuity_engram_id,
                                       "work:" + center, answer_id)
        assert anchor["result_activity_source"]["root_event_id"] == root.id
        assert anchor["result_activity_source"]["terminal_event_id"] == child.id
        saved = client.post(f"/api/pages/{target}/posture/examples", json={
            "sourceMessageId": answer_id, "title": "Sliced activity result",
            "excerpt": answer.content, "note": "Retain the actual completed activity.",
        })
        assert saved.status_code == 201, saved.text
        record = saved.json()["experience"]
        experience_id = record["id"]
        assert record["encounter"]["situation"] == "ACTIVITY_SLICE"
        assert record["source"]["situation_source"] == anchor["result_activity_source"]
        assert record["sourceAnchor"]["resultMessageId"] == answer_id
        wrong = client.post("/api/pages/home/posture/examples", json={
            "sourceMessageId": answer_id, "title": "Wrong source", "excerpt": answer.content,
        })
        assert wrong.status_code >= 400
        assert len(requests) == before
    with TestClient(app(posture=True), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        record = runtime.harness.posture_memory.get_experience(experience_id)
        assert record["encounter"]["situation"] == "ACTIVITY_SLICE"
        assert record["source"]["situation_source"]["root_event_id"] == root.id
        assert (tmp_path / "workspace" / "slice.md").read_text() == "Once.\n"
        assert len(requests) == before


def test_human_input_wakes_local_rest_without_waiting_for_deadline(tmp_path, monkeypatch):
    def decide(text, results):
        if "SET_REST" in text and not results:
            return "attention", {"op": "plan", "options": [rest(300)]}
        return None
    app, requests = fixture_app(tmp_path, monkeypatch, decide)
    with TestClient(app(), base_url="http://localhost") as client:
        target = client.post("/api/pages", json={"title": "Rest", "instruction": "SET_REST"}).json()["page"]["id"]
        runtime = client.app.state.pages.runtime
        center = runtime.world.get_task_front(target).center_id
        plan = eventually(lambda: local_plan(client, center), lambda p: p and (p.get("selected") or {}).get("kind") == "rest")
        first_deadline = plan["selected"]["wake_at"]
        before = len(requests)
        assert client.post(f"/api/pages/{target}/messages", json={"content": "A new foreground question."}).status_code == 202
        plan = eventually(lambda: local_plan(client, center), lambda p: p and p.get("lastWake"))
        assert plan["lastWake"]["reason"] == "human_input"
        assert plan["lastWake"]["plannedAt"] == first_deadline
        assert plan["lastWake"]["observedAt"] < first_deadline
        eventually(lambda: len(requests), lambda n: n > before)
        assert any("A new foreground question." in text for _, text in requests)
        assert client.get("/api/pulse").json()["budget"]["used"] == 0


@pytest.mark.parametrize("ordinary_first", [False, True], ids=["two-plans", "ordinary-and-plan"])
def test_two_local_plans_share_new_allowance_after_restart(tmp_path, monkeypatch, ordinary_first):
    """An older busy Work cannot repeatedly take the only newly available slot."""
    if ordinary_first:
        from types import SimpleNamespace
        from pulse_system.core.pulse import context
        monkeypatch.setattr(context, "random", SimpleNamespace(random=lambda: 0.0))

    def decide(text, results):
        if "SET_FIRST_PLAN" in text and not results:
            return "attention", {"op": "plan", "options": [work("source", "ACTIVITY_FIRST_PLAN", 8)]}
        if "SET_SECOND_PLAN" in text and not results:
            return "attention", {"op": "plan", "options": [work("synthesis", "ACTIVITY_SECOND_PLAN", 8)]}
        if ("ACTIVITY_FIRST_PLAN" in text or "BUILD_ORDINARY_SOURCE" in text) and not results:
            return "mutate_file", {"path": "fair-source.md", "expected_digest": None, "content": "Verified measurement: 42.\n"}
        if "ACTIVITY_SECOND_PLAN" in text:
            if not results:
                return "read_file", {"path": "fair-source.md"}
            if len(results) == 1:
                assert "Verified measurement: 42." in json.dumps(results[-1])
                return "mutate_file", {"path": "fair-result.md", "expected_digest": None, "content": "Measured result: 42.\n"}
            if len(results) == 2:
                return "work", {"op": "report", "kind": "result", "note": "Measurement synthesis ready.", "artifact_path": "fair-result.md"}
        return None

    app, _ = fixture_app(tmp_path, monkeypatch, decide, limit=1, spontaneous_rate=int(ordinary_first))
    def roots(runtime):
        return [e for e in runtime.causal_ledger.list_events(world_id=runtime.world_id, limit=100)
                if e.metadata.get("context_pulse") in {"intended_activity", "reentry"}]

    with TestClient(app(), base_url="http://localhost") as client:
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 12}).status_code == 200
        first = client.post("/api/pages", json={"title": "Source", "instruction": "BUILD_ORDINARY_SOURCE" if ordinary_first else "SET_FIRST_PLAN"}).json()["page"]["id"]
        runtime = client.app.state.pages.runtime
        a = runtime.world.get_task_front(first).center_id
        if ordinary_first:
            _settled(client, first)
        else:
            eventually(lambda: local_plan(client, a), bool)
        second = client.post("/api/pages", json={"title": "Synthesis", "instruction": "SET_SECOND_PLAN"}).json()["page"]["id"]
        b = runtime.world.get_task_front(second).center_id
        eventually(lambda: local_plan(client, b), bool)
        world, subject = runtime.world_id, runtime.continuity_engram_id
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        eventually(lambda: roots(runtime), lambda r: len(r) == 1 and r[0].status.value == "settled")
        assert roots(runtime)[0].center_id == a
        if not ordinary_first:
            eventually(lambda: local_plan(client, a), lambda p: bool(p.get("lastCompleted")))
        pending = eventually(lambda: local_plan(client, b), lambda p: bool((p.get("selected") or {}).get("activation_id")))
        pending_id = pending["selected"]["activation_id"]
        assert (tmp_path / "workspace" / "fair-source.md").read_text() == "Verified measurement: 42.\n"
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        assert client.get("/api/pulse").json()["budget"]["used"] == 1

    # Restart with one additional native admission slot, retaining the original
    # World, waiting choice, usage and already created source artifact.
    app, _ = fixture_app(tmp_path, monkeypatch, decide, limit=2, spontaneous_rate=int(ordinary_first))
    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert local_plan(client, b)["selected"]["activation_id"] == pending_id
        assert client.get("/api/pulse").json()["budget"]["used"] == 1
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        admitted = eventually(lambda: roots(runtime), lambda r: len(r) == 2)
        assert [e.center_id for e in admitted] == [a, b]
        assert admitted[1].metadata["activity_selection"]["activation_id"] == pending_id
        home = eventually(lambda: client.get("/api/pages/home").json(),
            lambda v: any(m.get("reportedArtifact") and m.get("sourcePageId") == second for m in v["messages"]), timeout=15)
        result = next(m for m in home["messages"] if m.get("sourcePageId") == second and m.get("reportedArtifact"))
        assert result["sourceMessageId"]
        artifact = next(a for a in client.get(f"/api/pages/{second}").json()["artifacts"] if a["path"] == "fair-result.md")
        assert client.get(f"/api/pages/{second}/artifacts/{artifact['actionId']}/download").content == b"Measured result: 42.\n"
        assert client.get("/api/pulse").json()["budget"]["used"] == 2
        assert all(e.engram_id == subject for e in roots(runtime))


@pytest.mark.parametrize("rating", ["explicit", "ordinary", "withdrawn", "changed-purpose", "harmful-rest",
                                    "linked", "linked-withdrawn", "linked-unrated", "linked-private",
                                    "linked-revised", "linked-shared", "linked-shared-exact",
                                    "linked-set", "linked-set-harmful", "linked-set-withdrawn",
                                    "linked-set-aliases", "linked-set-aliases-withdrawn"])
def test_original_activity_rating_changes_next_work_and_file(tmp_path, monkeypatch, rating):
    """An actual rated result changes a later draw, not an already selected activity."""
    original = activity_policy.sample
    wake_requested = False
    monkeypatch.setattr(activity_policy, "sample",
        lambda options, now, seq: original(options, now, seq, random.Random(
            0 if wake_requested else 19 if "aliases" in rating else 5)))
    phase = "source"
    linked = rating.startswith("linked")
    shared = rating in ("linked-shared", "linked-shared-exact")
    exact_shared = rating == "linked-shared-exact"
    choice_set = rating.startswith("linked-set")
    aliases = "aliases" in rating
    target_id = "recheck" if linked and not exact_shared else "review"
    target_instruction = "ACTIVITY_RECHECK" if linked and not exact_shared else "ACTIVITY_REVIEW"
    rated_outcome = rating not in ("ordinary", "linked-unrated")
    def decide(text, results):
        if "SET_SOURCE_PLAN" in text and not results:
            return "attention", {"op": "plan", "options": [work("review", "ACTIVITY_REVIEW")]}
        if "CLEAR_SOURCE_PLAN" in text and not results:
            return "attention", {"op": "clear_plan"}
        if "SET_TARGET_PLAN" in text and linked:
            if not results:
                return "posture", {"op": "find", "query": "Reviewed original result"}
            if len(results) == 1:
                found = results[0]["output"]["experiences"]
                source = next(e for e in found if e["id"] == record["id"]) if aliases else found[0]
                alternative = next(e for e in found if e["id"] == alias["id"]) if aliases else source
                fallback = work("fallback", "ACTIVITY_FALLBACK")
                if choice_set:
                    return "attention", {"op": "plan", "options": [
                        dict(work(target_id, target_instruction), rated_experience_id=source["id"]),
                        dict(work("recheck-alt", "ACTIVITY_RECHECK_ALTERNATIVE"),
                             rated_experience_id=alternative["id"]),
                        dict(fallback, weight=2), dict(rest(60), weight=0)]}
                if shared:
                    fallback["rated_experience_id"] = source["id"]
                return "attention", {"op": "plan", "options": [
                    dict(work(target_id, target_instruction), rated_experience_id=source["id"]),
                    fallback, dict(rest(60), weight=0)]}
        if "SET_TARGET_PLAN" in text and not results:
            instruction = "ACTIVITY_OTHER_PURPOSE" if rating == "changed-purpose" else "ACTIVITY_REVIEW"
            if rating == "harmful-rest":
                return "attention", {"op": "plan", "options": [rest(300), work("review", instruction)]}
            return "attention", {"op": "plan", "options": [
                work("review", instruction), work("fallback", "ACTIVITY_FALLBACK"),
                dict(rest(60), weight=0)]}
        if "ACTIVITY_REVIEW" in text or "ACTIVITY_RECHECK" in text:
            if phase == "source" and not results:
                return "mutate_file", {"path": "rated-source.md", "expected_digest": None,
                                       "content": "Verified source: 42.\n"}
            if phase == "target":
                if not results:
                    return "read_file", {"path": "rated-source.md"}
                if len(results) == 1:
                    assert "Verified source: 42." in json.dumps(results[-1])
                    return "mutate_file", {"path": "rated-result.md", "expected_digest": None,
                                           "content": "Reviewed source: 42.\n"}
                if len(results) == 2:
                    return "work", {"op": "report", "kind": "result", "note": "Review complete.",
                                    "artifact_path": "rated-result.md"}
        if "ACTIVITY_FALLBACK" in text:
            if not results:
                return "mutate_file", {"path": "rated-result.md", "expected_digest": None,
                                       "content": "Fallback result.\n"}
            if len(results) == 1:
                return "work", {"op": "report", "kind": "result", "note": "Fallback complete.",
                                "artifact_path": "rated-result.md"}
        return None

    app, requests = fixture_app(tmp_path, monkeypatch, decide, limit=1)
    with TestClient(app(posture=True), base_url="http://localhost") as client:
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 12}).status_code == 200
        source = client.post("/api/pages", json={"title": "Review source",
            "instruction": "SET_SOURCE_PLAN"}).json()["page"]["id"]
        runtime = client.app.state.pages.runtime
        center = runtime.world.get_task_front(source).center_id
        plan = eventually(lambda: local_plan(client, center), lambda p: p and p.get("lastCompleted"))
        completed = plan["lastCompleted"]
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        from per_pulse.background_results import background_result_message
        answer_id = background_result_message(runtime, completed["terminalEventId"], center)
        answer = runtime.causal_ledger.get_event(answer_id)
        assert answer and (tmp_path / "workspace" / "rated-source.md").exists()
        saved = client.post(f"/api/pages/{source}/posture/examples", json={
            "sourceMessageId": answer_id, "title": "Reviewed original result", "excerpt": answer.content,
        })
        assert saved.status_code == 201, saved.text
        record = saved.json()["experience"]
        assert record["activityOutcomeEligible"]
        endpoint = f"/api/pages/{source}/posture/experiences/{record['id']}/feedback"
        before = len(requests)
        rated = client.post(endpoint, json={"expectedRevision": record["revision"],
            "verdict": "harmful" if rating in ("harmful-rest", "linked-set-harmful") else "useful",
            "evidence": "The original review produced the needed source.",
            "resultMessageId": answer_id, "resultOnly": True, "activityOutcome": rated_outcome})
        assert rated.status_code == 200, rated.text
        revised = rated.json()["experience"]
        assert bool(revised["feedback"][-1]["source"].get("activity_outcome")) == rated_outcome
        if aliases:
            duplicate = client.post(f"/api/pages/{source}/posture/examples", json={
                "sourceMessageId": answer_id, "title": "Reviewed original result (second example)",
                "excerpt": answer.content,
            })
            assert duplicate.status_code == 201, duplicate.text
            alias = duplicate.json()["experience"]
            assert alias["id"] != record["id"]
            alias_endpoint = f"/api/pages/{source}/posture/experiences/{alias['id']}"
            rerated = client.post(alias_endpoint + "/feedback", json={
                "expectedRevision": alias["revision"], "verdict": "useful",
                "evidence": "The same original result is useful for the alternative.",
                "resultMessageId": answer_id, "resultOnly": True, "activityOutcome": True,
            })
            assert rerated.status_code == 200, rerated.text
            alias = rerated.json()["experience"]
        if rating == "withdrawn":
            withdrawn = client.patch(f"/api/pages/{source}/posture/experiences/{record['id']}", json={
                "expectedRevision": revised["revision"], "changes": {"active": False}})
            assert withdrawn.status_code == 200, withdrawn.text
        assert len(requests) == before
        assert client.post(f"/api/pages/{source}/messages", json={"content": "CLEAR_SOURCE_PLAN"}).status_code == 202
        eventually(lambda: local_plan(client, center), lambda p: p and not p["options"])
        world, subject = runtime.world_id, runtime.continuity_engram_id

    phase = "target"
    app, _ = fixture_app(tmp_path, monkeypatch, decide, limit=2)
    with TestClient(app(posture=True), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        target = client.post("/api/pages", json={"title": "Next review",
            "instruction": "SET_TARGET_PLAN"}).json()["page"]["id"]
        target_center = runtime.world.get_task_front(target).center_id
        planned = eventually(lambda: local_plan(client, target_center), bool)
        if linked:
            assert planned["options"][0]["rated_experience_id"] == record["id"]
            assert planned["options"][0]["instruction"] == target_instruction
            if shared:
                assert planned["options"][1]["rated_experience_id"] == record["id"]
        if rating in ("linked-withdrawn", "linked-private", "linked-set-withdrawn"):
            # The plan already contains the source identity. Revalidate both
            # activity rating withdrawal and a change to local-only scope at
            # the future draw, rather than trusting the saved reference.
            _settled(client, target)
            changes = {"scope": "context"} if rating == "linked-private" else {"active": False}
            updated = client.patch(f"/api/pages/{source}/posture/experiences/{record['id']}", json={
                "expectedRevision": revised["revision"], "changes": changes})
            assert updated.status_code == 200, updated.text
            if rating == "linked-private":
                assert updated.json()["experience"]["active"]
                assert updated.json()["experience"]["scope"] == "context"
                assert not any(e["id"] == record["id"] for e in
                    client.get(f"/api/pages/{target}/posture").json()["experiences"])
                assert local_plan(client, target_center)["options"][0]["rated_experience_id"] == record["id"]
        if aliases:
            assert planned["options"][1]["rated_experience_id"] == alias["id"]
            if rating == "linked-set-aliases-withdrawn":
                _settled(client, target)
                removed = client.patch(alias_endpoint, json={
                    "expectedRevision": alias["revision"], "changes": {"active": False}})
                assert removed.status_code == 200, removed.text
                assert local_plan(client, target_center)["options"][1]["rated_experience_id"] == alias["id"]
        if rating == "linked-revised":
            # The saved plan names the first example, but a later judgment
            # of the very same original result must govern the next draw.
            _settled(client, target)
            duplicate = client.post(f"/api/pages/{source}/posture/examples", json={
                "sourceMessageId": answer_id, "title": "Reconsidered original result",
                "excerpt": answer.content,
            })
            assert duplicate.status_code == 201, duplicate.text
            replacement = duplicate.json()["experience"]
            assert replacement["id"] != record["id"]
            rerated = client.post(
                f"/api/pages/{source}/posture/experiences/{replacement['id']}/feedback", json={
                    "expectedRevision": replacement["revision"], "verdict": "harmful",
                    "evidence": "The same source is now judged inappropriate for this purpose.",
                    "resultMessageId": answer_id, "resultOnly": True, "activityOutcome": True,
                })
            assert rerated.status_code == 200, rerated.text
            latest = rerated.json()["experience"]["feedback"][-1]
            assert latest["created_at"] > revised["feedback"][-1]["created_at"]
            assert local_plan(client, target_center)["options"][0]["rated_experience_id"] == record["id"]
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        historical_rest = None
        if rating == "harmful-rest":
            sleeping = eventually(lambda: local_plan(client, target_center),
                lambda p: p and (p.get("selected") or {}).get("kind") == "rest")
            preference = sleeping["selected"]["outcome_preference"]
            assert preference["prior"]["rest"] == .5
            assert preference["probabilities"]["rest"] > .623
            assert preference["evidence"][0]["root_event_id"] == completed["rootEventId"]
            # Ordinary foreground input must wake the original rest even
            # under a global hold, without requiring a replacement plan or
            # admitting another background root.
            assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
            assert client.post(f"/api/pages/{target}/messages", json={"content": "Wake to review."}).status_code == 202
            _settled(client, target)
            woke = eventually(lambda: local_plan(client, target_center),
                              lambda p: p and p.get("lastWake") and p["selected"] is None)
            assert woke["options"] == sleeping["options"]
            assert woke["sourceActionId"] == sleeping["sourceActionId"]
            historical_rest = woke["lastWake"]
            assert historical_rest["reason"] == "human_input"
            assert historical_rest["plannedAt"] == sleeping["selected"]["wake_at"]
            assert historical_rest["outcome_preference"] == preference
            assert historical_rest["policy_source"]["sourceActionId"] == sleeping["sourceActionId"]
            assert not any(e.center_id == target_center and e.metadata.get("context_pulse") == "intended_activity"
                           for e in runtime.causal_ledger.list_events(world_id=world, limit=100))
            assert client.post(f"/api/pages/{target}/messages", json={"content": "CLEAR_SOURCE_PLAN"}).status_code == 202
            cleared = eventually(lambda: local_plan(client, target_center), lambda p: p and not p["options"])
            assert cleared["lastWake"] == historical_rest
            _settled(client, target)
            wake_requested = True
            assert client.post(f"/api/pages/{target}/messages", json={"content": "SET_TARGET_PLAN"}).status_code == 202
            eventually(lambda: local_plan(client, target_center), lambda p: p and p["options"])
            assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        eventually(lambda: client.get("/api/pages/home").json(),
            lambda v: any(m.get("reportedArtifact") and m.get("sourcePageId") == target
                          for m in v["messages"]), timeout=20)
        learned = rating in ("explicit", "harmful-rest", "linked", "linked-shared-exact",
                             "linked-set", "linked-set-aliases")
        expected = b"Reviewed source: 42.\n" if learned else b"Fallback result.\n"
        artifact = next(a for a in client.get(f"/api/pages/{target}").json()["artifacts"]
                        if a["path"] == "rated-result.md")
        assert client.get(f"/api/pages/{target}/artifacts/{artifact['actionId']}/download").content == expected
        roots = [e for e in runtime.causal_ledger.list_events(world_id=world, limit=100)
                 if e.center_id == target_center and e.metadata.get("context_pulse") == "intended_activity"]
        assert len(roots) == 1
        receipt = roots[0].metadata["activity_selection"]
        assert receipt["activity_id"] == ("recheck-alt" if rating in ("linked-set", "linked-set-aliases")
                                          else target_id if learned else "fallback")
        if rating in ("explicit", "linked", "linked-shared-exact"):
            preference = receipt["outcome_preference"]
            assert preference["prior"][target_id] == .5
            assert preference["probabilities"][target_id] > .623
            assert preference["probabilities"]["rest"] == 0
            assert preference["evidence"][0]["root_event_id"] == completed["rootEventId"]
            assert preference["kl"] <= .15
            if exact_shared:
                assert len(preference["evidence"]) == 1
                assert preference["evidence"][0]["activity_id"] == target_id
                assert "match_kind" not in preference["evidence"][0]
            elif linked:
                assert preference["evidence"][0]["match_kind"] == "model_linked_experience"
                assert preference["evidence"][0]["source_activity_id"] == "review"
                assert preference["evidence"][0]["activity_id"] == target_id
                assert preference["evidence"][0]["experience_id"] == record["id"]
        elif rating == "harmful-rest":
            preference = receipt["outcome_preference"]
            assert preference["probabilities"]["rest"] > .623
        elif rating in ("linked-set", "linked-set-harmful", "linked-set-aliases",
                        "linked-set-aliases-withdrawn"):
            preference = receipt["outcome_preference"]
            prior, probs = preference["prior"], preference["probabilities"]
            assert prior[target_id] == prior["recheck-alt"] == .25
            assert prior["fallback"] == .5
            assert probs["rest"] == 0
            group_mass = probs[target_id] + probs["recheck-alt"]
            if rating == "linked-set-aliases-withdrawn":
                assert probs[target_id] > .25
                assert probs["recheck-alt"] < .25
                assert group_mass < random.Random(19).random()
            else:
                assert probs[target_id] == pytest.approx(probs["recheck-alt"])
                if rating in ("linked-set", "linked-set-aliases"):
                    assert group_mass > (.6772 if aliases else .623)
                else:
                    assert group_mass < .377
            assert preference["kl"] <= .15
            assert len(preference["evidence"]) == 1
            evidence = preference["evidence"][0]
            assert evidence["root_event_id"] == completed["rootEventId"]
            if rating == "linked-set-aliases-withdrawn":
                assert evidence["activity_id"] == target_id
                assert evidence["match_kind"] == "model_linked_experience"
                assert evidence["applicability_experience_id"] == record["id"]
                assert evidence["feedback_id"] == revised["feedback"][-1]["id"]
            else:
                assert evidence["activity_ids"] == [target_id, "recheck-alt"]
                assert evidence["match_kind"] == "model_linked_experience_set"
                if aliases:
                    assert evidence["applicability_experience_ids"] == sorted([record["id"], alias["id"]])
                    assert evidence["feedback_id"] == alias["feedback"][-1]["id"]
                else:
                    assert evidence["applicability_experience_id"] == record["id"]
        elif rating == "linked-revised":
            preference = receipt["outcome_preference"]
            assert preference["prior"][target_id] == .5
            assert preference["probabilities"][target_id] < .377
            assert len(preference["evidence"]) == 1
            evidence = preference["evidence"][0]
            assert evidence["feedback_id"] == latest["id"]
            assert evidence["experience_id"] == replacement["id"]
            assert evidence["applicability_experience_id"] == record["id"]
            assert evidence["root_event_id"] == completed["rootEventId"]
        else:
            assert "outcome_preference" not in receipt
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        root_id = roots[0].id
        expected_projection = ({
            "activityId": receipt["activity_id"], "prior": preference["prior"],
            "probabilities": preference["probabilities"],
            "evidenceCount": len(preference["evidence"]),
        } if learned or rating in ("linked-revised", "linked-set-harmful", "linked-set-aliases-withdrawn") else None)
        assert client.post(f"/api/pages/{target}/messages", json={"content": "CLEAR_SOURCE_PLAN"}).status_code == 202
        eventually(lambda: local_plan(client, target_center), lambda p: p and not p["options"])
        observed = next(a for a in client.get("/api/pulse").json()["recentActivations"]
                        if a["eventId"] == root_id)
        assert observed.get("ratedActivitySelection") == expected_projection
        if historical_rest is not None:
            assert local_plan(client, target_center)["lastWake"] == historical_rest
        assert (tmp_path / "workspace" / "rated-source.md").read_bytes() == b"Verified source: 42.\n"
    with TestClient(app(posture=True), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        observed = next(a for a in client.get("/api/pulse").json()["recentActivations"]
                        if a["eventId"] == root_id)
        assert observed["pageId"] == target
        assert observed.get("ratedActivitySelection") == expected_projection
        if historical_rest is not None:
            assert local_plan(client, target_center)["lastWake"] == historical_rest
        assert client.get(f"/api/pages/{target}/artifacts/{artifact['actionId']}/download").content == expected


@pytest.mark.parametrize("hourly_hold", [False, True], ids=["weekly", "weekly-and-hourly"])
def test_intended_activity_weekly_hold_resumes_original_file_and_home_delivery(
        tmp_path, monkeypatch, hourly_hold):
    """Recover the original activity even when continuation admission must wait."""
    from datetime import datetime, timedelta, timezone
    from pulse_system.core.pulse import context as pulse_context

    # Advance only the count-window query's observation time, not the
    # controller clock: _save(now) uses that clock to check the live lease.
    # The actual SQL count, enqueue guard, token window and runtime fence
    # still run against the original durable records.
    opening = None
    controller = pulse_context.ContextPulseController
    original_used = controller._used
    original_next = controller._next_count_admission_after

    def count_now(now):
        return now if opening is None else max(now, opening)

    def used(self, now, conn=None):
        return original_used(self, count_now(now), conn)

    def next_admission_after(self, now, used):
        return original_next(self, count_now(now), used)

    if hourly_hold:
        monkeypatch.setattr(controller, "_used", used)
        monkeypatch.setattr(controller, "_next_count_admission_after", next_admission_after)

    def decide(text, results):
        if "ACTIVITY_BUDGET_HOLD" in text:
            if not results:
                return "mutate_file", {"path": "held-activity.md", "expected_digest": None,
                                       "content": "Confirmed work before the allowance hold.\n"}
            if len(results) == 1:
                return "work", {"op": "report", "kind": "result",
                                "note": "The retained work is ready.",
                                "artifact_path": "held-activity.md"}
        elif "SET_BUDGET_HOLD" in text and not results:
            return "attention", {"op": "plan",
                                 "options": [work("write", "ACTIVITY_BUDGET_HOLD")]}
        return None

    app, requests = fixture_app(tmp_path, monkeypatch, decide, limit=1 if hourly_hold else 2)
    target_file = tmp_path / "workspace" / "held-activity.md"
    expected = b"Confirmed work before the allowance hold.\n"

    with TestClient(app(), base_url="http://localhost") as client:
        assert client.patch("/api/pulse/weekly-usage",
                            json={"enabled": True, "weeklyLimit": 1}).status_code == 200
        target = client.post("/api/pages", json={
            "title": "Retained activity", "instruction": "SET_BUDGET_HOLD",
        }).json()["page"]["id"]
        runtime = client.app.state.pages.runtime
        center = runtime.world.get_task_front(target).center_id
        world, subject = runtime.world_id, runtime.continuity_engram_id

        def activities():
            return [e for e in runtime.causal_ledger.list_events(world_id=world, limit=100)
                    if e.center_id == center and
                    e.metadata.get("context_pulse") == "intended_activity"]

        def continuation():
            return next((e for e in runtime.causal_ledger.list_events(world_id=world, limit=100)
                         if e.center_id == center and
                         e.metadata.get("context_pulse") == "provider_continuation"), None)

        roots = eventually(activities, lambda es: len(es) == 1 and
                           es[0].status.value == "uncertain", timeout=20)
        root = roots[0]
        if hourly_hold:
            eventually(runtime.pending_provider_continuations,
                       lambda rows: {"center_id": center, "count": 1} in rows)
            eventually(lambda: local_plan(client, center),
                       lambda p: p and (p.get("blocked") or {}).get("status") ==
                       "awaiting_native_continuation")
            assert continuation() is None
            budget = client.get("/api/pulse").json()["budget"]
            assert budget["used"] == budget["limit"] == 1
            assert datetime.fromisoformat(budget["nextAdmissionAfter"]) == (
                root.created_at + timedelta(hours=1))
            child = None
        else:
            child = eventually(continuation, lambda e: e is not None and
                               e.status.value == "queued", timeout=20)
            assert child.parent_event_id == root.id and child.causal_id == root.causal_id
        assert target_file.read_bytes() == expected
        original_mtime = target_file.stat().st_mtime_ns
        plan = local_plan(client, center)
        assert plan["selected"]["remaining_steps"] == 1
        assert not plan.get("lastCompleted")
        selection_id = plan["selected"]["activation_id"]
        usage = client.get("/api/pulse/weekly-usage").json()["usage"]
        assert usage["consumed"] == 1 and usage["held"] == 0
        assert usage["states"]["uncertain"] == 0
        held = client.get(f"/api/pages/{target}").json()["execution"]
        assert held["providerWaiting"] is True and held["recoveryRequired"] is False
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        before = len(requests)

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert runtime.world_id == world and runtime.continuity_engram_id == subject
        assert client.get("/api/pulse").json()["paused"] is True
        if hourly_hold:
            eventually(runtime.pending_provider_continuations,
                       lambda rows: {"center_id": center, "count": 1} in rows)
            assert continuation() is None
        else:
            assert runtime.causal_ledger.get_event(child.id).status.value == "queued"
        assert local_plan(client, center)["selected"]["activation_id"] == selection_id
        assert target_file.stat().st_mtime_ns == original_mtime
        assert len(requests) == before
        # The person explicitly restores spending, then releases the existing
        # activity. Neither action creates a second intended-activity root.
        assert client.patch("/api/pulse/weekly-usage",
                            json={"enabled": True, "weeklyLimit": 3}).status_code == 200
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        if hourly_hold:
            # Observe the held, unpaused subject across multiple native ticks.
            # Weekly spending is restored, but an hour slot is still missing.
            eventually(lambda: local_plan(client, center),
                       lambda p: p and (p.get("blocked") or {}).get("status") ==
                       "awaiting_native_continuation")
            eventually(lambda: datetime.now(timezone.utc),
                       lambda now: now >= root.created_at + timedelta(seconds=3))
            assert client.get("/api/pulse").json()["budget"]["remaining"] == 0
            assert continuation() is None
            assert {"center_id": center, "count": 1} in runtime.pending_provider_continuations()
            assert len(requests) == before
            assert target_file.stat().st_mtime_ns == original_mtime
            assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 1
            assert local_plan(client, center)["selected"]["activation_id"] == selection_id
            # Cross the rolling count-window boundary without advancing the
            # lease or component-state clock. Keep the limit at one. The
            # new admission is later than the root and remains in the window.
            opening = root.created_at + timedelta(hours=1, milliseconds=20)
            child = eventually(continuation, lambda e: e is not None, timeout=20)
            assert child.parent_event_id == root.id and child.causal_id == root.causal_id
        plan = eventually(lambda: local_plan(client, center),
                          lambda p: p and p.get("lastCompleted"), timeout=20)
        assert plan["lastCompleted"]["rootEventId"] == root.id
        assert plan["lastCompleted"]["terminalEventId"] == child.id
        assert runtime.causal_ledger.get_event(child.id).status.value == "settled"
        home = eventually(lambda: client.get("/api/pages/home").json(),
                          lambda v: any(m.get("sourcePageId") == target and m.get("reportedArtifact")
                                        for m in v["messages"]), timeout=20)
        report = next(m for m in home["messages"] if m.get("sourcePageId") == target
                      and m.get("reportedArtifact"))
        assert report["sourceMessageId"]
        assert report["reportedArtifact"]["path"] == "held-activity.md"
        artifact = next(a for a in client.get(f"/api/pages/{target}").json()["artifacts"]
                        if a["path"] == "held-activity.md")
        assert client.get(f"/api/pages/{target}/artifacts/{artifact['actionId']}/download").content == expected
        assert target_file.read_bytes() == expected
        assert target_file.stat().st_mtime_ns == original_mtime
        import sqlite3
        with sqlite3.connect(tmp_path / "kernel.db") as conn:
            assert conn.execute("SELECT COUNT(*) FROM actions WHERE tool_name='mutate_file'").fetchone()[0] == 1
        roots = [e for e in runtime.causal_ledger.list_events(world_id=world, limit=100)
                 if e.center_id == center and e.metadata.get("context_pulse") == "intended_activity"]
        assert [e.id for e in roots] == [root.id]
        if hourly_hold:
            budget = client.get("/api/pulse").json()["budget"]
            assert budget["used"] == budget["limit"] == 1
            assert datetime.fromisoformat(budget["nextAdmissionAfter"]) == (
                child.created_at + timedelta(hours=1))
            assert runtime.pending_provider_continuations() == []
        usage = client.get("/api/pulse/weekly-usage").json()["usage"]
        assert usage["consumed"] == 3 and usage["held"] == 0
        assert usage["states"]["uncertain"] == 0
        assert len(requests) == before + 2
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        before = len(requests)

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert runtime.world_id == world and runtime.continuity_engram_id == subject
        assert local_plan(client, center)["lastCompleted"]["terminalEventId"] == child.id
        assert target_file.stat().st_mtime_ns == original_mtime
        assert client.get(f"/api/pages/{target}/artifacts/{artifact['actionId']}/download").content == expected
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 3
        assert len(requests) == before


def test_weekly_and_hourly_hold_retains_activity_across_user_revision(tmp_path, monkeypatch):
    """A foreground revision must not strand the original safe activity."""
    from datetime import timedelta
    from pulse_system.core.pulse import context as pulse_context

    opening = None
    controller = pulse_context.ContextPulseController
    original_used = controller._used
    original_next = controller._next_count_admission_after

    def count_now(now):
        return now if opening is None else max(now, opening)

    def used(self, now, conn=None):
        return original_used(self, count_now(now), conn)

    def next_admission_after(self, now, used):
        return original_next(self, count_now(now), used)

    monkeypatch.setattr(controller, "_used", used)
    monkeypatch.setattr(controller, "_next_count_admission_after", next_admission_after)
    original = "Confirmed measurement: 42.\n"
    revised = "Revised conclusion: 42 units, not a percentage.\n"

    def decide(text, results):
        messages = json.loads(text)
        first = json.dumps(messages[0])
        if "SET_REVISABLE_HOLD" in first and not results:
            return "attention", {"op": "plan", "options": [work("write", "ACTIVITY_REVISABLE_HOLD")]}
        if "REVISE_HELD_ACTIVITY" in first:
            # The user's foreground turn acknowledges the change. The later
            # native continuation, not the foreground turn, makes the result.
            # The stored event orientation is not the provider transcript:
            # the host projects an attributed system notice for this turn.
            if not any(m["role"] == "system" and m["content"].startswith(
                    "Internal provider continuation, not a user message.")
                    for m in messages[1:]):
                return None
            if not results:
                return "read_file", {"path": "held-measurement.md"}
            if len(results) == 1:
                assert "Confirmed measurement: 42." in json.dumps(results[-1])
                return "mutate_file", {"path": "revised-conclusion.md",
                                       "expected_digest": None, "content": revised}
            if len(results) == 2:
                return "work", {"op": "report", "kind": "result",
                                "note": "Revised conclusion ready.",
                                "artifact_path": "revised-conclusion.md"}
        elif "ACTIVITY_REVISABLE_HOLD" in first and not results:
            return "mutate_file", {"path": "held-measurement.md",
                                   "expected_digest": None, "content": original}
        return None

    app, requests = fixture_app(tmp_path, monkeypatch, decide, limit=1, rounds=6,
                                include_history=True)
    source_file = tmp_path / "workspace" / "held-measurement.md"
    result_file = tmp_path / "workspace" / "revised-conclusion.md"

    def events(runtime, center):
        return [e for e in runtime.causal_ledger.list_events(world_id=runtime.world_id, limit=100)
                if e.center_id == center]

    with TestClient(app(), base_url="http://localhost") as client:
        assert client.patch("/api/pulse/weekly-usage",
                            json={"enabled": True, "weeklyLimit": 1}).status_code == 200
        target = client.post("/api/pages", json={"title": "Measurement",
                             "instruction": "SET_REVISABLE_HOLD"}).json()["page"]["id"]
        runtime = client.app.state.pages.runtime
        center = runtime.world.get_task_front(target).center_id
        world, subject = runtime.world_id, runtime.continuity_engram_id

        def held_root():
            return next((e for e in events(runtime, center)
                         if e.metadata.get("context_pulse") == "intended_activity"
                         and e.status.value == "uncertain"), None)

        root = eventually(held_root, lambda e: e is not None, timeout=20)
        eventually(runtime.pending_provider_continuations,
                   lambda rows: {"center_id": center, "count": 1} in rows)
        selection = local_plan(client, center)["selected"]["activation_id"]
        assert source_file.read_text() == original
        mtime = source_file.stat().st_mtime_ns
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        assert client.post(f"/api/pages/{target}/messages", json={
            "content": "REVISE_HELD_ACTIVITY: use the confirmed measurement in units, not a percentage. "
                       "Continue the same work when the allowance returns.",
        }).status_code == 202

        def settled_revision():
            return next((e for e in events(runtime, center)
                         if e.source.value == "user" and e.seq > root.seq
                         and e.status.value == "settled"), None)

        revision = eventually(settled_revision, lambda e: e is not None, timeout=20)
        assert runtime.causal_ledger.get_event(root.id).metadata.get(
            "provider_continuation_superseded_by") == revision.id
        assert not result_file.exists()
        assert source_file.stat().st_mtime_ns == mtime
        assert not any(e.metadata.get("context_pulse") == "provider_continuation"
                       for e in events(runtime, center))
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 1

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert local_plan(client, center)["selected"]["activation_id"] == selection
        eventually(runtime.pending_provider_continuations,
                   lambda rows: {"center_id": center, "count": 1} in rows)
        assert client.patch("/api/pulse/weekly-usage",
                            json={"enabled": True, "weeklyLimit": 5}).status_code == 200
        opening = root.created_at + timedelta(hours=1, milliseconds=20)
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        plan = eventually(lambda: local_plan(client, center),
                          lambda p: p and p.get("lastCompleted"), timeout=20)
        completed = plan["lastCompleted"]
        assert completed["rootEventId"] == root.id
        child = runtime.causal_ledger.get_event(completed["terminalEventId"])
        assert child.parent_event_id == root.id and child.causal_id == root.causal_id
        assert child.status.value == "settled"
        assert source_file.stat().st_mtime_ns == mtime
        assert source_file.read_text() == original
        assert result_file.read_text() == revised
        home = eventually(lambda: client.get("/api/pages/home").json(),
                          lambda v: any(m.get("sourcePageId") == target and m.get("reportedArtifact")
                                        for m in v["messages"]), timeout=20)
        report = next(m for m in home["messages"] if m.get("sourcePageId") == target
                      and m.get("reportedArtifact"))
        assert report["reportedArtifact"]["path"] == "revised-conclusion.md"
        artifact = next(a for a in client.get(f"/api/pages/{target}").json()["artifacts"]
                        if a["path"] == "revised-conclusion.md")
        assert client.get(f"/api/pages/{target}/artifacts/{artifact['actionId']}/download").content == revised.encode()
        usage = client.get("/api/pulse/weekly-usage").json()["usage"]
        assert usage["consumed"] == 5 and usage["held"] == 0
        assert usage["states"]["uncertain"] == 0
        assert runtime.pending_provider_continuations() == []
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert local_plan(client, center)["lastCompleted"]["rootEventId"] == root.id
        assert source_file.stat().st_mtime_ns == mtime
        assert client.get(f"/api/pages/{target}/artifacts/{artifact['actionId']}/download").content == revised.encode()
        import sqlite3
        with sqlite3.connect(tmp_path / "kernel.db") as conn:
            assert conn.execute("SELECT COUNT(*) FROM actions WHERE tool_name='mutate_file'").fetchone()[0] == 2


@pytest.mark.parametrize("replace_plan", [False, True], ids=["clear", "replace"])
@pytest.mark.parametrize("hourly_hold", [True, False])
def test_plan_revision_retires_held_activity_but_preserves_confirmed_work(tmp_path, monkeypatch, hourly_hold, replace_plan):
    """Clear or replace a held plan, retaining confirmed work for the next purpose."""
    from datetime import timedelta
    from pulse_system.core.pulse import context as pulse_context

    # Use the real weighted sampler: replacement work once, then a long rest.
    # Reuse the old option ID so retirement must follow the plan receipt.
    rng = random.Random(4)
    original_sample = activity_policy.sample
    monkeypatch.setattr(activity_policy, "sample", lambda options, now, seq:
                        original_sample(options, now, seq, rng) if len(options) == 2
                        else original_sample(options, now, seq))
    opening = None
    controller = pulse_context.ContextPulseController
    original_used = controller._used
    original_next = controller._next_count_admission_after

    def count_now(now):
        return now if opening is None else max(now, opening)

    def used(self, now, conn=None):
        return original_used(self, count_now(now), conn)

    def next_admission_after(self, now, used):
        return original_next(self, count_now(now), used)

    monkeypatch.setattr(controller, "_used", used)
    monkeypatch.setattr(controller, "_next_count_admission_after", next_admission_after)
    source_text = "Confirmed measurement: 42.\n"
    archive_text = "Archived measurement: 42 units.\n"

    def decide(text, results):
        messages = json.loads(text)
        first = json.dumps(messages[0])
        if any(m["role"] == "system" and m["content"].startswith(
                "Internal provider continuation, not a user message.")
                for m in messages[1:]):
            # Deliberately try the obsolete effect if the host admits the
            # retired continuation. The model is not the cancellation gate.
            if not results:
                return "mutate_file", {"path": "obsolete-result.md",
                                       "expected_digest": None, "content": "Obsolete.\n"}
            return None
        if "SET_CANCEL_PLAN" in first and not results:
            return "attention", {"op": "plan", "options": [work("old", "ACTIVITY_CANCEL_PLAN")]}
        if "ACTIVITY_CANCEL_PLAN" in first and not results:
            return "mutate_file", {"path": "cancelled-measurement.md",
                                   "expected_digest": None, "content": source_text}
        if "CLEAR_CANCEL_PLAN" in first and not results:
            if replace_plan:
                return "attention", {"op": "plan", "options": [
                    work("old", "ARCHIVE_CONFIRMED_MEASUREMENT"), rest(300)]}
            return "attention", {"op": "clear_plan"}
        if "ARCHIVE_CONFIRMED_MEASUREMENT" in first:
            if not results:
                return "read_file", {"path": "cancelled-measurement.md"}
            if len(results) == 1:
                assert "Confirmed measurement: 42." in json.dumps(results[-1])
                return "mutate_file", {"path": "archive.md",
                                       "expected_digest": None, "content": archive_text}
            if len(results) == 2:
                return "work", {"op": "report", "kind": "result",
                                "note": "Archived measurement.", "artifact_path": "archive.md"}
        return None

    # Keep the allowance ledger attributable to the two intended roots.
    # Adaptive cross-context propagation has separate end-to-end journeys.
    request_trace = []
    app, requests = fixture_app(tmp_path, monkeypatch, decide, limit=1 if hourly_hold else 2,
                                rounds=6, adaptive_connections=False, include_history=True,
                                request_trace=request_trace)
    source = tmp_path / "workspace" / "cancelled-measurement.md"
    obsolete = tmp_path / "workspace" / "obsolete-result.md"

    def activities(runtime, center, kind):
        return [e for e in runtime.causal_ledger.list_events(world_id=runtime.world_id, limit=100)
                if e.center_id == center and e.metadata.get("context_pulse") == kind]

    def assert_usage(runtime, usage, expected):
        if usage["consumed"] == expected and usage["held"] == 0:
            return
        # Read the same durable ledger used by the API, not an inferred
        # request count. Keep failure diagnostics complete even in pytest's
        # abbreviated assertion output.
        state = runtime.storage.load_component_state(
            f"autonomous-provider-week-v1:{runtime.world_id}:{usage['week']}"
        ) or {}
        attempts = []
        for attempt in state.get("attempts", {}).values():
            event = runtime.causal_ledger.get_event(attempt["source_event_id"])
            attempts.append({
                **attempt,
                "source": event.source.value if event else None,
                "content": event.content if event else None,
                "event_status": event.status.value if event else None,
            })
        pytest.fail(json.dumps({
            "expected": expected, "usage": usage, "attempts": attempts,
            "fixture_requests": [{"scope": repr(scope), "input": text} for scope, text in requests],
            "fixture_round_trace": request_trace,
        }, indent=2), pytrace=False)

    with TestClient(app(), base_url="http://localhost") as client:
        assert client.patch("/api/pulse/weekly-usage",
                            json={"enabled": True, "weeklyLimit": 1}).status_code == 200
        target = client.post("/api/pages", json={"title": "Measurement",
                             "instruction": "SET_CANCEL_PLAN"}).json()["page"]["id"]
        runtime = client.app.state.pages.runtime
        center = runtime.world.get_task_front(target).center_id
        world, subject = runtime.world_id, runtime.continuity_engram_id
        roots = eventually(lambda: activities(runtime, center, "intended_activity"),
                           lambda es: len(es) == 1 and es[0].status.value == "uncertain", timeout=20)
        root = roots[0]
        child = None
        if hourly_hold:
            eventually(runtime.pending_provider_continuations,
                       lambda rows: {"center_id": center, "count": 1} in rows)
        else:
            children = eventually(lambda: activities(runtime, center, "provider_continuation"),
                                  lambda es: len(es) == 1 and es[0].status.value == "queued", timeout=20)
            child = children[0]
        assert source.read_text() == source_text
        mtime = source.stat().st_mtime_ns
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        assert client.post(f"/api/pages/{target}/messages", json={
            "content": "CLEAR_CANCEL_PLAN: cancel the remaining activity; keep the measurement."
        }).status_code == 202
        plan = eventually(lambda: local_plan(client, center),
                          lambda p: p and p["version"] == 2, timeout=20)
        assert plan["selected"] is None
        if replace_plan:
            assert plan["options"] == [work("old", "ARCHIVE_CONFIRMED_MEASUREMENT"), rest(300)]
            assert plan["sourceActionId"] != root.metadata["activity_selection"]["policy_source"]["sourceActionId"]
        else:
            assert plan["options"] == []
        new_source = plan["sourceActionId"]
        if child is not None:
            cancelled = eventually(lambda: runtime.causal_ledger.get_event(child.id),
                                   lambda e: e.status.value == "cancelled", timeout=20)
            assert cancelled.metadata["context_cancel_reason"] == "activity_plan_replaced"
        # A plan receipt is visible before its foreground turn finishes.
        # Restart only after the exact user revision settles, so this test
        # isolates the held autonomous activity rather than interrupting a
        # different foreground turn at an arbitrary tool boundary.
        revision = eventually(
            lambda: next((e for e in runtime.causal_ledger.list_events(
                world_id=runtime.world_id, limit=100)
                if e.center_id == center and e.source.value == "user"
                and e.seq > root.seq and e.status.value == "settled"), None),
            lambda e: e is not None, timeout=20,
        )
        assert revision.id != root.id
        assert runtime.pending_provider_continuations() == []
        assert source.stat().st_mtime_ns == mtime
        assert not obsolete.exists()
        assert_usage(runtime, client.get("/api/pulse/weekly-usage").json()["usage"], 1)
        before = len(requests)

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert local_plan(client, center)["version"] == 2
        assert local_plan(client, center)["sourceActionId"] == new_source
        assert runtime.pending_provider_continuations() == []
        assert len(requests) == before
        assert client.patch("/api/pulse/weekly-usage",
                            json={"enabled": True, "weeklyLimit": 8 if replace_plan else 5}).status_code == 200
        opening = root.created_at + timedelta(hours=1, milliseconds=20)
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        # The clear case uses a new foreground request. The replacement
        # case must depart autonomously with no further user input.
        if not replace_plan:
            assert client.post(f"/api/pages/{target}/messages", json={
                "content": "ARCHIVE_CONFIRMED_MEASUREMENT: archive only the confirmed source."
            }).status_code == 202
        home = eventually(lambda: client.get("/api/pages/home").json(),
                          lambda v: any(m.get("sourcePageId") == target and m.get("reportedArtifact")
                                        for m in v["messages"]), timeout=20)
        report = next(m for m in home["messages"] if m.get("sourcePageId") == target
                      and m.get("reportedArtifact"))
        assert report["reportedArtifact"]["path"] == "archive.md"
        artifact = next(a for a in client.get(f"/api/pages/{target}").json()["artifacts"]
                        if a["path"] == "archive.md")
        assert client.get(f"/api/pages/{target}/artifacts/{artifact['actionId']}/download").content == archive_text.encode()
        assert source.read_text() == source_text and source.stat().st_mtime_ns == mtime
        assert not obsolete.exists()
        assert runtime.pending_provider_continuations() == []
        children = activities(runtime, center, "provider_continuation")
        assert [(e.id, e.status.value) for e in children] == (
            [(child.id, "cancelled")] if child is not None else [])
        if replace_plan:
            completed = eventually(lambda: local_plan(client, center),
                                   lambda p: p and p.get("lastCompleted"), timeout=20)
            new_root = runtime.causal_ledger.get_event(completed["lastCompleted"]["rootEventId"])
            assert new_root.id != root.id and new_root.engram_id == subject
            assert new_root.status.value == "settled"
            assert new_root.metadata["activity_selection"]["policy_source"]["sourceActionId"] == new_source
            assert completed["lastCompleted"]["terminalEventId"] == new_root.id
            resting = eventually(lambda: local_plan(client, center),
                                 lambda p: (p.get("selected") or {}).get("kind") == "rest")
            wake_at = resting["selected"]["wake_at"]
            assert {e.id for e in activities(runtime, center, "intended_activity")} == {root.id, new_root.id}
        else:
            assert [e.id for e in activities(runtime, center, "intended_activity")] == [root.id]
        # A Home report is visible as soon as its SELF stimulus is admitted,
        # before the Home model response finishes. Wait for that exact input,
        # not just the artifact projection or the Work's lastCompleted.
        def report_inputs():
            return [e for e in runtime.causal_ledger.list_events(world_id=world, limit=100)
                    if e.source.value == "self"
                    and e.metadata.get("stimulus_class") == "subject_reflection"
                    and e.content.startswith("Selected update from Work ")
                    and "Archived measurement." in e.content]

        home_input, = eventually(report_inputs,
                                 lambda es: len(es) == 1 and es[0].status.value == "settled",
                                 timeout=20)
        from pulse_system.service.weekly_requests import world_source_for_event
        # The four Work rounds and one Home reflection are distinct physical
        # sends. The latter inherits the original Work's causal request pool:
        # autonomous replacement is charged; a user-requested archive is not.
        assert world_source_for_event(runtime.causal_ledger, world, home_input.id) == (
            new_root.id if replace_plan else None)
        archive_calls = [(scope, text) for scope, text in requests
                         if scope.context_id == "work:" + center
                         and "ARCHIVE_CONFIRMED_MEASUREMENT" in text]
        home_calls = [(scope, text) for scope, text in requests
                      if scope.context_id == "" and "Archived measurement." in text]
        assert len(archive_calls) == 4, request_trace
        assert len(home_calls) == 1, request_trace
        usage = client.get("/api/pulse/weekly-usage").json()["usage"]
        ledger = runtime.storage.load_component_state(
            f"autonomous-provider-week-v1:{runtime.world_id}:{usage['week']}"
        ) or {}
        origins = [attempt["source_event_id"] for attempt in ledger.get("attempts", {}).values()
                   if attempt["status"] == "completed"]
        expected_origins = {root.id: 1}
        if replace_plan:
            expected_origins[new_root.id] = 5
        assert set(origins) == set(expected_origins), origins
        assert_usage(runtime, usage, 6 if replace_plan else 1)
        assert {event_id: origins.count(event_id) for event_id in expected_origins} == expected_origins

        assert usage["states"]["uncertain"] == 0
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        before = len(requests)

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        plan = local_plan(client, center)
        assert plan["sourceActionId"] == new_source
        if replace_plan:
            assert plan["lastCompleted"]["rootEventId"] == new_root.id
            assert plan["selected"]["wake_at"] == wake_at
        else:
            assert plan["options"] == []
        assert runtime.pending_provider_continuations() == []
        assert len(requests) == before
        assert runtime.causal_ledger.get_event(home_input.id).status.value == "settled"
        assert_usage(runtime, client.get("/api/pulse/weekly-usage").json()["usage"],
                     6 if replace_plan else 1)
        assert source.stat().st_mtime_ns == mtime and not obsolete.exists()
        assert client.get(f"/api/pages/{target}/artifacts/{artifact['actionId']}/download").content == archive_text.encode()
        import sqlite3
        with sqlite3.connect(tmp_path / "kernel.db") as conn:
            assert conn.execute("SELECT COUNT(*) FROM actions WHERE tool_name='mutate_file'").fetchone()[0] == 2
