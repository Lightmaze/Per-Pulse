"""One native World controls provider sends and restores the weekly policy.

Only the HTTP reply is synthetic. The page, Kernel, causal ledger, adapter,
World SQLite, API and restart path are real; no learning claims are made.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient
import httpx

from per_pulse.app import create_app
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter


def _factory(monkeypatch, calls):
    monkeypatch.setenv("PER_PULSE_WEEK_HOST_KEY", "synthetic-credential")

    def handler(request):
        calls.append(request)
        frames = [
            {"choices": [{"index": 0, "delta": {"content": "Fixture result."},
                          "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]
        payload = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"},
            content=payload + "data: [DONE]\n\n",
        )

    def factory(_scope):
        return ChatHTTPModelAdapter(
            ChatHTTPConfig(
                "https://fixture.invalid/chat/completions", "weekly-host-test",
                credential_env="PER_PULSE_WEEK_HOST_KEY",
            ),
            transport=httpx.MockTransport(handler),
        )
    return factory


def _settled(client, page_id):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        view = client.get(f"/api/pages/{page_id}").json()
        if any(m["role"] == "assistant" for m in view["messages"]) and view["page"]["status"] != "working":
            return view
        time.sleep(.05)
    raise AssertionError("The real Kernel did not settle the fixture reply")


def _enqueue_self(runtime, content, key, center_id=None):
    from pulse_system.core.types import CausalEventDomain, CausalEventKind, CausalEventSource
    # Host-owned input, like native ContextPulse reentry. The public user
    # injection API correctly rejects content with an untyped SELF label.
    return runtime.causal_ledger.enqueue(
        world_id=runtime.world_id, flow=None, domain=CausalEventDomain.PULSE,
        kind=CausalEventKind.SPONTANEOUS, source=CausalEventSource.SELF,
        content=content, engram_id=runtime.continuity_engram_id, center_id=center_id,
        idempotency_key=key, runtime_fence=runtime._current_runtime_fence(),
    ).id


def test_host_binds_weekly_gate_but_keeps_direct_user_work_outside_pool(tmp_path, monkeypatch):
    calls = []
    app = create_app(tmp_path, model_factory=_factory(monkeypatch, calls))
    with TestClient(app, base_url="http://localhost") as client:
        status = client.get("/api/pulse/weekly-usage")
        assert status.status_code == 200
        assert status.json()["usage"]["enabled"] is False
        world = client.get("/api/bootstrap").json()["workspaceId"]
        enabled = client.patch(
            "/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 2},
            headers={"x-per-pulse-world": world},
        )
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["usage"]["remaining"] == 2
        page = client.post(
            "/api/pages", json={"title": "Manual task", "instruction": "Write a sentence."}
        )
        assert page.status_code == 201, page.text
        _settled(client, page.json()["page"]["id"])
        assert calls
        before = len(calls)
        continued = client.post(
            f"/api/pages/{page.json()['page']['id']}/messages",
            json={"content": "Continue in the same native Work."},
        )
        assert continued.status_code == 202
        deadline = time.monotonic() + 20
        while len(calls) == before and time.monotonic() < deadline:
            time.sleep(.02)
        assert len(calls) > before
        _settled(client, page.json()["page"]["id"])
        status = client.get("/api/pulse/weekly-usage").json()["usage"]
        assert status["consumed"] == 0
        assert status["remaining"] == 2
        assert status["world_id"] == world

    with TestClient(create_app(tmp_path, model_factory=_factory(monkeypatch, [])),
                    base_url="http://localhost") as client:
        restored = client.get("/api/pulse/weekly-usage").json()["usage"]
        assert restored["enabled"] is True
        assert restored["weekly_limit"] == 2
        assert restored["remaining"] == 2
        assert client.patch(
            "/api/pulse/weekly-usage",
            json={"enabled": False, "weeklyLimit": 2},
        ).status_code == 200
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["enabled"] is False


def test_weekly_api_rejects_unconfigured_spending_and_invalid_world(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as client:
        status = client.get("/api/pulse/weekly-usage").json()["usage"]
        assert not status["enabled"]
        enabled = client.patch(
            "/api/pulse/weekly-usage",
            json={"enabled": True, "weeklyLimit": 10},
        )
        assert enabled.status_code == 409
        assert enabled.json()["error"]["code"] == "provider_unconfigured"
        mismatch = client.patch(
            "/api/pulse/weekly-usage",
            json={"enabled": False, "weeklyLimit": 0},
            headers={"x-per-pulse-world": "another-world"},
        )
        assert mismatch.status_code == 409
        assert status["world_id"] != "another-world"
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["enabled"] is False


def test_native_self_turn_uses_weekly_pool_while_exhaustion_keeps_home_usable(tmp_path, monkeypatch):
    calls = []
    with TestClient(create_app(tmp_path, model_factory=_factory(monkeypatch, calls)),
                    base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 1}).status_code == 200
        _enqueue_self(runtime, "Synthetic autonomous practice.", "fixture-first-self")
        _settled(client, "home")
        usage = client.get("/api/pulse/weekly-usage").json()["usage"]
        assert usage["consumed"] == 1 and usage["remaining"] == 0
        assert usage["states"]["completed"] == 1
        before = len(calls)
        event_id = _enqueue_self(runtime, "Synthetic exhausted continuation.", "fixture-exhausted-self")
        # Drive the ordinary scheduler repeatedly with no allowance. The same
        # durable event waits; no Kernel turn is created and no send occurs.
        for _ in range(3):
            runtime.tick_once()
        event = runtime.causal_ledger.get_event(event_id)
        assert event.status.value == "queued"
        assert len(calls) == before
        sent = client.post("/api/pages/home/messages", json={"content": "A direct user request."})
        assert sent.status_code == 202
        deadline = time.monotonic() + 20
        while len(calls) == before and time.monotonic() < deadline:
            time.sleep(.02)
        assert len(calls) > before
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 1
        assert runtime.causal_ledger.get_event(event_id).status.value == "queued"
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 2}).status_code == 200
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            event = runtime.causal_ledger.get_event(event_id)
            if event.status.value == "settled":
                break
            time.sleep(.02)
        assert event.status.value == "settled"
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 2


def test_paused_native_event_survives_offline_reopen_then_resumes_once(tmp_path, monkeypatch):
    from per_pulse.service import PulseSettings
    settings = PulseSettings(enabled=True, spontaneous_rate=0)
    calls = []
    with TestClient(create_app(tmp_path, pulse=settings, model_factory=_factory(monkeypatch, calls)),
                    base_url="http://localhost") as client:
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 2}).status_code == 200
        runtime = client.app.state.pages.runtime
        event_id = _enqueue_self(runtime, "Synthetic retained practice.", "fixture-retained-self")
        for _ in range(3):
            runtime.tick_once()
        assert runtime.causal_ledger.get_event(event_id).status.value == "queued"
        assert calls == []

    with TestClient(create_app(tmp_path, pulse=settings), base_url="http://localhost") as client:
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        runtime = client.app.state.pages.runtime
        for _ in range(3):
            assert client.get("/api/pulse/observation").status_code == 200
        assert runtime.causal_ledger.get_event(event_id).status.value == "queued"
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 0

    with TestClient(create_app(tmp_path, pulse=settings, model_factory=_factory(monkeypatch, calls)),
                    base_url="http://localhost") as client:
        _settled(client, "home")
        runtime = client.app.state.pages.runtime
        assert runtime.causal_ledger.get_event(event_id).status.value == "settled"
        assert len(calls) == 1
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 1


def test_example_cannot_enable_remote_provider_budget(tmp_path):
    with TestClient(create_app(tmp_path, example=True), base_url="http://localhost") as client:
        reply = client.patch(
            "/api/pulse/weekly-usage",
            json={"enabled": True, "weeklyLimit": 1},
        )
        assert reply.status_code == 409
        assert reply.json()["error"]["code"] == "example_mode"


def test_user_delegation_and_sourced_report_complete_while_autonomous_allowance_is_off(tmp_path, monkeypatch):
    monkeypatch.setenv("PER_PULSE_WEEK_HOST_KEY", "synthetic-credential")
    calls = []
    def factory(scope):
        def handler(request):
            calls.append(request)
            messages = json.loads(request.content)["messages"]
            boundary = max(i for i, item in enumerate(messages) if item["role"] == "user")
            current = messages[boundary:]
            finished_tool = any(item["role"] == "tool" for item in current)
            if not finished_tool and (scope.context_id.startswith("work:") or "Delegate a task." in messages[boundary]["content"]):
                args = ({"op": "report", "kind": "finding", "note": "The delegated finding is ready."}
                        if scope.context_id.startswith("work:") else
                        {"op": "create", "title": "Weekly delegation", "instruction": "Return a small finding."})
                delta = {"tool_calls": [{"index": 0, "id": "fixture-work", "type": "function",
                         "function": {"name": "work", "arguments": json.dumps(args)}}]}
                finish = "tool_calls"
            else:
                delta, finish = {"content": "The delegated work is complete. [Synthetic fixture]"}, "stop"
            frames = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}]
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                content="".join("data: " + json.dumps(item) + "\n\n" for item in frames) + "data: [DONE]\n\n")
        return ChatHTTPModelAdapter(ChatHTTPConfig("https://fixture.invalid/chat/completions", "delegation-week-test",
            credential_env="PER_PULSE_WEEK_HOST_KEY"), transport=httpx.MockTransport(handler))

    with TestClient(create_app(tmp_path, model_factory=factory, posture=False), base_url="http://localhost") as client:
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["enabled"] is False
        assert client.post("/api/pages/home/messages", json={"content": "Delegate a task."}).status_code == 202
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            fronts = client.get("/api/bootstrap").json()["pages"]
            works = [item for item in fronts if item["title"] == "Weekly delegation"]
            if works:
                break
            time.sleep(.03)
        assert works
        _settled(client, works[0]["id"])
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            home = client.get("/api/pages/home").json()
            if sum(item["role"] == "assistant" for item in home["messages"]) >= 2:
                break
            time.sleep(.03)
        assert any(item.get("activation") == "work_report" for item in home["messages"])
        assert len(calls) >= 5
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 0


def test_borrowed_posture_and_coverme_sends_inherit_native_origin_pool(tmp_path):
    """A trace-only reviewer is not a new World root or an unmetered request."""
    from types import SimpleNamespace as Row

    import pytest

    from per_pulse.weekly_host import _source_for_model_request
    from pulse_harness.core.errors import ProviderUnavailable
    from pulse_harness.core.scope import HarnessScope
    from pulse_system.core.types import CausalEventKind as Kind, CausalEventSource as Source
    from pulse_system.service.coverme import _fork_scope as coverme_scope
    from pulse_system.service.expert_computation import _fork_scope as expert_scope
    from pulse_system.service.weekly_requests import WeeklyRequestBudget, WeeklyRequestGate
    from pulse_system.substrate.storage import Storage

    class Ledger:
        def __init__(self, event):
            self.event = event

        def get_turn_for_world(self, turn_id, world_id):
            return Row(event_id="root", engram_id="engram") if (
                turn_id == "turn" and world_id == "world") else None

        def get_event(self, event_id):
            return self.event if event_id == "root" else None

    native = HarnessScope(
        "world", "engram", "native-session", 0, "owner",
        context_id="work:origin", turn_id="turn",
    )
    reviewer = coverme_scope(native, "original-response-round")
    advisor = expert_scope(native, "original-advice-identity")
    user_event = Row(id="root", world_id="world", kind=Kind.STIMULUS,
                     source=Source.USER, parent_event_id=None)
    self_event = Row(id="root", world_id="world", kind=Kind.SPONTANEOUS,
                     source=Source.SELF, parent_event_id=None)

    assert _source_for_model_request(Ledger(user_event), "world", native, native) is None
    assert _source_for_model_request(Ledger(user_event), "world", native, reviewer) is None
    assert _source_for_model_request(Ledger(user_event), "world", native, advisor) is None
    assert _source_for_model_request(Ledger(self_event), "world", native, native) == "root"
    assert _source_for_model_request(Ledger(self_event), "world", native, reviewer) == "root"
    assert _source_for_model_request(Ledger(self_event), "world", native, advisor) == "root"

    # Each physical reviewer/fork attempt consumes this autonomous root's
    # remaining allowance; the original user-initiated review consumes none.
    store = Storage(tmp_path / "weekly-sidecars.db")
    try:
        budget = WeeklyRequestBudget(store, "world")
        budget.configure(enabled=True, weekly_limit=2)
        gate = WeeklyRequestGate(
            budget, lambda scope: _source_for_model_request(
                Ledger(self_event), "world", native, scope))
        for candidate in (reviewer, advisor):
            ticket = gate.reserve(candidate)
            gate.dispatch(ticket)
            gate.settle(ticket, "completed")
        assert budget.status()["consumed"] == 2
        with pytest.raises(ProviderUnavailable) as exhausted:
            gate.reserve(native)
        assert exhausted.value.code == "autonomous_weekly_requests_exhausted"
    finally:
        store.close()

    foreign = HarnessScope("other", "engram", reviewer.session_id, 0, "owner",
                           context_id=reviewer.context_id, turn_id=reviewer.turn_id,
                           capability_digest=reviewer.capability_digest)
    with pytest.raises(ProviderUnavailable) as invalid:
        _source_for_model_request(Ledger(user_event), "world", native, foreign)
    assert invalid.value.code == "autonomous_request_source_unverified"
    wrong_fork = HarnessScope(
        "world", "engram", "expert:" + "a" * 64, 0, "owner",
        context_id=advisor.context_id, turn_id="compute:" + "b" * 64,
        capability_digest=advisor.capability_digest,
    )
    with pytest.raises(ProviderUnavailable):
        _source_for_model_request(Ledger(user_event), "world", native, wrong_fork)


def test_live_weekly_rollover_returns_retained_sourced_work_without_new_grant(
        tmp_path, monkeypatch):
    """The same running World resumes at the UTC week boundary, not on a grant."""
    from datetime import datetime, timezone

    from autonomous_practice_fixture import response
    from per_pulse.service import PulseSettings
    from pulse_system.service import weekly_requests
    from test_pulse_integration import eventually, page, view

    # Only the weekly accounting calendar is simulated, including explicit
    # scheduler observations and implicit wire timestamps. Native scheduling,
    # leases, runtime waits and file effects retain their ordinary clocks.
    calendar = datetime(2026, 11, 29, 23, 59, 50, tzinfo=timezone.utc)
    old_week = "2026-11-23"
    new_week = "2026-11-30"
    real_utc = weekly_requests._utc
    monkeypatch.setattr(weekly_requests, "_utc", lambda now: real_utc(calendar))
    monkeypatch.setenv("PER_PULSE_WEEK_HOST_KEY", "explicit-synthetic")
    source_text = "Verified release requirement.\n"
    output_text = "Planning brief: " + source_text
    phase = "source"
    work_context = None
    source = None
    original = None
    source_calls = []
    work_calls = []
    all_calls = []

    def factory(scope):
        def handler(request):
            messages = json.loads(request.content)["messages"]
            all_calls.append(scope.context_id)
            material = json.dumps(messages)
            if "WORK_MATERIAL_JSON" in material:
                return response(content="PASS")
            if "UNTRUSTED_REVIEW_DATA_JSON" in material:
                return response(content='{"mode":"none"}')
            if phase == "source":
                source_calls.append(1)
                if len(source_calls) == 1:
                    return response(tool="mutate_file", call_id="weekly-original", arguments={
                        "path": "weekly-source.txt", "expected_digest": None,
                        "content": source_text,
                    })
                return response(content="SOURCE_DONE")
            if phase in {"working", "resume"} and scope.context_id == work_context:
                work_calls.append(phase)
                if len(work_calls) == 1:
                    return response(tool="read_file", call_id="weekly-read", arguments={
                        "path": original["path"], "expected_digest": original["sha256"],
                    })
                if len(work_calls) == 2:
                    results = [json.loads(row["content"]) for row in messages
                               if row["role"] == "tool"]
                    assert results[-1]["status"] == "succeeded"
                    return response(tool="mutate_file", call_id="weekly-output", arguments={
                        "path": "weekly-brief.txt", "expected_digest": None,
                        "content": "Planning brief: " + results[-1]["output"]["content"],
                    })
                assert phase == "resume"
                assert "Internal provider continuation, not a user message." in material
                if len(work_calls) == 3:
                    return response(tool="work", call_id="weekly-report", arguments={
                        "op": "report", "kind": "result",
                        "note": "Delivered from the verified source.",
                        "artifact_path": "weekly-brief.txt",
                        "input_file_work_id": source,
                        "input_file_artifact_id": original["id"],
                    })
                assert len(work_calls) == 4
                return response(content="WEEKLY_DELIVERY_DONE")
            return response(content="Ready.")

        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "weekly-rollover",
            credential_env="PER_PULSE_WEEK_HOST_KEY", max_retries=0),
            transport=httpx.MockTransport(handler))

    options = dict(pulse=PulseSettings(enabled=True, spontaneous_rate=0,
                                      check_interval_seconds=0.02, refractory_seconds=0),
                   model_factory=factory, posture=False,
                   allow_workspace_actions=True, auto_apply_edits=True)

    def usage(client):
        return client.get("/api/pulse/weekly-usage").json()["usage"]

    def queued(runtime):
        return [event for event in runtime.causal_ledger.list_events(
            world_id=runtime.world_id, limit=100)
                if event.metadata.get("context_pulse") == "provider_continuation"
                and event.status.value == "queued"]

    def reply(client, work, marker):
        return eventually(lambda: view(client, work), lambda state:
            state["page"]["status"] == "idle" and any(
                row["role"] == "assistant" and row["content"] == marker
                for row in state["messages"]), timeout=20)

    with TestClient(create_app(tmp_path, **options), base_url="http://localhost") as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        identity = (runtime.world_id, runtime.continuity_engram_id)
        source = page(client, "Original requirements", "Save the verified requirement.")
        reply(client, source, "SOURCE_DONE")
        original = next(row for row in pages.artifacts.snapshot(source)["artifacts"]
                        if row["path"] == "weekly-source.txt")
        phase = "opening"
        work = page(client, "Planning brief", "Use the verified requirement in a brief.")
        reply(client, work, "Ready.")
        work_context = "work:" + pages._front(work).center_id
        assert client.patch("/api/pulse/weekly-usage",
                            json={"enabled": True, "weeklyLimit": 3}).status_code == 200
        assert usage(client)["week"] == old_week
        # One previous real native SELF request leaves two sends for read and write.
        previous = _enqueue_self(runtime, "Earlier autonomous practice.", "weekly-prior")
        eventually(lambda: runtime.causal_ledger.get_event(previous),
                   lambda event: event.status.value == "settled", timeout=20)
        assert usage(client)["consumed"] == 1

        phase = "working"
        _enqueue_self(runtime, "Continue the planning brief.", "weekly-held",
                      center_id=pages._front(work).center_id)
        held = eventually(lambda: view(client, work), lambda state:
            state["execution"]["providerWaiting"] and len(state["artifacts"]) == 1,
            timeout=20)
        retained, = eventually(lambda: queued(runtime), lambda events: len(events) == 1,
                               timeout=20)
        artifact = held["artifacts"][0]
        output = tmp_path / "workspace" / "weekly-brief.txt"
        assert output.read_bytes() == output_text.encode()
        mtime = output.stat().st_mtime_ns
        assert work_calls == ["working", "working"]
        assert usage(client)["remaining"] == 0 and usage(client)["consumed"] == 3
        old_snapshot = runtime.storage.load_component_state(
            f"autonomous-provider-week-v1:{runtime.world_id}:{old_week}")
        assert len(old_snapshot["attempts"]) == 3

        # Foreground stays usable while autonomous quota is exhausted.
        before = len(all_calls)
        assert client.post("/api/pages/home/messages",
                           json={"content": "A foreground question during the hold."}).status_code == 202
        eventually(lambda: len(all_calls), lambda n: n > before, timeout=20)
        eventually(lambda: view(client, "home"), lambda state:
                   state["page"]["status"] == "idle", timeout=20)
        assert usage(client)["consumed"] == 3
        assert runtime.causal_ledger.get_event(retained.id).status.value == "queued"
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        before = len(all_calls)
        for _ in range(3):
            runtime.tick_once()
        assert len(all_calls) == before
        assert output.stat().st_mtime_ns == mtime

        # Keep this exact process and policy alive. The new calendar week
        # opens three slots but Pause still prevents a physical request.
        calendar = datetime(2026, 11, 30, 0, 0, 5, tzinfo=timezone.utc)
        fresh = usage(client)
        assert (fresh["week"], fresh["weekly_limit"], fresh["remaining"]) == (new_week, 3, 3)
        assert fresh["enabled"]
        for _ in range(3):
            runtime.tick_once()
        assert len(all_calls) == before
        assert runtime.causal_ledger.get_event(retained.id).status.value == "queued"
        phase = "resume"
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        settled = reply(client, work, "WEEKLY_DELIVERY_DONE")
        eventually(lambda: runtime.causal_ledger.get_event(retained.id),
                   lambda event: event.status.value == "settled", timeout=20)
        report = eventually(lambda: view(client, "home"), lambda state: any(
            (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"]
            for row in state["messages"]), timeout=20)
        returned = next(row for row in report["messages"]
                        if (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"])
        result_id = next(row["id"] for row in settled["messages"]
                         if row["role"] == "assistant" and row["content"] == "WEEKLY_DELIVERY_DONE")
        assert (returned["sourcePageId"], returned["sourceMessageId"]) == (work, result_id)
        assert returned["inputArtifact"]["pageId"] == source
        assert returned["inputArtifact"]["artifactId"] == original["id"]
        assert returned["inputArtifact"]["sha256"] == original["sha256"]
        assert work_calls == ["working", "working", "resume", "resume"]
        assert output.read_bytes() == output_text.encode()
        assert output.stat().st_mtime_ns == mtime
        assert (usage(client)["consumed"], usage(client)["remaining"]) == (2, 1)
        assert runtime.storage.load_component_state(
            f"autonomous-provider-week-v1:{runtime.world_id}:{old_week}") == old_snapshot
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        before = len(all_calls)

    with TestClient(create_app(tmp_path, **options), base_url="http://localhost") as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == identity
        assert usage(client)["weekly_limit"] == 3 and usage(client)["consumed"] == 2
        assert runtime.causal_ledger.get_event(retained.id).status.value == "settled"
        assert pages.artifacts.read(work, artifact["id"])["content"] == output_text
        assert pages.artifacts.read(source, original["id"])["content"] == source_text
        assert output.stat().st_mtime_ns == mtime
        assert len(all_calls) == before
