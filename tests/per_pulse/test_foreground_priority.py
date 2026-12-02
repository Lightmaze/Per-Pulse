"""Foreground response while another Work's native background pulse is blocked.

This runs the real World/Kernel/SQLite product and a controlled synthetic HTTP
model transport. It proves admission/liveness, not model quality or live cost.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

import httpx

from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from test_pulse_integration import assistant_count, client_for, eventually, page, view


def test_foreground_work_continues_while_other_local_background_model_is_blocked(
    tmp_path, monkeypatch,
):
    """The user's separate Work must not wait for a hung background HTTP turn."""
    monkeypatch.setenv("PER_PULSE_PRIORITY_FIXTURE_KEY", "synthetic-fixture-credential")
    lock = threading.Lock()
    blocked_background = threading.Event()
    release_background = threading.Event()
    calls: list[tuple[int, str]] = []

    def model_factory(scope):
        def respond(request):
            body = json.loads(request.content)
            with lock:
                ordinal = len(calls) + 1
                calls.append((ordinal, scope.context_id))
            if ordinal == 3:
                # Initial Work A/B replies have settled. This is a real
                # autonomous request in A, held at the model transport.
                blocked_background.set()
                if not release_background.wait(timeout=12):
                    return httpx.Response(504, text="Synthetic background timeout")
            chunks = [
                {"choices": [{"index": 0, "delta": {"content": f"FIXTURE_{ordinal}"},
                              "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                {"choices": [], "usage": {"prompt_tokens": 32, "completion_tokens": 8,
                                         "total_tokens": 40}},
            ]
            body = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks)
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"},
                content=body + "data: [DONE]\n\n",
            )

        return ChatHTTPModelAdapter(
            ChatHTTPConfig("https://fixture.invalid/chat/completions",
                           "foreground-priority-fixture",
                           credential_env="PER_PULSE_PRIORITY_FIXTURE_KEY"),
            transport=httpx.MockTransport(respond),
        )

    pulse = PulseSettings(
        enabled=True, spontaneous_rate=1.0,
        check_interval_seconds=0.02, refractory_seconds=0.05,
        max_background_pulses_per_hour=1, max_propagation_depth=0,
    )
    with client_for(tmp_path, pulse=pulse, model_factory=model_factory) as client:
        runtime = client.app.state.pages.runtime
        controller = runtime.context_pulse
        controller.set_paused(True)
        reading = page(client, "Background reading", "READING_LOCAL_HISTORY")
        writing = page(client, "Foreground writing", "WRITING_LOCAL_HISTORY")
        for work in (reading, writing):
            eventually(lambda work=work: view(client, work),
                       lambda state: assistant_count(state) == 1)
        assert len(calls) == 2

        # Only Reading can acquire autonomous admission. A hold must not
        # prevent a human from talking to Writing in its original history.
        writing_center = runtime.world.get_task_front(writing).center_id
        controller.set_context_paused(writing_center, True)
        time.sleep(0.10)
        controller.set_paused(False)
        try:
            assert blocked_background.wait(timeout=10), (
                "Reading did not enter its actual background model turn"
            )
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(
                    client.post, f"/api/pages/{writing}/messages",
                    json={"content": "Please revise the current draft now."},
                )
                # This must complete before the background transport is
                # released. Otherwise foreground is serialized behind it.
                response = pending.result(timeout=4)
                assert response.status_code == 202, response.text
                eventually(lambda: view(client, writing),
                           lambda state: assistant_count(state) == 2, timeout=4)
                assert not release_background.is_set()
                assert len(calls) == 4
        finally:
            # Always release the synthetic provider, including on assertion
            # failure, so the actual runtime can shut down cleanly.
            release_background.set()

        eventually(lambda: view(client, reading),
                   lambda state: assistant_count(state) == 2)
        assert controller.snapshot()["budget"]["used"] == 1
        events = runtime.causal_ledger.list_events(kind="spontaneous", limit=20)
        assert len(events) == 1
        assert events[0].status.value == "settled"
        assert events[0].center_id == runtime.world.get_task_front(reading).center_id



