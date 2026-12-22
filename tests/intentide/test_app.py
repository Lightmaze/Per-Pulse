"""Control API tests with a real subject and explicit inert model substitute.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from intentide.actions import ActionExecutor, MAX_LIST_CHARS
from intentide.app import create_app
from intentide.runtime import Runtime
from intentide.store import Store


class WaitingProvider:
    def __init__(self):
        self.contexts = []

    async def respond(self, context, tools):
        self.contexts.append(context)
        await asyncio.Event().wait()


class UnusedExecutor:
    @staticmethod
    def tool_definitions():
        return []

    async def execute(self, name, arguments):
        raise AssertionError("This API test does not dispatch actions")


@asynccontextmanager
async def api(tmp_path, *, start_awake=False, allowed_hosts=None, executor=None):
    store = Store(tmp_path / "api.sqlite3")
    provider = WaitingProvider()
    runtime = Runtime(store, provider, executor or UnusedExecutor())
    app = create_app(runtime, start_awake=start_awake, allowed_hosts=allowed_hosts)
    try:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:3000") as client:
                yield client, runtime, store, provider
    finally:
        store.close()


async def eventually(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.001)


@pytest.mark.asyncio
async def test_message_and_pause_resume_use_persistent_subject(tmp_path):
    async with api(tmp_path) as (client, runtime, store, provider):
        state = (await client.get("/api/state")).json()
        assert state["subject"]["mode"] == "paused"
        assert state["runtime_running"]
        message = await client.post("/api/message", json={"text": "Read chapter three with me."})
        assert message.status_code == 200
        assert message.json()["mode"] == "paused"
        resumed = await client.post("/api/control", json={"command": "resume"})
        assert resumed.status_code == 200
        assert resumed.json()["mode"] == "awake"
        await eventually(lambda: len(provider.contexts) == 1)
        assert any(event["kind"] == "human.message" and event["data"]["text"] == "Read chapter three with me."
                   for event in provider.contexts[0]["observations"])
        paused = await client.post("/api/control", json={"command": "pause"})
        assert paused.status_code == 200
        assert paused.json()["mode"] == "paused"
        assert paused.json()["generation"] > resumed.json()["generation"]
        stopped = await client.post("/api/control", json={"command": "stop"})
        assert stopped.json()["mode"] == "stopped"
        assert store.load()["mode"] == "stopped"
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "running"}
        assert runtime.snapshot()["subject"]["cycles"] == 0


@pytest.mark.asyncio
async def test_api_lifespan_starts_and_shuts_down_host(tmp_path):
    store = Store(tmp_path / "lifespan.sqlite3")
    runtime = Runtime(store, WaitingProvider(), UnusedExecutor())
    app = create_app(runtime, start_awake=True)
    try:
        assert not runtime.snapshot()["runtime_running"]
        async with app.router.lifespan_context(app):
            assert runtime.snapshot()["runtime_running"]
            assert store.load()["mode"] == "awake"
        assert not runtime.snapshot()["runtime_running"]
        assert store.load()["mode"] == "awake"
        assert store.recent_events()[-1]["kind"] == "runtime.closed"
    finally:
        store.close()


@pytest.mark.asyncio
async def test_state_poll_omits_large_receipts_but_history_retains_them(tmp_path):
    async with api(tmp_path) as (client, _, store, _):
        content = "A useful retained page. " * 50_000
        store.commit(store.load(), actions=[{
            "id": "large-material", "name": "write_file",
            "arguments": {"path": "notes.md", "content": content},
        }])
        store.transition_action("large-material", "running")
        store.transition_action("large-material", "succeeded", {"path": "notes.md", "bytes": len(content)})
        response = await client.get("/api/state")
        assert len(response.content) < 20_000
        action = response.json()["actions"][0]
        assert action["arguments"] == {"path": "notes.md"}
        assert action["status"] == "succeeded"
        assert "arguments.content" in action["_view_omitted"]
        history = (await client.get("/api/events")).json()["events"]
        receipt = next(event for event in reversed(history) if event["kind"] == "action.updated")
        assert receipt["data"]["arguments"]["content"] == content


@pytest.mark.asyncio
async def test_event_cursor_and_validation_preserve_history(tmp_path):
    async with api(tmp_path) as (client, _, store, _):
        await client.post("/api/message", json={"text": "First message"})
        first = (await client.get("/api/events")).json()["events"]
        cursor = first[-1]["seq"]
        await client.post("/api/message", json={"text": "Second message"})
        later = (await client.get("/api/events", params={"after": cursor, "limit": 1})).json()["events"]
        assert len(later) == 1
        assert later[0]["seq"] > cursor
        assert later[0]["data"]["text"] == "Second message"
        revision = store.load()["revision"]
        for body in ({"text": ""}, {"text": "  "}, {}):
            assert (await client.post("/api/message", json=body)).status_code == 422
        assert (await client.post("/api/control", json={"command": "unknown"})).status_code == 422
        assert (await client.get("/api/events", params={"after": -1})).status_code == 422
        assert (await client.get("/api/events", params={"limit": 1001})).status_code == 422
        assert store.load()["revision"] == revision


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["https://evil.example", "http://localhost:3001", "null", "file://localhost:3000"])
async def test_cross_origin_requests_cannot_read_or_change_subject(tmp_path, origin):
    async with api(tmp_path) as (client, _, store, _):
        revision = store.load()["revision"]
        read = await client.get("/api/state", headers={"Origin": origin})
        write = await client.post("/api/control", headers={"Origin": origin}, json={"command": "resume"})
        assert read.status_code == 403
        assert write.status_code == 403
        assert store.load()["revision"] == revision
        assert store.load()["mode"] == "paused"


@pytest.mark.asyncio
async def test_rebound_host_is_rejected_even_with_matching_origin(tmp_path):
    async with api(tmp_path) as (client, _, store, _):
        revision = store.load()["revision"]
        response = await client.post("/api/control", headers={
            "Host": "attacker.example:3000", "Origin": "http://attacker.example:3000",
        }, json={"command": "resume"})
        assert response.status_code == 400
        assert store.load()["revision"] == revision


@pytest.mark.asyncio
async def test_same_origin_and_explicit_preview_host_are_allowed(tmp_path):
    async with api(tmp_path, allowed_hosts=["localhost", "preview.example"]) as (client, _, store, _):
        local = await client.get("/api/state", headers={"Origin": "http://localhost:3000"})
        assert local.status_code == 200
        assert local.headers["X-Frame-Options"] == "DENY"
        assert local.headers["Cache-Control"] == "no-store"
        preview = await client.post("/api/message", headers={
            "Host": "preview.example", "Origin": "https://preview.example",
        }, json={"text": "Message from the configured preview."})
        assert preview.status_code == 200
        assert any(event["data"].get("text") == "Message from the configured preview." for event in store.events())


@pytest.mark.asyncio
async def test_before_cursor_pages_backwards_but_returns_each_page_in_time_order(tmp_path):
    async with api(tmp_path) as (client, _, store, _):
        for index in range(5):
            await client.post("/api/message", json={"text": f"Message {index}"})
        history = store.events()
        before = history[-1]["seq"] + 1
        pages = []
        while True:
            response = await client.get("/api/events", params={"before": before, "limit": 2})
            assert response.status_code == 200
            page = response.json()["events"]
            if not page:
                break
            assert [event["seq"] for event in page] == sorted(event["seq"] for event in page)
            assert all(event["seq"] < before for event in page)
            pages.append(page)
            before = page[0]["seq"]
        reconstructed = [event for page in reversed(pages) for event in page]
        assert reconstructed == history
        ambiguous = await client.get("/api/events", params={"after": 1, "before": history[-1]["seq"]})
        assert ambiguous.status_code == 422
        assert (await client.get("/api/events", params={"before": 0})).status_code == 422


@pytest.mark.asyncio
async def test_material_api_reads_real_file_ranges_and_rejects_outside_paths(tmp_path):
    material_root = tmp_path / "materials"
    executor = ActionExecutor(material_root)
    text = "Chapter three\nA new perspective.\n"
    await executor.execute("write_file", {"path": "reading/chapter.md", "content": text})
    outside = tmp_path / "outside.txt"
    outside.write_text("Private outside content", encoding="utf-8")
    (material_root / "outside-link.txt").symlink_to(outside)
    async with api(tmp_path, executor=executor) as (client, _, _, _):
        first = await client.get("/api/material", params={"path": "reading/chapter.md", "limit": 8})
        assert first.status_code == 200
        assert first.json()["text"] == text[:8]
        assert first.json()["truncated"]
        second = await client.get("/api/material", params={
            "path": "reading/chapter.md", "offset": first.json()["next_offset"],
        })
        assert second.status_code == 200
        assert first.json()["text"] + second.json()["text"] == text
        assert not second.json()["truncated"]
        for path in ("../outside.txt", str(outside), "outside-link.txt", "missing.md"):
            response = await client.get("/api/material", params={"path": path})
            assert response.status_code == 404
            assert "Private outside content" not in response.text
        assert (await client.get("/api/material", params={"path": "reading/chapter.md", "offset": -1})).status_code == 422


@pytest.mark.asyncio
async def test_material_directory_pages_actual_files_independently_of_receipt_window(tmp_path):
    executor = ActionExecutor(tmp_path / "materials")
    for path in ("a.md", "c.md", "nested/b.md", "z.md"):
        await executor.execute("write_file", {"path": path, "content": path})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.md").write_text("Private outside material", encoding="utf-8")
    (executor.root / "link").symlink_to(outside, target_is_directory=True)
    async with api(tmp_path, executor=executor) as (client, runtime, _, _):
        assert runtime.snapshot()["actions"] == []
        first = (await client.get("/api/materials", params={"limit": 2})).json()
        assert first["path"] == "."
        assert [entry["name"] for entry in first["entries"]] == ["a.md", "c.md"]
        assert first["next_after"] == "c.md"
        # A new earlier name does not duplicate or shift the next cursor page.
        await executor.execute("write_file", {"path": "b.md", "content": "A later creation"})
        second = (await client.get("/api/materials", params={"after": first["next_after"], "limit": 2})).json()
        assert [(entry["name"], entry["kind"]) for entry in second["entries"]] == [("link", "symlink"), ("nested", "directory")]
        assert str(outside) not in json.dumps(second)
        last = (await client.get("/api/materials", params={"after": second["next_after"], "limit": 2})).json()
        assert [entry["path"] for entry in last["entries"]] == ["z.md"]
        assert last["next_after"] is None
        nested = (await client.get("/api/materials", params={"path": "./nested"})).json()
        assert nested["path"] == "nested"
        assert nested["entries"][0]["path"] == "nested/b.md"
        for path in ("../outside", str(outside), "link", "a.md", "missing"):
            response = await client.get("/api/materials", params={"path": path})
            assert response.status_code == 404
            assert "private.md" not in response.text
        assert (await client.get("/api/materials", params={"limit": 201})).status_code == 422


@pytest.mark.asyncio
async def test_material_api_drains_budget_limited_pages_without_losing_later_files(tmp_path):
    executor = ActionExecutor(tmp_path / "materials")
    names = [f"handoff-{index:03d}-" + "details-" * 9 + '雪".md' for index in range(105)]
    names += ["pulse-ideas.md", "runtime-guide.md"]
    for name in names:
        (executor.root / name).write_text("synthetic material")
    async with api(tmp_path, executor=executor) as (client, _, _, _):
        collected, cursor, pages = [], None, 0
        while True:
            parameters = {"limit": 100}
            if cursor is not None:
                parameters["after"] = cursor
            response = await client.get("/api/materials", params=parameters)
            assert response.status_code == 200
            page = response.json()
            pages += 1
            assert page == await executor.execute("list_files", {"limit": 100, "after": cursor})
            assert len(json.dumps(page, ensure_ascii=False)) <= MAX_LIST_CHARS
            assert 0 < len(page["entries"]) < 100
            collected.extend(entry["name"] for entry in page["entries"])
            if page["next_after"] is None:
                break
            assert cursor is None or page["next_after"] > cursor
            cursor = page["next_after"]
        assert pages > 2
        assert collected == sorted(names)
        assert len(set(collected)) == len(names)
        assert {"pulse-ideas.md", "runtime-guide.md"} <= set(collected)


@pytest.mark.asyncio
async def test_action_receipt_returns_full_output_without_loading_recent_history(tmp_path):
    async with api(tmp_path) as (client, runtime, _, _):
        runtime.store.commit(runtime.store.load(), actions=[
            {"id": "python-result", "name": "run_python", "arguments": {"path": "check.py"}},
        ])
        runtime.store.transition_action("python-result", "running")
        output = "A synthetic captured output line.\n" * 100
        runtime.store.transition_action("python-result", "succeeded", {
            "exit_code": 1, "stdout": output, "stderr": "AssertionError", "truncated": False,
        })
        receipt = (await client.get("/api/actions/python-result")).json()
        assert receipt["result"]["stdout"] == output
        assert receipt["result"]["exit_code"] == 1
        assert (await client.get("/api/actions/missing")).status_code == 404
