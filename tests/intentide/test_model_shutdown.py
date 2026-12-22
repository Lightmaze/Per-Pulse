"""Graceful host shutdown retains request accounting without applying decisions."""
import asyncio

import pytest

from intentide.provider import ProviderError, Reply, ToolCall
from intentide.runtime import Runtime
from intentide.store import Store


class UnusedExecutor:
    """Advertise an explicit fixture action that a discarded reply must not run."""

    @staticmethod
    def tool_definitions():
        return [{"type": "function", "function": {
            "name": "fixture_action", "description": "A test-only external action.",
            "parameters": {"type": "object", "properties": {}}}}]

    async def execute(self, name, arguments):
        raise AssertionError("A discarded request must not dispatch actions")


class ClosingProvider:
    """The test controls whether cancellation returns a reply or an error."""

    def __init__(self, reply, *, on_cancel="cancelled"):
        self.reply = reply
        self.on_cancel = on_cancel
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.returned = asyncio.Event()
        self.contexts = []

    async def respond(self, context, tools):
        self.contexts.append(context)
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            # Let shutdown await a genuine asynchronous adapter cleanup.
            await asyncio.sleep(0)
            if self.on_cancel == "cancelled":
                raise
            if self.on_cancel == "failure":
                raise ProviderError("Synthetic provider failure", retryable=False)
            if self.on_cancel == "retryable_failure":
                raise ProviderError("Synthetic transient failure", retryable=True, retry_after=300)
        self.returned.set()
        return self.reply


def stale_reply():
    return Reply(text="An obsolete decision.", calls=[
        ToolCall("intent", "set_intentions", {"intentions": ["Must not replace current intent"]}),
        ToolCall("finish", "finish_activity", {"reason": "Must not finish the current activity"}),
        ToolCall("sleep", "sleep", {"min_seconds": 10, "max_seconds": 10,
                                  "reason": "Must not change the saved mode"}),
        ToolCall("effect", "fixture_action", {}),
    ], usage={"input_tokens": 20, "output_tokens": 5,
              "input_tokens_details": {"cached_tokens": 7}},
        response_id="resp_obsolete", model="synthetic-reported-model",
        incomplete_reason="max_output_tokens")


async def begin(store, provider):
    state = store.load()
    state.update(mode="awake", intentions=["Keep the current direction"])
    state["policy"]["options"][0].update(min_steps=100, max_steps=100)
    store.commit(state)
    runtime = Runtime(store, provider, UnusedExecutor())
    await runtime.start()
    await asyncio.wait_for(provider.entered.wait(), 2)
    return runtime


def subject_values(store):
    return {key: value for key, value in store.load().items() if key != "revision"}


def discarded(store):
    return [event for event in store.events() if event["kind"] == "cycle.discarded"]


@pytest.mark.asyncio
@pytest.mark.parametrize("settlement", ["completed", "reply", "cancelled", "failure", "retryable_failure"])
async def test_shutdown_retains_one_receipt_without_applying_obsolete_decision(tmp_path, settlement):
    path = tmp_path / "subject.sqlite3"
    store = Store(path)
    provider = ClosingProvider(stale_reply(), on_cancel=settlement)
    runtime = await begin(store, provider)
    before = subject_values(store)
    runtime._failures, runtime._retry_at = 2, 123.0
    try:
        if settlement == "completed":
            provider.release.set()
            # The provider wakes this waiter immediately before returning. Its
            # Task has settled, while the real loop has not collected it yet.
            await asyncio.wait_for(provider.returned.wait(), 2)
            assert runtime._model.done()
            assert store.load()["cycles"] == 0
        await runtime.shutdown()
        assert subject_values(store) == before
        assert store.actions() == []
        assert runtime._failures == 2 and runtime._retry_at == 123.0
        receipts = discarded(store)
        assert len(receipts) == 1
        receipt = receipts[0]["data"]
        assert receipt["request_id"]
        if settlement in {"completed", "reply"}:
            assert receipt["usage"] == provider.reply.usage
            assert receipt["usage_status"] == "reported"
            assert receipt["outcome"] == "replied"
            assert receipt["response_id"] == "resp_obsolete"
            assert receipt["model"] == "synthetic-reported-model"
            assert receipt["incomplete_reason"] == "max_output_tokens"
        else:
            assert receipt["usage"] is None
            assert receipt["usage_status"] == "unknown"
            assert receipt["outcome"] == ("cancelled" if settlement == "cancelled" else "failed")
            assert "response_id" not in receipt and "model" not in receipt
        assert not any(event["kind"] in {"cycle.completed", "tool.result", "provider.error"}
                       for event in store.events())
        await runtime.shutdown()
        assert discarded(store) == receipts
    finally:
        await runtime.shutdown()
        store.close()

    store = Store(path)
    resumed = None
    try:
        assert discarded(store) == receipts
        assert subject_values(store) == before
        assert store.actions() == []
        # Reopening preserves the discarded receipt, and a new ordinary step
        # can advance the same activity with fresh intent and request identity.
        following = ClosingProvider(Reply(text="A current decision.", calls=[
            ToolCall("intent", "set_intentions", {"intentions": ["Continue the current work"]}),
            ToolCall("sleep", "sleep", {"min_seconds": 600, "max_seconds": 600,
                                      "reason": "Rest after the current step"}),
        ]))
        following.release.set()
        resumed = Runtime(store, following, UnusedExecutor())
        await resumed.start()
        async with asyncio.timeout(2):
            while store.load()["cycles"] == 0:
                await asyncio.sleep(0)
        current = store.load()
        assert current["mode"] == "sleeping"
        assert current["intentions"] == ["Continue the current work"]
        assert current["activity"]["id"] == before["activity"]["id"]
        assert current["activity"]["remaining_steps"] == before["activity"]["remaining_steps"] - 1
        assert current["seen_event_seq"] > before["seen_event_seq"]
        assert current["cycles"] == 1
        completed = [event["data"] for event in store.events() if event["kind"] == "cycle.completed"]
        assert len(completed) == 1
        assert completed[0]["request_id"] and completed[0]["request_id"] != receipt["request_id"]
        assert completed[0]["usage"] == {} and completed[0]["usage_status"] == "unknown"
        assert "response_id" not in completed[0] and "model" not in completed[0]
        assert discarded(store) == receipts
        assert store.actions() == []
    finally:
        if resumed:
            await resumed.shutdown()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("usage,usage_status", [({}, "unknown"),
                                               ({"input_tokens": 0, "output_tokens": 0}, "reported")])
async def test_shutdown_distinguishes_missing_usage_from_reported_zero(tmp_path, usage, usage_status):
    store = Store(tmp_path / "subject.sqlite3")
    provider = ClosingProvider(Reply(usage=usage), on_cancel="reply")
    runtime = await begin(store, provider)
    try:
        await runtime.shutdown()
        receipt = discarded(store)[0]["data"]
        assert receipt["usage"] == usage
        assert receipt["usage_status"] == usage_status
        assert store.load()["cycles"] == 0
    finally:
        await runtime.shutdown()
        store.close()
