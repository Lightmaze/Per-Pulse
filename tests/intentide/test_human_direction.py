"""Human-owned direction survives history windows and supersedes stale decisions.

These tests use temporary databases and explicitly synthetic model replies.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import time

import httpx
import pytest

from intentide.app import create_app
from intentide.provider import Reply, ToolCall
from intentide.runtime import Runtime
from intentide.store import ConflictError, Store


class QueueProvider:
    def __init__(self):
        self.contexts = []
        self.tools = []
        self.replies = asyncio.Queue()

    async def respond(self, context, tools):
        self.contexts.append(context)
        self.tools.append(tools)
        return await self.replies.get()


class DeferredExecutor:
    def __init__(self):
        self.started = []
        self.cancelled = []
        self.release = asyncio.Event()

    @staticmethod
    def tool_definitions():
        return [{"type": "function", "function": {
            "name": name, "description": "An explicitly test-controlled action.",
            "parameters": {"type": "object", "properties": {}},
        }} for name in ("deferred", "write_file")]

    async def execute(self, name, arguments):
        self.started.append(name)
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.append(name)
            raise
        return {"completed": name}


async def eventually(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.001)


@asynccontextmanager
async def running(tmp_path, provider=None, executor=None):
    store = Store(tmp_path / "subject.sqlite3")
    provider = provider or QueueProvider()
    runtime = Runtime(store, provider, executor or DeferredExecutor())
    try:
        await runtime.start()
        yield runtime, store, provider
    finally:
        await runtime.shutdown()
        store.close()


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path / "direction.sqlite3")
    try:
        yield value
    finally:
        value.close()


def test_legacy_subject_replacement_and_clear_survive_reopening(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    store = Store(path)
    try:
        assert store.load()["human_direction"] == {"text": "", "version": 0}
        legacy = store.load()
        del legacy["human_direction"]
        store._conn.execute("UPDATE subject SET data = ? WHERE singleton = 1", (json.dumps(legacy),))
    finally:
        store.close()

    for version, text in enumerate(("Investigate the materials.", "Develop a useful artifact.",
                                    "Develop a useful artifact.", ""), start=1):
        store = Store(path)
        try:
            before = store.load()
            if version == 1:
                assert before == {**legacy, "human_direction": {"text": "", "version": 0}}
                assert store.events() == []
            updated = store.set_human_direction(text, version - 1)
            assert updated == {
                **before, "human_direction": {"text": text, "version": version},
                "revision": before["revision"] + 1, "generation": before["generation"] + 1,
            }
            events = store.events()
            assert len(events) == version
            assert events[-1]["kind"] == "human.direction"
            assert events[-1]["data"] == {"text": text, "version": version}
        finally:
            store.close()
    store = Store(path)
    try:
        assert store.load() == updated
        assert [event["data"]["version"] for event in store.events()] == [1, 2, 3, 4]
    finally:
        store.close()


def test_conflicting_direction_update_has_no_side_effects_across_connections(tmp_path):
    first = Store(tmp_path / "shared.sqlite3")
    second = Store(tmp_path / "shared.sqlite3")
    try:
        stale_version = second.load()["human_direction"]["version"]
        current = first.set_human_direction("Keep the accepted direction.", stale_version)
        events = first.events()
        with pytest.raises(ConflictError):
            second.set_human_direction("A stale editor must not win.", stale_version)
        assert second.load() == current
        assert second.events() == events
        assert second.actions() == []
    finally:
        second.close()
        first.close()


def test_event_failure_rolls_back_direction_and_its_source(store, monkeypatch):
    before = store.set_human_direction("Retain this direction.", 0)
    events, views = store.events(), store.recent_event_views()
    original_event = store._event

    def failing_event(kind, data, now):
        original_event(kind, data, now)
        raise RuntimeError("Synthetic failure after source insertion")

    monkeypatch.setattr(store, "_event", failing_event)
    with pytest.raises(RuntimeError, match="Synthetic failure"):
        store.set_human_direction("", 1)
    assert store.load() == before
    assert store.events() == events
    assert store.recent_event_views() == views


def test_store_rejects_invalid_text_and_noninteger_versions_without_mutation(store):
    before = store.load()
    invalid = [("Valid text", version) for version in (True, False, -1, 0.0, "0", None)]
    invalid += [(text, 0) for text in (None, 7, [], "x" * 16_001)]
    for text, version in invalid:
        with pytest.raises(ValueError):
            store.set_human_direction(text, version)
        assert store.load() == before
        assert store.events() == []


def test_ordinary_commit_cannot_replace_direction_and_legacy_candidates_keep_it(store):
    before = store.set_human_direction("Only human control may change this.", 0)
    events = store.events()
    candidate = {**before, "human_direction": {"text": "An unauthorized replacement", "version": 2}}
    with pytest.raises(ValueError):
        store.commit(candidate, events=[("cycle.completed", {"text": "Must roll back."})])
    assert store.load() == before
    assert store.events() == events

    candidate = {**before, "cycles": before["cycles"] + 1}
    del candidate["human_direction"]
    saved = store.commit(candidate)
    assert saved["human_direction"] == before["human_direction"]
    assert saved["cycles"] == before["cycles"] + 1
    assert store.events() == events


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["sleeping", "paused", "stopped"])
async def test_direction_api_preserves_mode_and_sleep_plan(tmp_path, mode):
    async with running(tmp_path) as (runtime, store, provider):
        state = store.load()
        state.update(mode=mode, wake_at=time.time() + 3600, sleep_reason="An existing sleep plan.")
        before = store.commit(state)
        app = create_app(runtime)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="http://localhost:3000") as client:
            response = await client.post("/api/direction", json={
                "text": "A" * 16_000, "expected_version": 0,
            })
            assert response.status_code == 200
            updated = response.json()
            assert updated == {
                **before, "human_direction": {"text": "A" * 16_000, "version": 1},
                "revision": before["revision"] + 1, "generation": before["generation"] + 1,
            }
            events = store.events()
            conflict = await client.post("/api/direction", json={"text": "Stale", "expected_version": 0})
            assert conflict.status_code == 409
            assert store.load() == updated
            assert store.events() == events
            cleared = await client.post("/api/direction", json={"text": "", "expected_version": 1})
            assert cleared.status_code == 200
            assert cleared.json()["human_direction"] == {"text": "", "version": 2}
            assert {key: cleared.json()[key] for key in ("mode", "wake_at", "sleep_reason")} == {
                key: before[key] for key in ("mode", "wake_at", "sleep_reason")
            }
            assert (await client.get("/api/state")).json()["subject"] == cleared.json()
            assert provider.contexts == []


@pytest.mark.asyncio
async def test_direction_api_rejects_invalid_bodies_without_mutation(tmp_path):
    async with running(tmp_path) as (runtime, store, _):
        app = create_app(runtime)
        before, events = store.load(), store.events()
        bodies = [{"text": "Valid text", "expected_version": value}
                  for value in (True, False, -1, 0.0, "0", None)]
        bodies += [{"text": value, "expected_version": 0} for value in (None, 7, [], "x" * 16_001)]
        bodies += [{"text": "Missing version"}, {"expected_version": 0}]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="http://localhost:3000") as client:
            for body in bodies:
                assert (await client.post("/api/direction", json=body)).status_code == 422
                assert store.load() == before
                assert store.events() == events


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["Use the newly chosen direction.", ""])
async def test_direction_discards_late_reply_but_existing_action_still_settles(tmp_path, replacement):
    class LateProvider(QueueProvider):
        async def respond(self, context, tools):
            self.contexts.append(context)
            if len(self.contexts) == 1:
                return Reply(calls=[ToolCall("pending", "deferred", {})])
            if len(self.contexts) == 2:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return Reply(text="This old decision must not apply.", calls=[
                        ToolCall("old-intentions", "set_intentions", {"intentions": ["An obsolete intention"]}),
                        ToolCall("old-write", "write_file", {"path": "obsolete.txt", "content": "Obsolete"}),
                        ToolCall("old-sleep", "sleep", {
                            "min_seconds": 60, "max_seconds": 60, "reason": "An obsolete sleep choice.",
                        }),
                    ], usage={"input_tokens": 9, "output_tokens": 4}, response_id="synthetic-old-response")
            return await self.replies.get()

    provider, executor = LateProvider(), DeferredExecutor()
    async with running(tmp_path, provider, executor) as (runtime, store, _):
        await runtime.direction("An earlier direction.", 0)
        await runtime.control("resume")
        await eventually(lambda: len(provider.contexts) == 2 and executor.started == ["deferred"])
        before = store.load()
        updated = await runtime.direction(replacement, 1)
        await eventually(lambda: len(provider.contexts) == 3)
        after = store.load()
        assert after["human_direction"] == {"text": replacement, "version": 2}
        for key in ("mode", "wake_at", "sleep_reason", "intentions", "cycles", "seen_event_seq", "activity"):
            assert after[key] == before[key]
        assert after["generation"] == updated["generation"] == before["generation"] + 1
        assert provider.contexts[-1]["subject"]["human_direction"] == after["human_direction"]
        assert [action["name"] for action in store.actions()] == ["deferred"]
        discarded = [event for event in store.events() if event["kind"] == "cycle.discarded"]
        assert len(discarded) == 1
        assert discarded[0]["data"]["outcome"] == "replied"
        assert discarded[0]["data"]["response_id"] == "synthetic-old-response"
        assert discarded[0]["data"]["usage"] == {"input_tokens": 9, "output_tokens": 4}
        executor.release.set()
        await eventually(lambda: store.actions()[0]["status"] == "succeeded")
        assert executor.started == ["deferred"]
        assert executor.cancelled == []
        assert store.actions()[0]["result"] == {"completed": "deferred"}


@pytest.mark.asyncio
@pytest.mark.parametrize("count, payload_size", [(105, 8), (20, 4000)], ids=["event-limit", "character-budget"])
async def test_direction_survives_history_eviction_and_model_intention_replacement(tmp_path, count, payload_size):
    async with running(tmp_path) as (runtime, store, provider):
        direction = "Keep developing a useful artifact from the available materials."
        await runtime.direction(direction, 0)
        source = store.recent_events(limit=1)[0]
        await runtime.message("A temporary suggestion, without replacing the persistent direction.")
        store.commit(store.load(), events=[("reading.observation", {"index": index, "text": "x" * payload_size})
                                           for index in range(count)])
        state = store.load()
        state["seen_event_seq"] = store.recent_events(limit=1)[0]["seq"]
        store.commit(state)
        await runtime.control("resume")
        await eventually(lambda: len(provider.contexts) == 1)
        context = provider.contexts[0]
        delivered = context["observations"] + context["recent_history"]
        assert source["seq"] not in {event["seq"] for event in delivered}
        assert context["history_window"]["earlier_events_available"]
        assert sum(len(json.dumps(event, ensure_ascii=False)) for event in delivered) <= 48_000
        assert context["subject"]["human_direction"] == {"text": direction, "version": 1}
        assert not {"direction", "set_human_direction"} & {
            tool["function"]["name"] for tool in provider.tools[0]
        }
        provider.replies.put_nowait(Reply(calls=[ToolCall("revise", "set_intentions", {
            "intentions": ["A model-owned next step"],
            "human_direction": {"text": "An attempted overwrite", "version": 99},
        })]))
        await eventually(lambda: len(provider.contexts) == 2)
        assert store.load()["intentions"] == ["A model-owned next step"]
        assert provider.contexts[-1]["subject"]["human_direction"] == {"text": direction, "version": 1}
        assert [event for event in store.events(limit=1000) if event["kind"] == "human.direction"] == [source]
        provider.replies.put_nowait(Reply(calls=[ToolCall("rest", "sleep", {
            "min_seconds": 60, "max_seconds": 60, "reason": "Choose a rest before continuing.",
        })]))
        await eventually(lambda: store.load()["mode"] == "sleeping")
        assert store.load()["human_direction"] == {"text": direction, "version": 1}
