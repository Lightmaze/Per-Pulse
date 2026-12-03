"""Exercise the real scheduler and SQLite with explicitly synthetic model replies.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import random
import threading
import time

import pytest

from intentide.runtime import Runtime
from intentide.actions import ActionExecutor
from intentide.store import Store
from intentide.domain import ActionOutcomeUnknown


@dataclass
class Call:
    id: str
    name: str
    arguments: dict


@dataclass
class Reply:
    text: str = "Recorded an observation."
    calls: list[Call] = field(default_factory=list)
    usage: dict = field(default_factory=lambda: {"input_tokens": 20, "output_tokens": 5})


class QueueProvider:
    """Every response is supplied by the test; empty queues hold a model request."""

    def __init__(self, *replies):
        self.replies = asyncio.Queue()
        for reply in replies:
            self.replies.put_nowait(reply)
        self.contexts = []

    async def respond(self, context, tools):
        self.contexts.append(context)
        return await self.replies.get()


class DeferredExecutor:
    def __init__(self):
        self.gates = {}
        self.started = []
        self.cancelled = []

    @staticmethod
    def tool_definitions():
        return [{"type": "function", "function": {
            "name": "deferred", "description": "A test-controlled external action.",
            "parameters": {"type": "object", "properties": {"label": {"type": "string"}},
                           "required": ["label"]}}}]

    async def execute(self, name, arguments):
        label = arguments["label"]
        self.started.append(label)
        gate = self.gates.setdefault(label, asyncio.Event())
        try:
            await gate.wait()
        except asyncio.CancelledError:
            self.cancelled.append(label)
            raise
        return {"label": label, "value": "result for " + label}

    def release(self, label):
        self.gates.setdefault(label, asyncio.Event()).set()


async def eventually(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.001)


@asynccontextmanager
async def running(tmp_path, provider, *, executor=None, start_awake=True, **kwargs):
    store = Store(tmp_path / "subject.sqlite3")
    executor = executor or DeferredExecutor()
    runtime = Runtime(store, provider, executor, rng=random.Random(17), **kwargs)
    # A long activity makes any unintended switch on result arrival observable.
    state = store.load()
    state["policy"]["options"][0].update(min_steps=100, max_steps=100)
    store.commit(state)
    await runtime.start()
    if start_awake:
        await runtime.control("resume")
    try:
        yield runtime, store, executor
    finally:
        await runtime.shutdown()
        store.close()


@pytest.mark.asyncio
async def test_model_text_completion_continues_without_human_prompts(tmp_path):
    provider = QueueProvider(*(Reply(text=f"Observation {i}") for i in range(4)))
    async with running(tmp_path, provider) as (runtime, store, _):
        await eventually(lambda: len(provider.contexts) == 5)
        assert store.load()["cycles"] == 4
        assert store.load()["mode"] == "awake"
        assert runtime.snapshot()["model_running"]
        assert not any(event["kind"] == "human.message" for event in store.events())
        assert [event["data"]["text"] for event in store.events()
                if event["kind"] == "cycle.completed"] == [f"Observation {i}" for i in range(4)]


@pytest.mark.asyncio
async def test_pending_action_does_not_block_and_result_does_not_switch_activity(tmp_path):
    provider = QueueProvider(
        Reply(calls=[Call("call-download", "deferred", {"label": "download"})]),
        Reply(text="Continue reading while the download runs."),
    )
    async with running(tmp_path, provider) as (runtime, store, executor):
        await eventually(lambda: len(provider.contexts) == 3 and executor.started == ["download"])
        assert store.load()["cycles"] == 2
        assert store.actions()[0]["status"] == "running"
        before = store.load()["activity"]
        executor.release("download")
        await eventually(lambda: store.actions()[0]["status"] == "succeeded")
        assert store.load()["activity"] == before
        assert store.load()["mode"] == "awake"
        provider.replies.put_nowait(Reply(text="Finish this paragraph."))
        await eventually(lambda: len(provider.contexts) == 4)
        receipts = [event["data"] for event in provider.contexts[-1]["observations"]
                    if event["kind"] == "action.updated" and event["data"]["status"] == "succeeded"]
        assert receipts[0]["result"]["label"] == "download"


@pytest.mark.asyncio
async def test_pause_rejects_late_model_reply_even_when_adapter_ignores_cancellation(tmp_path):
    class LateProvider:
        def __init__(self):
            self.started = asyncio.Event()
            self.calls = 0

        async def respond(self, context, tools):
            self.calls += 1
            self.started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return Reply(calls=[Call("late", "set_intentions", {"intentions": ["Must not apply"]})])

    provider = LateProvider()
    async with running(tmp_path, provider) as (runtime, store, _):
        await asyncio.wait_for(provider.started.wait(), 2)
        await runtime.control("pause")
        await eventually(lambda: any(event["kind"] == "cycle.discarded" for event in store.events()))
        assert store.load()["mode"] == "paused"
        assert store.load()["intentions"] == []
        assert store.load()["cycles"] == 0
        for _ in range(10):
            await asyncio.sleep(0)
        assert provider.calls == 1


@pytest.mark.asyncio
async def test_sleep_plan_survives_host_restart_without_resampling(tmp_path):
    path = tmp_path / "sleep.sqlite3"
    now = 1_000.0
    provider = QueueProvider(Reply(calls=[Call("sleep", "sleep", {
        "min_seconds": 10, "max_seconds": 20, "reason": "Rest after reading."})]))
    store = Store(path)
    runtime = Runtime(store, provider, DeferredExecutor(), clock=lambda: now, rng=random.Random(4))
    await runtime.start()
    await runtime.control("resume")
    try:
        await eventually(lambda: store.load()["mode"] == "sleeping")
        wake_at = store.load()["wake_at"]
        assert 1_010 <= wake_at <= 1_020
    finally:
        await runtime.shutdown()
        store.close()

    class NoResampling(random.Random):
        def uniform(self, a, b):
            raise AssertionError("A persisted wake time must not be sampled again")

    reopened = Store(path)
    after_restart = QueueProvider()
    resumed_host = Runtime(reopened, after_restart, DeferredExecutor(), clock=lambda: now, rng=NoResampling())
    await resumed_host.start()
    try:
        assert reopened.load()["wake_at"] == wake_at
        assert reopened.load()["mode"] == "sleeping"
        for _ in range(10):
            await asyncio.sleep(0)
        assert after_restart.contexts == []
        # Move the test clock past the saved deadline; a host event causes re-evaluation.
        now = wake_at + 1
        resumed_host._signal.set()
        await eventually(lambda: len(after_restart.contexts) == 1)
        assert reopened.load()["mode"] == "awake"
        assert reopened.load()["wake_at"] is None
        wakes = [event for event in reopened.events() if event["kind"] == "subject.woke"]
        assert [event["data"]["cause"] for event in wakes] == ["wake_plan"]
    finally:
        await resumed_host.shutdown()
        reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_mode", ["sleeping", "paused", "stopped"])
async def test_human_message_wakes_sleep_but_respects_explicit_controls(tmp_path, initial_mode):
    provider = QueueProvider()
    async with running(tmp_path, provider, start_awake=False) as (runtime, store, _):
        state = store.load()
        state.update(mode=initial_mode, wake_at=time.time() + 60 if initial_mode == "sleeping" else None)
        store.commit(state)
        await runtime.message("Let's work on the new chapter together.")
        if initial_mode == "sleeping":
            await eventually(lambda: len(provider.contexts) == 1)
            assert store.load()["mode"] == "awake"
            observations = provider.contexts[0]["observations"]
            assert any(event["kind"] == "human.message" for event in observations)
        else:
            for _ in range(10):
                await asyncio.sleep(0)
            assert store.load()["mode"] == initial_mode
            assert provider.contexts == []
        messages = [event["data"]["text"] for event in store.events() if event["kind"] == "human.message"]
        assert messages == ["Let's work on the new chapter together."]


@pytest.mark.asyncio
@pytest.mark.parametrize("intervening_events", [0, 120])
async def test_pending_human_input_defers_sleep_and_keeps_useful_reply_work(tmp_path, intervening_events):
    provider = QueueProvider()
    sleep = Call("rest", "sleep", {"min_seconds": 60, "max_seconds": 60, "reason": "Rest after reading."})
    async with running(tmp_path, provider) as (runtime, store, executor):
        await eventually(lambda: len(provider.contexts) == 1)
        if intervening_events:
            store.commit(store.load(), events=[("observation", {"index": n}) for n in range(intervening_events)])
        await runtime.message("Please consider the new chapter before resting.")
        provider.replies.put_nowait(Reply(text="Preserve the completed observation.", calls=[
            Call("intent", "set_intentions", {"intentions": ["Read the next chapter"]}),
            Call("action", "deferred", {"label": "useful-work"}), sleep,
        ]))
        await eventually(lambda: len(provider.contexts) == 2 and executor.started == ["useful-work"])
        assert store.load()["mode"] == "awake"
        assert store.load()["intentions"] == ["Read the next chapter"]
        assert store.load()["cycles"] == 1
        history = store.events(limit=1000)
        assert not any(item["kind"] == "subject.sleeping" for item in history)
        assert any(item["kind"] == "tool.result" and item["data"]["call_id"] == "rest"
                   and "human message is waiting" in item["data"]["error"] for item in history)
        assert any(item["kind"] == "cycle.completed" and
                   item["data"]["text"] == "Preserve the completed observation." for item in history)
        # Drain any earlier observations; the sleep guard must reach input even
        # when it is beyond the first page, then release after delivery.
        while not any(item["kind"] == "human.message" for item in provider.contexts[-1]["observations"]):
            count = len(provider.contexts)
            provider.replies.put_nowait(Reply(text="Continue processing the observations."))
            await eventually(lambda: len(provider.contexts) == count + 1)
        provider.replies.put_nowait(Reply(calls=[sleep]))
        await eventually(lambda: store.load()["mode"] == "sleeping")
        assert store.load()["wake_at"] is not None


@pytest.mark.asyncio
async def test_alarms_leave_io_capacity_available_and_share_pending_bound(tmp_path):
    from intentide.actions import ActionExecutor

    provider = QueueProvider(Reply(calls=[
        Call("alarm-1", "alarm", {"seconds": 60, "label": "First reminder"}),
        Call("alarm-2", "alarm", {"seconds": 60, "label": "Second reminder"}),
        Call("write", "write_file", {"path": "reading.txt", "content": "Work continued while alarms waited."}),
    ]))
    materials = tmp_path / "materials"
    async with running(tmp_path, provider, executor=ActionExecutor(materials), max_actions=1,
                       max_pending=3) as (runtime, store, _):
        await eventually(lambda: bool(store.actions(statuses=["succeeded"])))
        assert (materials / "reading.txt").read_text() == "Work continued while alarms waited."
        assert len(store.actions(statuses=["running"])) == 2
        provider.replies.put_nowait(Reply(calls=[
            Call("alarm-3", "alarm", {"seconds": 60, "label": "Third reminder"}),
            Call("overflow", "alarm", {"seconds": 60, "label": "Beyond capacity"}),
        ]))
        await eventually(lambda: len(store.actions(statuses=["running"])) == 3)
        assert len(store.actions(statuses=["prepared", "running"])) == 3
        assert any(item["kind"] == "tool.result" and item["data"]["call_id"] == "overflow"
                   and "3 pending actions" in item["data"]["error"] for item in store.events())
        await runtime.control("stop")
        await eventually(lambda: not store.actions(statuses=["prepared", "running"]))
        assert len(store.actions(statuses=["cancelled"])) == 3


@pytest.mark.asyncio
async def test_sleep_keeps_alarms_and_queued_io_independent(tmp_path):
    class ControlledExecutor(DeferredExecutor):
        @staticmethod
        def tool_definitions():
            definitions = DeferredExecutor.tool_definitions()
            return definitions + [{"type": "function", "function": {
                **definitions[0]["function"], "name": "alarm",
            }}]

    executor = ControlledExecutor()
    provider = QueueProvider(Reply(calls=[
        Call("first", "deferred", {"label": "first"}),
        Call("second", "deferred", {"label": "second"}),
        Call("timer", "alarm", {"seconds": 60, "label": "timer"}),
        Call("rest", "sleep", {"min_seconds": 60, "max_seconds": 60, "reason": "Rest during pending work."}),
    ]))
    async with running(tmp_path, provider, executor=executor, max_actions=1,
                       max_pending=3) as (_, store, _):
        await eventually(lambda: executor.started == ["first", "timer"])
        assert store.load()["mode"] == "sleeping"
        assert store.actions(statuses=["prepared"])[0]["arguments"]["label"] == "second"
        executor.release("timer")
        await eventually(lambda: bool(store.actions(statuses=["succeeded"])))
        assert executor.started == ["first", "timer"]
        executor.release("first")
        await eventually(lambda: executor.started == ["first", "timer", "second"])
        executor.release("second")
        await eventually(lambda: len(store.actions(statuses=["succeeded"])) == 3)
        assert store.load()["mode"] == "sleeping"
        assert len(provider.contexts) == 1


@pytest.mark.asyncio
async def test_stop_cancels_running_action_and_prevents_queued_dispatch(tmp_path):
    provider = QueueProvider(Reply(calls=[
        Call("first", "deferred", {"label": "first"}),
        Call("second", "deferred", {"label": "second"}),
    ]))
    async with running(tmp_path, provider, max_actions=1) as (runtime, store, executor):
        await eventually(lambda: executor.started == ["first"] and len(provider.contexts) == 2)
        await runtime.control("stop")
        await eventually(lambda: all(action["status"] not in {"running", "prepared"} for action in store.actions()))
        statuses = {action["arguments"]["label"]: action["status"] for action in store.actions()}
        assert statuses == {"first": "outcome_unknown", "second": "cancelled"}
        assert executor.cancelled == ["first"]
        assert executor.started == ["first"]
        assert store.load()["mode"] == "stopped"
        assert store.load()["cycles"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("max_actions", [1, 2])
async def test_stop_resume_waits_for_physical_write_before_replacing_same_target(tmp_path, monkeypatch, max_actions):
    materials = tmp_path / "materials"
    executor = ActionExecutor(materials)
    at_replace, release = threading.Event(), threading.Event()
    replaced = []
    real_replace = os.replace

    def blocked_replace(source, destination):
        content = Path(source).read_text()
        if content == "Earlier write":
            at_replace.set()
            if not release.wait(5):
                raise TimeoutError("The test did not release the physical write")
        real_replace(source, destination)
        replaced.append(content)

    monkeypatch.setattr("intentide.actions.os.replace", blocked_replace)
    provider = QueueProvider(Reply(calls=[Call("earlier", "write_file", {
        "path": "shared.txt", "content": "Earlier write"})]))
    async with running(tmp_path, provider, executor=executor, max_actions=max_actions) as (runtime, store, _):
        try:
            await eventually(at_replace.is_set)
            await runtime.control("stop")
            await eventually(lambda: runtime._model is None)
            earlier = store.actions()[0]
            assert earlier["status"] == "running"
            assert not runtime._workers[earlier["id"]].done()
            assert replaced == []
            provider.replies.put_nowait(Reply(calls=[Call("later", "write_file", {
                "path": "./shared.txt", "content": "Later write"})]))
            await runtime.control("resume")
            await eventually(lambda: len(store.actions()) == 2)
            expected = "prepared" if max_actions == 1 else "running"
            await eventually(lambda: store.actions()[1]["status"] == expected)
            # Let a dispatched second worker reach the target lane, if it has a slot.
            await asyncio.sleep(0)
            assert store.actions()[0]["status"] == "running"
            assert replaced == []
            release.set()
            await eventually(lambda: len(store.actions(statuses=["succeeded"])) == 2)
            earlier, later = store.actions()
            assert earlier["result"]["sha256"] == hashlib.sha256(b"Earlier write").hexdigest()
            assert later["result"]["sha256"] == hashlib.sha256((materials / "shared.txt").read_bytes()).hexdigest()
            assert (materials / "shared.txt").read_text() == "Later write"
            assert replaced == ["Earlier write", "Later write"]
        finally:
            release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("replace_fails", [False, True])
async def test_stop_then_shutdown_settles_submitted_write_and_cancels_waiting_write(tmp_path, monkeypatch, replace_fails):
    materials = tmp_path / "materials"
    executor = ActionExecutor(materials)
    (materials / "shared.txt").write_text("Original")
    at_replace, release = threading.Event(), threading.Event()
    attempted = []
    real_replace = os.replace

    def blocked_replace(source, destination):
        content = Path(source).read_text()
        attempted.append(content)
        if content == "Submitted write":
            at_replace.set()
            if not release.wait(5):
                raise TimeoutError("The test did not release the physical write")
            if replace_fails:
                raise OSError("Physical replacement failed")
        real_replace(source, destination)

    monkeypatch.setattr("intentide.actions.os.replace", blocked_replace)
    provider = QueueProvider(Reply(calls=[
        Call("submitted", "write_file", {"path": "shared.txt", "content": "Submitted write"}),
        Call("waiting", "write_file", {"path": "./shared.txt", "content": "Waiting write"}),
    ]))
    store = Store(tmp_path / "subject.sqlite3")
    runtime = Runtime(store, provider, executor, max_actions=2)
    shutdown = None
    await runtime.start()
    await runtime.control("resume")
    try:
        await eventually(lambda: at_replace.is_set() and len(store.actions(statuses=["running"])) == 2)
        await asyncio.sleep(0)
        await runtime.control("stop")
        await eventually(lambda: store.actions()[1]["status"] == "cancelled")
        first, waiting = store.actions()
        assert first["status"] == "running"
        assert "before the file write was submitted" in waiting["result"]["reason"]
        shutdown = asyncio.create_task(runtime.shutdown())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not shutdown.done()
        assert store.actions()[0]["status"] == "running"
        release.set()
        await asyncio.wait_for(shutdown, 2)
        first, waiting = store.actions()
        assert first["status"] == ("failed" if replace_fails else "succeeded")
        assert waiting["status"] == "cancelled"
        assert attempted == ["Submitted write"]
        if replace_fails:
            assert first["result"]["error"] == "Physical replacement failed"
            assert (materials / "shared.txt").read_text() == "Original"
        else:
            assert first["result"]["sha256"] == hashlib.sha256(b"Submitted write").hexdigest()
            assert (materials / "shared.txt").read_text() == "Submitted write"
        assert sorted(path.name for path in materials.iterdir()) == ["shared.txt"]
    finally:
        release.set()
        if shutdown is None:
            await runtime.shutdown()
        else:
            await asyncio.gather(shutdown, return_exceptions=True)
        store.close()


@pytest.mark.asyncio
async def test_out_of_order_action_results_keep_their_identity(tmp_path):
    provider = QueueProvider(Reply(calls=[
        Call("slow", "deferred", {"label": "slow"}),
        Call("fast", "deferred", {"label": "fast"}),
    ]))
    async with running(tmp_path, provider) as (_, store, executor):
        await eventually(lambda: len(executor.started) == 2)
        executor.release("fast")
        await eventually(lambda: len(store.actions(statuses=["succeeded"])) == 1)
        assert store.actions(statuses=["running"])[0]["arguments"]["label"] == "slow"
        executor.release("slow")
        await eventually(lambda: len(store.actions(statuses=["succeeded"])) == 2)
        for action in store.actions():
            assert action["result"]["label"] == action["arguments"]["label"]
        completion_order = [event["data"]["result"]["label"] for event in store.events()
                            if event["kind"] == "action.updated" and event["data"]["status"] == "succeeded"]
        assert completion_order == ["fast", "slow"]


@pytest.mark.asyncio
async def test_pause_allows_existing_action_to_settle_but_dispatches_no_new_work(tmp_path):
    provider = QueueProvider(Reply(calls=[
        Call("first", "deferred", {"label": "first"}),
        Call("second", "deferred", {"label": "second"}),
    ]))
    async with running(tmp_path, provider, max_actions=1) as (runtime, store, executor):
        await eventually(lambda: executor.started == ["first"])
        await runtime.control("pause")
        executor.release("first")
        await eventually(lambda: len(store.actions(statuses=["succeeded"])) == 1)
        assert store.actions(statuses=["prepared"])[0]["arguments"]["label"] == "second"
        assert executor.started == ["first"]
        assert store.load()["mode"] == "paused"
        await runtime.control("resume")
        await eventually(lambda: executor.started == ["first", "second"])


@pytest.mark.asyncio
async def test_agent_revises_policy_and_intentions_before_sampling_next_activity(tmp_path):
    revised = [{"id": "read", "title": "Read the new chapter", "instruction": "Compare its narrator with chapter one.",
                "weight": 1, "min_steps": 5, "max_steps": 5}]
    provider = QueueProvider(Reply(calls=[
        Call("intent", "set_intentions", {"intentions": ["Understand the narrator's perspective"]}),
        Call("policy", "set_policy", {"options": revised, "reason": "A new chapter became available."}),
        Call("finished", "finish_activity", {"reason": "Exploration found the next material."}),
    ]))
    async with running(tmp_path, provider) as (_, store, _):
        await eventually(lambda: len(provider.contexts) == 2)
        next_state = provider.contexts[-1]["subject"]
        assert next_state["intentions"] == ["Understand the narrator's perspective"]
        assert next_state["activity"]["id"] == "read"
        assert next_state["activity"]["policy_version"] == 2
        assert next_state["activity"]["remaining_steps"] == 5
        changes = [event["data"] for event in store.events() if event["kind"] == "policy.changed"]
        selections = [event["data"] for event in store.events() if event["kind"] == "activity.selected"]
        assert changes[0]["reason"] == "A new chapter became available."
        assert selections[-1]["policy"] == next_state["policy"]
        assert selections[-1]["activity"] == next_state["activity"]


@pytest.mark.asyncio
async def test_invalid_model_tool_arguments_are_observations_not_subject_failures(tmp_path):
    provider = QueueProvider(Reply(calls=[
        Call("bad-policy", "set_policy", {"options": [], "reason": "Invalid distribution"}),
        Call("bad-sleep", "sleep", {"min_seconds": -1, "max_seconds": 2, "reason": "Invalid duration"}),
        Call("unknown", "missing_tool", {}),
    ]))
    async with running(tmp_path, provider) as (_, store, _):
        await eventually(lambda: len(provider.contexts) == 2)
        assert store.load()["mode"] == "awake"
        assert store.load()["policy"]["version"] == 1
        errors = [event["data"] for event in provider.contexts[-1]["observations"]
                  if event["kind"] == "tool.result" and "error" in event["data"]]
        assert {error["call_id"] for error in errors} == {"bad-policy", "bad-sleep", "unknown"}


@pytest.mark.asyncio
async def test_restart_recovers_unknown_effects_without_replaying_them(tmp_path):
    path = tmp_path / "recovery.sqlite3"
    previous_host = Store(path)
    previous_host.commit(previous_host.load(), actions=[
        {"id": "already-dispatched", "name": "deferred", "arguments": {"label": "unknown"}},
        {"id": "not-dispatched", "name": "deferred", "arguments": {"label": "prepared"}},
    ])
    previous_host.transition_action("already-dispatched", "running")
    previous_host.close()
    store = Store(path)
    executor = DeferredExecutor()
    runtime = Runtime(store, QueueProvider(), executor)
    await runtime.start()
    await runtime.control("resume")
    try:
        await eventually(lambda: executor.started == ["prepared"])
        by_id = {action["id"]: action for action in store.actions()}
        assert by_id["already-dispatched"]["status"] == "outcome_unknown"
        assert by_id["not-dispatched"]["status"] == "running"
        assert executor.started == ["prepared"]
    finally:
        await runtime.shutdown()
        store.close()


@pytest.mark.asyncio
async def test_pending_capacity_remains_bounded_while_model_keeps_requesting_actions(tmp_path):
    provider = QueueProvider(*(Reply(calls=[Call(f"call-{i}", "deferred", {"label": f"action-{i}"})])
                               for i in range(10)))
    async with running(tmp_path, provider, max_actions=1, max_pending=2) as (runtime, store, executor):
        await eventually(lambda: len(provider.contexts) == 11)
        pending = store.actions(statuses=["prepared", "running"])
        assert len(pending) == 2
        assert len(store.actions()) == 2
        assert executor.started == ["action-0"]
        assert store.load()["cycles"] == 10
        assert store.load()["mode"] == "awake"
        rejections = [event["data"] for event in store.events()
                      if event["kind"] == "tool.result" and "error" in event["data"]]
        assert len(rejections) == 8
        assert all("2 pending actions" in item["error"] for item in rejections)
        executor.release("action-0")
        await eventually(lambda: executor.started == ["action-0", "action-1"])
        provider.replies.put_nowait(Reply(calls=[Call("after-space", "deferred", {"label": "action-after-space"})]))
        await eventually(lambda: len(provider.contexts) == 12)
        assert len(store.actions(statuses=["prepared", "running"])) == 2
        assert len(store.actions()) == 3
        assert runtime.snapshot()["runtime_running"]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_value", [{"unsupported": {1, 2}}, {"not_finite": float("nan")}])
async def test_invalid_action_receipt_is_unknown_without_crashing_subject(tmp_path, invalid_value):
    class InvalidReceiptExecutor(DeferredExecutor):
        async def execute(self, name, arguments):
            return invalid_value

    provider = QueueProvider(Reply(calls=[Call("invalid", "deferred", {"label": "invalid-receipt"})]))
    async with running(tmp_path, provider, executor=InvalidReceiptExecutor()) as (runtime, store, _):
        await eventually(lambda: bool(store.actions(statuses=["outcome_unknown"])))
        action = store.actions()[0]
        assert "invalid receipt" in action["result"]["error"]
        assert store.load()["mode"] == "awake"
        assert runtime.snapshot()["runtime_running"]
        provider.replies.put_nowait(Reply(text="Continue with the recorded uncertainty."))
        await eventually(lambda: len(provider.contexts) == 3)
        assert store.load()["cycles"] == 2
        assert not any(event["kind"] == "runtime.error" for event in store.events())


@pytest.mark.asyncio
async def test_resume_after_main_failure_preserves_state_and_requires_host_restart(tmp_path, monkeypatch):
    provider = QueueProvider()
    async with running(tmp_path, provider) as (runtime, store, _):
        await eventually(lambda: len(provider.contexts) == 1)

        def fail_before_next_model(state):
            raise RuntimeError("Injected scheduler failure")

        monkeypatch.setattr(runtime, "_begin_cycle", fail_before_next_model)
        provider.replies.put_nowait(Reply(text="The last completed observation."))
        await eventually(lambda: runtime._main.done())
        assert isinstance(runtime._main.exception(), RuntimeError)
        failed_state = store.load()
        assert failed_state["mode"] == "paused"
        assert failed_state["last_error"]
        with pytest.raises(ValueError, match="Restart the Intentide host"):
            await runtime.control("resume")
        assert store.load() == failed_state
        assert not runtime.snapshot()["runtime_running"]
        assert len(provider.contexts) == 1
        await runtime.control("stop")
        assert store.load()["mode"] == "stopped"


@pytest.mark.asyncio
async def test_shutdown_recovers_running_actions_after_main_loop_failure(tmp_path, monkeypatch):
    store = Store(tmp_path / "failed-host.sqlite3")
    executor = DeferredExecutor()
    provider = QueueProvider(Reply(calls=[Call("slow", "deferred", {"label": "unfinished"})]))
    runtime = Runtime(store, provider, executor)
    await runtime.start()
    await runtime.control("resume")
    try:
        await eventually(lambda: executor.started == ["unfinished"] and len(provider.contexts) == 2)

        def fail_before_next_model(state):
            raise RuntimeError("Injected scheduler failure")

        monkeypatch.setattr(runtime, "_begin_cycle", fail_before_next_model)
        provider.replies.put_nowait(Reply(text="One more observation before the host fails."))
        await eventually(lambda: runtime._main.done())
        assert isinstance(runtime._main.exception(), RuntimeError)
        assert store.actions()[0]["status"] == "running"
        assert store.load()["mode"] == "paused"
    finally:
        await runtime.shutdown()
    try:
        assert executor.cancelled == ["unfinished"]
        assert store.actions()[0]["status"] == "outcome_unknown"
        assert not runtime.snapshot()["runtime_running"]
        kinds = [event["kind"] for event in store.events()]
        assert "runtime.error" in kinds
        assert kinds[-1] == "runtime.closed"
    finally:
        store.close()


@pytest.mark.asyncio
async def test_recall_reads_every_character_of_a_retained_long_event(tmp_path):
    import json

    provider = QueueProvider()
    async with running(tmp_path, provider, start_awake=False) as (runtime, store, _):
        long_text = "A retained observation: " + "Chapter details: 潮水, including the narrator's perspective. " * 150
        store.commit(store.load(), events=[("reading.observation", {"text": long_text})])
        retained = store.recent_events(limit=1)[0]
        sequence = retained["seq"]
        await runtime.control("resume")
        await eventually(lambda: len(provider.contexts) == 1)
        compacted = next(event for event in provider.contexts[0]["observations"] if event["seq"] == sequence)
        assert compacted["truncated"] is True
        assert "data" not in compacted
        chunks = [compacted["json_excerpt"]]
        offset = compacted["next_offset"]
        assert offset == len(chunks[0])
        request_index = 0
        while True:
            request_index += 1
            call_id = f"recall-{request_index}"
            provider.replies.put_nowait(Reply(calls=[Call(call_id, "recall_event", {
                "seq": sequence, "offset": offset, "limit": 1200,
            })]))
            await eventually(lambda: len(provider.contexts) == request_index + 1)
            receipt = next(event["data"]["result"] for event in provider.contexts[-1]["observations"]
                           if event["kind"] == "tool.result" and event["data"]["call_id"] == call_id)
            assert len(receipt["text"]) <= 1200
            chunks.append(receipt["text"])
            offset = receipt["next_offset"]
            if offset is None:
                break
        assert json.loads("".join(chunks)) == retained
        assert receipt["total_characters"] == len("".join(chunks))
        # Both display and model context are bounded, while recall retains the original.
        snapshot_event = next(event for event in runtime.snapshot()["events"] if event["seq"] == sequence)
        assert snapshot_event["data"]["text"] != long_text
        assert "full content is retained in history" in snapshot_event["data"]["text"]
        assert store.events(after=sequence - 1, limit=1)[0]["data"]["text"] == long_text


@pytest.mark.asyncio
async def test_context_budget_advances_cursor_only_through_delivered_observations(tmp_path):
    import json

    provider = QueueProvider()
    async with running(tmp_path, provider, start_awake=False) as (runtime, store, _):
        store.commit(store.load(), events=[("reading.observation", {
            "index": index, "text": f"Observation {index}: " + "x" * 4000,
        }) for index in range(40)])
        original = [event for event in store.events() if event["kind"] == "reading.observation"]
        all_sequences = {event["seq"] for event in original}
        await runtime.control("resume")
        await eventually(lambda: len(provider.contexts) == 1)
        first = provider.contexts[0]["observations"]
        assert sum(len(json.dumps(event, ensure_ascii=False)) for event in first) <= 48_000
        first_sequences = {event["seq"] for event in first if event["kind"] == "reading.observation"}
        assert first_sequences < all_sequences
        first_cursor = first[-1]["seq"]
        # Arrive while the model is still using the preceding snapshot.
        await runtime.message("A message that arrived during the model request.")
        late = store.recent_events(limit=1)[0]
        delivered = set(first_sequences)
        previous_cursor = first_cursor
        while store.load()["seen_event_seq"] < late["seq"]:
            expected = len(provider.contexts) + 1
            provider.replies.put_nowait(Reply(text="Process only the observations supplied so far."))
            await eventually(lambda: len(provider.contexts) == expected)
            assert store.load()["seen_event_seq"] == previous_cursor
            context = provider.contexts[-1]
            observations = context["observations"]
            assert observations[0]["seq"] == previous_cursor + 1
            # History never leaks not-yet-delivered observations across a full
            # budget, and uses the same budget without duplicating new input.
            assert all(event["seq"] <= previous_cursor for event in context["recent_history"])
            assert sum(len(json.dumps(event, ensure_ascii=False)) for event in
                       context["recent_history"] + observations) <= 48_000
            delivered.update(event["seq"] for event in observations if event["kind"] == "reading.observation")
            previous_cursor = observations[-1]["seq"]
        assert delivered == all_sequences
        # Excerpting changes neither the retained facts nor their ordering.
        retained = [event for event in store.events() if event["kind"] == "reading.observation"]
        assert retained == original


@pytest.mark.asyncio
async def test_working_history_keeps_source_across_activity_and_tool_events(tmp_path):
    provider = QueueProvider()
    async with running(tmp_path, provider, start_awake=False) as (runtime, store, _):
        store.commit(store.load(), events=[("cycle.completed", {"text": "A poem to read after waking."})])
        poem = store.recent_events(limit=1)[0]
        # A policy change and a few actions can create more than twelve events
        # while taking only a small fraction of a useful working context.
        store.commit(store.load(), events=[("tool.result", {"index": index, "result": "done"})
                                           for index in range(20)])
        state = store.load()
        state["seen_event_seq"] = store.recent_events(limit=1)[0]["seq"]
        store.commit(state)
        await runtime.control("resume")
        await eventually(lambda: len(provider.contexts) == 1)
        context = provider.contexts[0]
        assert poem in context["recent_history"]
        assert not {event["seq"] for event in context["recent_history"]} & {
            event["seq"] for event in context["observations"]}


def test_small_receipts_keep_nested_scalars_arrays_and_read_offsets():
    event = {"seq": 7, "kind": "action.updated", "created_at": 1.0, "data": {
        "result": {"entries": [{"bytes": index, "present": True} for index in range(70)],
                   "text": "x" * 1800, "next_offset": 1800, "truncated": False}}}
    assert Runtime._context_event(event) == event


def synthetic_execution(identity, *, created=False):
    return {
        "backend": "docker-runsc", "version": 1, "owner": "synthetic-owner",
        "name": "intentide-python-" + identity, "image_ref": "python@sha256:" + "a" * 64,
        "image_id": "sha256:" + "b" * 64, "container_id": "c" * 64 if created else None,
        "input_sha256": {"test.py": "d" * 64},
        "phase": "created" if created else "intent", "cleanup_pending": True,
    }


class SyntheticLifecycleExecutor:
    """An explicit lifecycle fixture; never invokes Docker or Python code."""

    def __init__(self, *, cancel_as_task=False):
        self.started = asyncio.Event()
        self.reconciled = []
        self.cancel_as_task = cancel_as_task

    def tool_definitions(self):
        return [{"type": "function", "function": {
            "name": "run_python", "description": "Synthetic lifecycle fixture.",
            "parameters": {"type": "object", "properties": {}}}}]

    def capabilities(self):
        return {"python_execution": {"available": True, "reason": None}}

    async def reconcile(self, actions, record_execution):
        self.reconciled.extend((item["id"], item["status"]) for item in actions)
        for action in actions:
            record_execution(action["id"], {**action["execution"], "phase": "cleaned", "cleanup_pending": False})

    async def execute_action(self, action, record_execution):
        metadata = synthetic_execution(action["id"])
        record_execution(action["id"], metadata)
        metadata = {**metadata, "phase": "created", "container_id": "c" * 64}
        record_execution(action["id"], metadata)
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # An asynchronous cleanup must settle before the worker is done.
            await asyncio.sleep(0)
            partial = {
                "stdout": "Partial output retained", "cleanup_confirmed": True,
            }
            record_execution(action["id"], {**metadata, "phase": "cleaned", "cleanup_pending": False,
                                            "partial_result": partial})
            if self.cancel_as_task:
                raise
            raise ActionOutcomeUnknown("Interrupted after execution began", result=partial) from None


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_as_task", [False, True])
async def test_stop_settles_execution_cleanup_and_preserves_partial_unknown_receipt(tmp_path, cancel_as_task):
    executor = SyntheticLifecycleExecutor(cancel_as_task=cancel_as_task)
    provider = QueueProvider(Reply(calls=[Call("execute", "run_python", {})]))
    async with running(tmp_path, provider, executor=executor) as (runtime, store, _):
        await eventually(lambda: executor.started.is_set() and len(provider.contexts) == 2)
        action = store.actions()[0]
        assert action["execution"]["container_id"] == "c" * 64
        assert store.pending_execution_cleanup()[0]["id"] == action["id"]
        assert provider.contexts[-1]["capabilities"] == executor.capabilities()
        assert runtime.snapshot()["capabilities"] == executor.capabilities()
        await runtime.control("stop")
        await eventually(lambda: store.action(action["id"])["status"] == "outcome_unknown")
        receipt = store.action(action["id"])
        assert receipt["result"]["stdout"] == "Partial output retained"
        assert receipt["result"]["cleanup_confirmed"] is True
        assert receipt["execution"]["phase"] == "cleaned"
        assert store.pending_execution_cleanup() == []
        assert store.load()["mode"] == "stopped"


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_mode", ["clean", "unavailable", "missing-hook"])
async def test_start_reconciles_running_and_terminal_executions_without_replay(tmp_path, cleanup_mode):
    cleanup_fails = cleanup_mode != "clean"
    class RecoveringExecutor(SyntheticLifecycleExecutor):
        async def reconcile(self, actions, record_execution):
            if cleanup_fails:
                raise OSError("Synthetic sandbox unavailable")
            await super().reconcile(actions, record_execution)

        async def execute_action(self, action, record_execution):
            raise AssertionError("An uncertain execution must never be replayed")

    store = Store(tmp_path / "subject.sqlite3")
    executor = RecoveringExecutor()
    if cleanup_mode == "missing-hook":
        executor.reconcile = None
    provider = QueueProvider()
    runtime = Runtime(store, provider, executor)
    store.commit(store.load(), actions=[{"id": name, "name": "run_python", "arguments": {}}
                                       for name in ("inflight", "old-unknown")])
    for name in ("inflight", "old-unknown"):
        store.transition_action(name, "running")
        store.record_execution(name, synthetic_execution(name, created=True))
    store.transition_action("old-unknown", "outcome_unknown", {"reason": "Earlier interrupted host"})
    await runtime.start()
    try:
        assert {item["status"] for item in store.actions()} == {"outcome_unknown"}
        if cleanup_fails:
            assert len(store.pending_execution_cleanup()) == 2
            assert not runtime.snapshot()["capabilities"]["python_execution"]["available"]
        else:
            assert executor.reconciled == [("inflight", "running"), ("old-unknown", "outcome_unknown")]
            assert store.pending_execution_cleanup() == []
        await runtime.control("resume")
        await eventually(lambda: len(provider.contexts) == 1)
        assert store.load()["mode"] == "awake"
        assert not executor.started.is_set()
        if cleanup_fails:
            assert all(tool["function"]["name"] != "run_python" for tool in runtime._tools)
            assert not provider.contexts[0]["capabilities"]["python_execution"]["available"]
    finally:
        await runtime.shutdown()
        store.close()
