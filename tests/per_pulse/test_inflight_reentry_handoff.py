"""A person returns during a native quiet Pulse, not just while it is queued.

Explicit synthetic HTTP decisions; real Send, World, Kernel, SQLite and files.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import threading
import time

import httpx
import pytest

from material_fixture import MaterialFixture
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from test_pulse_integration import assistant_count, client_for, eventually, page, view


REVISION = "REVISE_DURING_QUIET_PULSE: prepare a planning brief, not the old draft."
NOTICE = "Internal provider continuation, not a user message."


@pytest.mark.parametrize("hourly_limit", [2, 1], ids=["available", "held_until_restart"])
def test_return_during_running_reentry_preserves_effect_and_revises_before_next_round(
    tmp_path, monkeypatch, hourly_limit,
):
    """A settled effect stays put; the next model round honors the new purpose."""
    monkeypatch.setenv("PER_PULSE_REENTRY_HANDOFF_KEY", "explicit-synthetic")
    entered, release = threading.Event(), threading.Event()
    decisions = []
    workspace = tmp_path / "workspace"
    retained = workspace / "retained-source.txt"
    revision = workspace / "revision.txt"
    brief = workspace / "planning-brief.md"

    def write(path, content, sequence):
        return MaterialFixture.response(tool="mutate_file", sequence=sequence, arguments={
            "path": path, "expected_digest": None, "content": content,
        })

    def factory(scope):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            text = json.dumps(messages)
            if "WORK_MATERIAL_JSON" in text:
                return MaterialFixture.response("PASS")
            if not scope.context_id.startswith("work:"):
                return MaterialFixture.response("Ready.")
            # Quiet activity may leave an empty input in legacy histories.
            # Only a genuine, nonempty user message can change the purpose.
            actual_user = max(
                i for i, row in enumerate(messages)
                if row["role"] == "user" and str(row["content"]).strip()
            )
            current = messages[actual_user:]
            notices = [
                i for i, row in enumerate(messages)
                if row["role"] == "system" and NOTICE in str(row["content"])
            ]
            if notices and notices[-1] > actual_user:
                assert messages[actual_user]["content"] == REVISION
                assert "retained-source.txt" in text
                assert revision.read_text() == "Prepare a planning brief.\n"
                if not any(row["role"] == "tool" for row in messages[notices[-1]:]):
                    decisions.append("continuation")
                    return write("planning-brief.md",
                                 "# Planning brief\nUse the retained source; verify assumptions.\n", 3)
                return MaterialFixture.response("Planning brief completed.")
            if current[0]["content"] == REVISION:
                if not any(row["role"] == "tool" for row in current):
                    decisions.append("revision")
                    assert retained.read_text() == "Original source receipt.\n"
                    return write("revision.txt", "Prepare a planning brief.\n", 2)
                return MaterialFixture.response("Revision recorded.")
            if not decisions and "Ready for quiet work." not in text:
                return MaterialFixture.response("Ready for quiet work.")
            if not entered.is_set():
                decisions.append("background-first")
                entered.set()
                if not release.wait(20):
                    return httpx.Response(504, text="Synthetic held request timed out.")
                return write("retained-source.txt", "Original source receipt.\n", 1)
            # The old scheduler takes this branch before the person's revision.
            # Finish rather than hang so the regression reports actual ordering.
            decisions.append("old-background-next-round")
            return MaterialFixture.response("Old background purpose completed.")

        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "inflight-reentry-handoff-fixture",
            credential_env="PER_PULSE_REENTRY_HANDOFF_KEY", max_retries=0,
        ), transport=httpx.MockTransport(respond))

    def settings(limit, *, spontaneous):
        return PulseSettings(
            enabled=True, spontaneous_rate=spontaneous, check_interval_seconds=0.02,
            refractory_seconds=0.05, max_propagation_depth=0,
            max_background_pulses_per_hour=limit,
            max_background_main_model_rounds_per_turn=4,
            adaptive_connections=False, spectrum_enabled=False,
        )

    options = dict(model_factory=factory, posture=False,
                   allow_workspace_actions=True, auto_apply_edits=True)

    def retained_events(runtime, center):
        return [
            event for event in runtime.causal_ledger.list_events(
                world_id=runtime.world_id, center_id=center, kind="spontaneous", limit=20)
            if event.metadata.get("context_pulse") == "provider_continuation"
        ]

    with client_for(tmp_path, pulse=settings(hourly_limit, spontaneous=1), **options) as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        controller = runtime.context_pulse
        world, subject = runtime.world_id, runtime.continuity_engram_id
        controller.set_paused(True)
        work = page(client, "Continuing draft", "Prepare a draft from the source.")
        eventually(lambda: view(client, work), lambda state: assistant_count(state) == 1)
        center = runtime.world.get_task_front(work).center_id
        controller.set_paused(False)
        try:
            assert entered.wait(10), "The actual native quiet Pulse did not enter the held provider."
            root, = eventually(
                lambda: runtime.causal_ledger.list_events(
                    world_id=world, center_id=center, kind="spontaneous", limit=20),
                lambda rows: len(rows) == 1 and rows[0].status.value == "running",
            )
            assert root.metadata["context_pulse"] == "reentry"
            assert root.content is None
            # Keep the next background activation parked while the user works.
            # Pausing a context does not cancel its already-running provider.
            controller.set_context_paused(center, True)
            response = client.post(f"/api/pages/{work}/messages", json={"content": REVISION})
            assert response.status_code == 202, response.text
            user_event = response.json()["messageId"]
            assert runtime.causal_ledger.get_event(user_event).status.value == "queued"
            assert runtime.causal_ledger.get_event(root.id).status.value == "running"
        finally:
            release.set()

        eventually(lambda: runtime.causal_ledger.get_event(user_event),
                   lambda event: event.status.value == "settled", timeout=20)
        assert retained.read_text() == "Original source receipt.\n"
        assert revision.read_text() == "Prepare a planning brief.\n"
        assert decisions == ["background-first", "revision"], (
            "A queued genuine revision must get the next settled round boundary, "
            f"not finish behind the obsolete background purpose: {decisions}"
        )
        assert runtime.causal_ledger.get_event(root.id).metadata["round_slice_superseded_by"] == user_event
        original_mtime = retained.stat().st_mtime_ns
        assert not brief.exists()
        used = controller.snapshot()["budget"]["used"]
        assert used == 1 if hourly_limit == 1 else used in {1, 2}
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 1
        def pending():
            return pages.pulse_status()["pendingContinuationsByPage"]

        if hourly_limit == 2:
            continuation, = eventually(lambda: retained_events(runtime, center),
                                        lambda rows: len(rows) == 1)
            assert continuation.parent_event_id == root.id
            assert continuation.status.value == "queued"
            continuation_id = continuation.id
            assert pending() == []
        else:
            assert retained_events(runtime, center) == []
            eventually(pending, lambda rows: rows == [{"pageId": work, "count": 1}])
            assert pending() == [{"pageId": work, "count": 1}]
            assert retained_events(runtime, center) == []
            assert decisions == ["background-first", "revision"]
            budget = pages.pulse_status()["budget"]
            opens = datetime.fromisoformat(budget["nextAdmissionAfter"])
            assert timedelta(minutes=58) < opens - datetime.now(timezone.utc) <= timedelta(hours=1)
            assert controller.snapshot(now=opens - timedelta(seconds=1))["budget"]["remaining"] == 0
            assert controller.snapshot(now=opens + timedelta(seconds=1))["budget"]["remaining"] == 1
            continuation_id = None
        assert retained.stat().st_mtime_ns == original_mtime

    # Reopen the original World with room for the one retained activation.
    # A fresh spontaneous reentry cannot mask a lost continuation.
    with client_for(tmp_path, pulse=settings(2, spontaneous=0), **options) as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert runtime.causal_ledger.get_event(user_event).status.value == "settled"
        assert runtime.causal_ledger.get_event(root.id).metadata["round_slice_superseded_by"] == user_event
        assert retained.stat().st_mtime_ns == original_mtime
        continuation, = eventually(lambda: retained_events(runtime, center),
                                    lambda rows: len(rows) == 1)
        if continuation_id is not None:
            assert continuation.id == continuation_id
        assert continuation.parent_event_id == root.id
        assert continuation.status.value == "queued"
        assert pages.pulse_status()["pendingContinuationsByPage"] == []
        runtime.context_pulse.set_context_paused(center, False)
        eventually(lambda: runtime.causal_ledger.get_event(continuation.id),
                   lambda event: event.status.value == "settled", timeout=20)
        assert brief.read_text() == "# Planning brief\nUse the retained source; verify assumptions.\n"
        assert retained.stat().st_mtime_ns == original_mtime
        artifacts = {row["path"]: row["id"] for row in pages.artifacts.snapshot(work)["artifacts"]}
        assert pages.artifacts.read(work, artifacts["planning-brief.md"])["content"] == brief.read_text()
        assert runtime.context_pulse.snapshot()["budget"]["used"] == 2
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 3
        time.sleep(0.2)
        assert decisions == ["background-first", "revision", "continuation"]
