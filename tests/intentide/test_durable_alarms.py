"""Internal deadlines survive real SQLite reopen and ordinary host shutdown."""
from __future__ import annotations

import asyncio
import time

import pytest

from intentide.actions import ActionExecutor
from intentide.provider import Reply, ToolCall
from intentide.runtime import Runtime
from intentide.store import Store


class SuppliedProvider:
    """Explicit test replies; never contacts a model service."""

    def __init__(self, *replies):
        self.replies = asyncio.Queue()
        self.contexts = []
        for reply in replies:
            self.replies.put_nowait(reply)

    async def respond(self, context, tools):
        self.contexts.append(context)
        return await self.replies.get()


async def eventually(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.001)


def alarm(identity="reminder", seconds=1.0):
    return {"id": identity, "name": "alarm", "arguments": {
        "seconds": seconds, "label": "Return to the chapter's unanswered question",
    }}


def successes(store, identity):
    return [event for event in store.events(limit=10_000)
            if event["kind"] == "action.updated" and event["data"]["id"] == identity
            and event["data"]["status"] == "succeeded"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reopen_after_due", [False, True])
async def test_alarm_reading_sleep_and_restarts_deliver_original_observation_once(tmp_path, reopen_after_due):
    path, materials = tmp_path / "world.db", tmp_path / "materials"
    executor = ActionExecutor(materials)
    (materials / "chapter.txt").write_text("A question remains after the chapter.")
    provider = SuppliedProvider(
        Reply(calls=[ToolCall("timer", "alarm", alarm()["arguments"]),
                     ToolCall("read", "read_file", {"path": "chapter.txt"})]),
        Reply(text="Continue reading while the reminder waits."),
        Reply(calls=[ToolCall("rest", "sleep", {
            "min_seconds": 60, "max_seconds": 60, "reason": "Rest with the reminder pending.",
        })]),
    )
    store = Store(path)
    runtime = Runtime(store, provider, executor)
    await runtime.start()
    await runtime.control("resume")
    try:
        await eventually(lambda: store.load()["mode"] == "sleeping" and
                         any(a["name"] == "read_file" and a["status"] == "succeeded" for a in store.actions()))
        timer = next(a for a in store.actions() if a["name"] == "alarm")
        identity, due_at = timer["id"], timer["due_at"]
        assert timer["status"] == "running"
        assert store.load()["cycles"] == 3
        wake_at = store.load()["wake_at"]
        assert next(a for a in store.action_views() if a["id"] == identity)["due_at"] == due_at
        assert next(e["data"] for e in store.recent_event_views()
                    if e["kind"] == "action.updated" and e["data"]["id"] == identity)["due_at"] == due_at
    finally:
        await runtime.shutdown()
        store.close()

    if reopen_after_due:
        await asyncio.sleep(max(0, due_at - time.time()) + 0.02)
    resumed = Store(path)
    quiet_provider = SuppliedProvider()
    host = Runtime(resumed, quiet_provider, executor)
    await host.start()
    try:
        assert resumed.action(identity)["due_at"] == due_at
        assert resumed.load()["wake_at"] == wake_at
        await eventually(lambda: resumed.action(identity)["status"] == "succeeded")
        result = resumed.action(identity)["result"]
        assert result["due_at"] == due_at
        assert result["label"] == alarm()["arguments"]["label"]
        assert result["fired_at"] >= due_at
        assert result["elapsed_seconds"] >= 1
        assert resumed.load()["mode"] == "sleeping"
        assert resumed.load()["wake_at"] == wake_at
        assert quiet_provider.contexts == []
        assert len(successes(resumed, identity)) == 1
    finally:
        await host.shutdown()
        resumed.close()

    again = Store(path)
    next_provider = SuppliedProvider()
    next_host = Runtime(again, next_provider, executor)
    await next_host.start()
    try:
        # A second reopen retains the one observation, then the normal saved
        # wake plan makes it available to the next model step without replay.
        assert len(successes(again, identity)) == 1
        assert again.load()["wake_at"] == wake_at
        next_host.clock = lambda: wake_at + 1
        next_host._signal.set()
        await eventually(lambda: len(next_provider.contexts) == 1)
        assert again.load()["mode"] == "awake"
        assert any(event["kind"] == "action.updated" and event["data"]["id"] == identity
                   and event["data"]["status"] == "succeeded"
                   for event in next_provider.contexts[0]["observations"])
        assert len(successes(again, identity)) == 1
    finally:
        await next_host.shutdown()
        again.close()


@pytest.mark.asyncio
async def test_pause_restart_retains_started_timer_but_does_not_start_prepared_timer(tmp_path):
    path = tmp_path / "world.db"
    store = Store(path)
    store.commit(store.load(), actions=[alarm("started", 0.08), alarm("not-started", 0.08)])
    started = store.transition_action("started", "running")
    state = store.load()
    state["mode"] = "paused"
    store.commit(state)
    store.close()
    await asyncio.sleep(0.1)

    reopened = Store(path)
    provider = SuppliedProvider()
    runtime = Runtime(reopened, provider, ActionExecutor(tmp_path / "materials"))
    await runtime.start()
    try:
        await eventually(lambda: reopened.action("started")["status"] == "succeeded")
        assert reopened.action("started")["due_at"] == started["due_at"]
        assert reopened.action("not-started")["status"] == "prepared"
        assert reopened.action("not-started")["due_at"] is None
        assert provider.contexts == []
        assert reopened.load()["mode"] == "paused"
        await runtime.control("resume")
        await eventually(lambda: reopened.action("not-started")["status"] == "running")
        newly_started = reopened.action("not-started")
        assert newly_started["due_at"] > time.time()
        await eventually(lambda: reopened.action("not-started")["status"] == "succeeded")
        assert len(successes(reopened, "not-started")) == 1
    finally:
        await runtime.shutdown()
        reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_finished", [False, True])
async def test_stop_cancels_recovered_or_uncollected_alarm_in_same_state_commit(tmp_path, wait_finished):
    path = tmp_path / "world.db"
    store = Store(path)
    store.commit(store.load(), actions=[alarm("started", 0 if wait_finished else 60), alarm("queued")])
    store.transition_action("started", "running")
    store.close()
    reopened = Store(path)
    executor = ActionExecutor(tmp_path / "materials")
    runtime = Runtime(reopened, SuppliedProvider(), executor)
    if wait_finished:
        # The wait has completed, but its observation has not been committed.
        worker = asyncio.create_task(runtime._execute_action(reopened.action("started")))
        await worker
        runtime._workers["started"] = worker
        runtime._timer_workers.add("started")
    try:
        await runtime.control("stop")
        # Check the durable commit before collection, shutdown, or recovery.
        assert reopened.load()["mode"] == "stopped"
        assert {a["id"]: a["status"] for a in reopened.actions()} == {
            "started": "cancelled", "queued": "cancelled",
        }
        await runtime._collect()
        assert successes(reopened, "started") == []
    finally:
        reopened.close()
    recovered = Store(path)
    host = Runtime(recovered, SuppliedProvider(), executor)
    await host.start()
    try:
        await host.control("resume")
        await asyncio.sleep(0.01)
        assert all(a["status"] == "cancelled" for a in recovered.actions())
        assert successes(recovered, "started") == []
    finally:
        await host.shutdown()
        recovered.close()


def test_legacy_running_deadline_uses_dispatch_time_and_unknown_external_effects_stay_unknown(tmp_path):
    path = tmp_path / "legacy.db"
    store = Store(path)
    state = store.load()
    state["mode"] = "paused"
    store.commit(state, actions=[alarm("legacy", 60), alarm("old-unknown"), {
        "id": "external", "name": "write_file", "arguments": {"path": "note.txt", "content": "Submitted"},
    }])
    for identity in ("legacy", "old-unknown", "external"):
        store.transition_action(identity, "running")
    dispatched_at = store.action("legacy")["updated_at"]
    store.transition_action("old-unknown", "outcome_unknown", {"reason": "An older host stopped"})
    # Reproduce the old schema's running record, which has no saved due_at.
    store._conn.execute("UPDATE actions SET due_at = NULL WHERE name = 'alarm'")
    store.close()
    reopened = Store(path)
    try:
        recovered = reopened.recover_actions()
        assert {a["id"]: a["status"] for a in recovered} == {
            "legacy": "running", "external": "outcome_unknown",
        }
        assert reopened.action("legacy")["due_at"] == dispatched_at + 60
        assert reopened.action("old-unknown")["status"] == "outcome_unknown"
        assert reopened.action("old-unknown")["due_at"] is None
        revision, events = reopened.load()["revision"], reopened.events()
        assert reopened.recover_actions() == []
        assert reopened.load()["revision"] == revision
        assert reopened.events() == events
        assert next(a for a in reopened.action_views() if a["id"] == "legacy")["due_at"] == dispatched_at + 60
    finally:
        reopened.close()


def test_older_stop_state_cancels_alarms_even_if_process_died_before_cancellation(tmp_path):
    path = tmp_path / "stopped.db"
    store = Store(path)
    store.commit(store.load(), actions=[alarm("running"), alarm("prepared")])
    store.transition_action("running", "running")
    state = store.load()
    state["mode"] = "stopped"
    # Old code committed Stop separately from action cancellation.
    store.commit(state, events=[("control.stop", {})])
    store.close()
    reopened = Store(path)
    try:
        reopened.recover_actions()
        assert all(a["status"] == "cancelled" for a in reopened.actions())
        assert all(successes(reopened, identity) == [] for identity in ("running", "prepared"))
        assert reopened.recover_actions() == []
    finally:
        reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [{"seconds": -1, "label": "bad"},
                                        {"seconds": 1, "label": 7}, {"label": "missing delay"}])
async def test_invalid_alarm_fails_as_action_without_stopping_the_subject(tmp_path, arguments):
    store = Store(tmp_path / "world.db")
    provider = SuppliedProvider(Reply(calls=[ToolCall("bad", "alarm", arguments)]),
                                Reply(text="Continue after the rejected alarm."))
    runtime = Runtime(store, provider, ActionExecutor(tmp_path / "materials"))
    await runtime.start()
    await runtime.control("resume")
    try:
        await eventually(lambda: store.load()["cycles"] == 2 and bool(store.actions(statuses=["failed"])))
        assert store.load()["mode"] == "awake"
        assert store.load()["last_error"] is None
        assert runtime.snapshot()["runtime_running"] is True
        assert not any(e["kind"] == "runtime.error" for e in store.events())
    finally:
        await runtime.shutdown()
        store.close()