def test_return_to_same_work_revises_before_queued_source_activity(tmp_path, monkeypatch):
    """A new revision wins the next idle local slot; the original source continues."""
    import per_pulse.service as service_module
    from material_fixture import MaterialFixture
    from pulse_system.core.runtime.scheduling import DurableCenterScheduler
    from test_pulse_integration import connect

    base_config = service_module.RuntimeServiceConfig
    monkeypatch.setattr(service_module, "RuntimeServiceConfig",
                        lambda **kwargs: base_config(**kwargs, pulse_worker_capacity=1))
    monkeypatch.setenv("PER_PULSE_LOCAL_PRIORITY_KEY", "explicit-synthetic")
    blocker_entered, release_blocker, both_ready = (
        threading.Event(), threading.Event(), threading.Event())
    target_center = None
    target_context = None
    active = False
    decisions = []
    target_rounds = {}
    original_plan = DurableCenterScheduler.plan

    def observe_plan(self, candidates, **kwargs):
        rows = tuple(candidates)
        plan = original_plan(self, rows, **kwargs)
        local = [row for row in rows if row.center_id == target_center]
        if (kwargs["budget"] == 0 and any(row.foreground for row in local)
                and any(not row.foreground for row in local)):
            both_ready.set()
        return plan

    monkeypatch.setattr(DurableCenterScheduler, "plan", observe_plan)

    def factory(scope):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            text = json.dumps(messages)
            if "WORK_MATERIAL_JSON" in text:
                return MaterialFixture.response("PASS")
            if "BLOCK_THIS_CARRIER" in text:
                blocker_entered.set()
                if not release_blocker.wait(20):
                    return httpx.Response(504, text="Synthetic carrier timeout")
                return MaterialFixture.response("Carrier released.")
            if "SEND_RESEARCH_NOTE" in text:
                return MaterialFixture.response("SOURCE_NOTE_FOR_DRAFT")
            if not active or scope.context_id != target_context:
                return MaterialFixture.response("Ready.")
            source_seen = "SOURCE_NOTE_FOR_DRAFT" in text
            revision_seen = "REVISE_CURRENT_DRAFT" in text
            kind = "background" if source_seen else "revision"
            if kind not in target_rounds:
                target_rounds[kind] = 1
                decisions.append(kind)
                return MaterialFixture.response(tool="mutate_file", arguments={
                    "path": kind + ".txt", "expected_digest": None,
                    "content": ("Revised draft.\n" if kind == "revision" else
                                "Source considered after revision.\n" if revision_seen else
                                "Source considered before revision.\n"),
                })
            target_rounds[kind] += 1
            return MaterialFixture.response("DELIVERED_" + kind)

        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "same-work-priority-fixture",
            credential_env="PER_PULSE_LOCAL_PRIORITY_KEY", max_retries=0,
        ), transport=httpx.MockTransport(respond))

    settings = PulseSettings(enabled=True, spontaneous_rate=0, check_interval_seconds=0.02,
                             refractory_seconds=0, max_propagation_depth=1,
                             max_background_pulses_per_hour=1,
                             adaptive_connections=False, spectrum_enabled=False)
    options = dict(pulse=settings, model_factory=factory, posture=False,
                   allow_workspace_actions=True, auto_apply_edits=True)

    with client_for(tmp_path, **options) as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        world, subject = runtime.world_id, runtime.continuity_engram_id
        source = page(client, "Research", "Prepare a note.")
        target = page(client, "Draft", "Prepare a draft.")
        blocker = page(client, "Other work", "Start.")
        for work in (source, target, blocker):
            eventually(lambda work=work: view(client, work),
                       lambda state: assistant_count(state) == 1)
        target_center = runtime.world.get_task_front(target).center_id
        target_context = "work:" + target_center
        controller = runtime.context_pulse
        controller.set_context_paused(target_center, True)
        connect(client, source, target, weight=1.0)
        response = client.post(f"/api/pages/{source}/messages",
                               json={"content": "SEND_RESEARCH_NOTE"})
        assert response.status_code == 202, response.text
        impulse, = eventually(
            lambda: runtime.causal_ledger.list_events(kind="propagation", center_id=target_center, limit=10),
            lambda rows: len(rows) == 1 and rows[0].status.value == "queued")
        assert impulse.content == "SOURCE_NOTE_FOR_DRAFT"
        assert impulse.metadata["priority"] == 1.0
        try:
            response = client.post(f"/api/pages/{blocker}/messages",
                                   json={"content": "BLOCK_THIS_CARRIER"})
            assert response.status_code == 202, response.text
            assert blocker_entered.wait(8)
            active = True
            response = client.post(f"/api/pages/{target}/messages",
                                   json={"content": "REVISE_CURRENT_DRAFT"})
            assert response.status_code == 202, response.text
            controller.set_context_paused(target_center, False)
            assert both_ready.wait(8), "Both local candidates must be ready before releasing capacity"
            assert runtime.causal_ledger.get_event(impulse.id).status.value == "queued"
        finally:
            release_blocker.set()
        eventually(lambda: view(client, target), lambda state: assistant_count(state) == 3,
                   timeout=20)
        eventually(lambda: runtime.causal_ledger.get_event(impulse.id),
                   lambda row: row.status.value == "settled", timeout=20)
        assert decisions == ["revision", "background"]
        artifacts = {row["path"]: row["id"] for row in pages.artifacts.snapshot(target)["artifacts"]}
        assert pages.artifacts.read(target, artifacts["revision.txt"])["content"] == "Revised draft.\n"
        assert pages.artifacts.read(target, artifacts["background.txt"])["content"] == "Source considered after revision.\n"
        assert controller.snapshot()["budget"]["used"] == 1

    with client_for(tmp_path, **options) as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert runtime.causal_ledger.get_event(impulse.id).status.value == "settled"
        assert pages.artifacts.read(target, artifacts["revision.txt"])["content"] == "Revised draft.\n"
        assert pages.artifacts.read(target, artifacts["background.txt"])["content"] == "Source considered after revision.\n"
        assert runtime.context_pulse.snapshot()["budget"]["used"] == 1
        time.sleep(0.2)
        assert decisions == ["revision", "background"]
