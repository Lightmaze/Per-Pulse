"""Persistence is exercised across connections and rollback boundaries."""
import json
import sqlite3

import pytest

from intentide.store import ConflictError, Store
from intentide.domain import initial_state


def action(identity="a"):
    return {"id": identity, "name": "write_file", "arguments": {"path": "note.txt", "text": "hello"}}


def test_optimistic_transaction_prevents_stale_decision_after_pause(tmp_path):
    first, second = Store(tmp_path / "life.db"), Store(tmp_path / "life.db")
    try:
        stale = first.load()
        current = second.load()
        current.update(mode="stopped", generation=1)
        saved = second.commit(current, events=[("user.stopped", {})])
        assert saved["revision"] == 1
        stale["mode"] = "awake"
        with pytest.raises(ConflictError):
            first.commit(stale, events=[("cycle.completed", {})], actions=[action()])
        assert first.load() == saved
        assert first.actions() == []
        assert [entry["kind"] for entry in first.events()] == ["user.stopped"]
    finally:
        first.close()
        second.close()


def test_action_insert_failure_rolls_back_state_and_events(tmp_path):
    store = Store(tmp_path / "life.db")
    try:
        original = store.load()
        candidate = {**original, "cycles": 1}
        with pytest.raises(sqlite3.IntegrityError):
            store.commit(candidate, events=[("cycle.completed", {"thought": "x"})],
                         actions=[action(), action()])
        assert store.load() == original
        assert store.events() == []
        assert store.actions() == []
        assert store.recent_event_views() == []
        assert store.action_views() == []
    finally:
        store.close()


def test_non_json_event_rolls_back_prior_event_and_state(tmp_path):
    store = Store(tmp_path / "life.db")
    try:
        original = store.load()
        with pytest.raises(ValueError):
            store.commit(original, events=[("valid", {}), ("invalid", {"x": float("nan")})])
        assert store.load() == original
        assert store.events() == []
    finally:
        store.close()


def test_action_receipts_are_atomic_deduplicated_and_terminal(tmp_path):
    store = Store(tmp_path / "life.db")
    try:
        prepared = store.commit(store.load(), actions=[action()])
        started = store.transition_action("a", "running")
        assert started["status"] == "running"
        assert store.load()["revision"] == prepared["revision"] + 1
        # A concurrent model decision cannot erase the action result.
        stale = store.load()
        receipt = store.transition_action("a", "succeeded", {"path": "note.txt", "bytes": 5})
        revision = store.load()["revision"]
        assert store.events()[-1]["data"] == receipt
        assert store.transition_action("a", "succeeded", {"wrong": "duplicate"}) == receipt
        assert store.load()["revision"] == revision
        assert len(store.events()) == 2
        with pytest.raises(ValueError, match="terminal"):
            store.transition_action("a", "cancelled")
        with pytest.raises(ConflictError):
            store.commit(stale)
        assert store.actions(["succeeded"]) == [receipt]
        assert store.actions([]) == []
    finally:
        store.close()


def test_recovery_retains_prepared_and_never_replays_unknown(tmp_path):
    path = tmp_path / "life.db"
    store = Store(path)
    store.commit(store.load(), actions=[action("ready"), action("inflight"), action("done")])
    store.transition_action("inflight", "running")
    store.transition_action("done", "running")
    store.transition_action("done", "succeeded", {"bytes": 5})
    before = store.load()["revision"]
    store.close()
    recovered = Store(path)
    try:
        result = recovered.recover_actions()
        assert [item["id"] for item in result] == ["inflight"]
        assert result[0]["status"] == "outcome_unknown"
        assert recovered.load()["revision"] == before + 1
        assert {item["id"]: item["status"] for item in recovered.actions()} == {
            "ready": "prepared", "inflight": "outcome_unknown", "done": "succeeded",
        }
        assert recovered.recover_actions() == []
        assert recovered.load()["revision"] == before + 1
        assert {item["id"]: item["status"] for item in recovered.action_views()} == {
            "ready": "prepared", "inflight": "outcome_unknown", "done": "succeeded",
        }
        assert recovered.recent_event_views()[-1]["data"]["result"]["error"] == "process_interrupted"
        with pytest.raises(ValueError, match="terminal"):
            recovered.transition_action("inflight", "running")
    finally:
        recovered.close()


def test_events_paginate_and_recent_window_is_chronological(tmp_path):
    store = Store(tmp_path / "life.db")
    try:
        store.commit(store.load(), events=[("observation", {"n": n}) for n in range(7)])
        first = store.events(limit=3)
        second = store.events(after=first[-1]["seq"], limit=3)
        assert [e["data"]["n"] for e in first + second] == list(range(6))
        assert [e["data"]["n"] for e in store.recent_events(limit=3)] == [4, 5, 6]
        assert all(isinstance(e["created_at"], float) for e in store.events())
    finally:
        store.close()


def test_display_receipts_omit_large_bodies_and_keep_full_source(tmp_path):
    store = Store(tmp_path / "life.db")
    body = "Original source body. " * 50_000
    arguments = {"path": "notes/source.txt", "url": "https://example.com/source",
                 "label": "Read source", "seconds": 3, "content": body}
    result = {"path": "notes/source.txt", "status": 200, "bytes": len(body),
              "content_type": "text/plain", "text": body}
    try:
        store.commit(store.load(), actions=[{"id": "large", "name": "write_file", "arguments": arguments}])
        prepared = store.action_views()[0]
        assert prepared["arguments"] == {key: value for key, value in arguments.items() if key != "content"}
        assert prepared["result"] is None
        store.transition_action("large", "running")
        store.transition_action("large", "succeeded", result)
        view = store.action_views()[0]
        assert view["status"] == "succeeded"
        assert view["result"] == {key: value for key, value in result.items() if key != "text"}
        assert set(view["_view_omitted"]) == {"arguments.content", "result.text"}
        assert store.recent_event_views()[-1]["data"] == view
        assert len(json.dumps(store.action_views() + store.recent_event_views())) < 5000
        assert store.actions()[0]["arguments"] == arguments
        assert store.actions()[0]["result"] == result
        assert store.events()[-1]["data"] == store.actions()[0]
    finally:
        store.close()


def test_action_display_window_keeps_older_active_receipts(tmp_path):
    store = Store(tmp_path / "life.db")
    try:
        # Shared timestamps also exercise stable ordering within a commit.
        store.commit(store.load(), actions=[action(identity) for identity in
                                            ("prepared", "running", "old", "recent-1", "recent-2", "newest")])
        store.transition_action("running", "running")
        for identity in ("old", "recent-1", "recent-2"):
            store.transition_action(identity, "cancelled", {"reason": "Finished elsewhere"})
        assert [item["id"] for item in store.action_views(limit=3)] == [
            "prepared", "running", "recent-1", "recent-2", "newest",
        ]
        store.transition_action("running", "failed", {"error": "Timed out"})
        assert [item["id"] for item in store.action_views(limit=3)] == [
            "prepared", "recent-1", "recent-2", "newest",
        ]
        assert store.action_views()[1]["result"] == {"error": "Timed out"}
    finally:
        store.close()


def test_event_display_window_bounds_large_payloads_without_erasing_history(tmp_path):
    store = Store(tmp_path / "life.db")
    text = "A long account of what happened. " * 10_000
    try:
        store.commit(store.load(), events=[
            ("older", {}), ("human.message", {"text": text}),
            ("cycle.completed", {"text": text, "cycle": 4}),
            ("observation", {"details": {"large": text}, "values": tuple(range(1000))}),
        ])
        views = store.recent_event_views(limit=3)
        assert [item["seq"] for item in views] == [2, 3, 4]
        for item in views[:2]:
            assert item["data"]["text"].startswith(text[:100])
            assert "Excerpt; full content is retained in history" in item["data"]["text"]
            assert item["data"]["_view_truncated"] is True
        assert len(json.dumps(views)) < 40_000
        assert store.events()[1]["data"]["text"] == text
        assert store.events()[2]["data"]["text"] == text
        assert store.events()[3]["data"]["values"] == list(range(1000))
    finally:
        store.close()


def test_polling_views_never_read_original_receipt_bodies(tmp_path):
    store = Store(tmp_path / "life.db")
    try:
        store.commit(store.load(), actions=[action()], events=[("human.message", {"text": "Hello"})])
        store.transition_action("a", "running")
        store.transition_action("a", "succeeded", {"text": "Full original response"})

        def deny_original_bodies(operation, table, column, _database, _trigger):
            if operation == sqlite3.SQLITE_READ and (
                (table == "events" and column == "data") or
                (table == "actions" and column in {"arguments", "result"})
            ):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        store._conn.set_authorizer(deny_original_bodies)
        assert store.action_views()[0]["status"] == "succeeded"
        assert len(store.recent_event_views()) == 3
        assert store.has_event_after("human.message", 0)
        assert not store.has_event_after("human.message", 1)
        # The restriction is active, so a fallback to original rows would fail.
        with pytest.raises(sqlite3.DatabaseError):
            store.actions()
        with pytest.raises(sqlite3.DatabaseError):
            store.events()
    finally:
        store._conn.set_authorizer(None)
        store.close()


def test_pending_event_check_reaches_beyond_a_display_window(tmp_path):
    store = Store(tmp_path / "life.db")
    try:
        store.commit(store.load(), events=[("observation", {"n": n}) for n in range(150)] + [
            ("human.message", {"text": "A message behind the observation backlog."}),
        ])
        assert store.has_event_after("human.message", 1)
        assert store.has_event_after("human.message", 150)
        assert not store.has_event_after("human.message", 151)
        assert not store.has_event_after("absent", 0)
    finally:
        store.close()


def test_projection_failure_rolls_back_action_transition_and_event(tmp_path):
    store = Store(tmp_path / "life.db")
    try:
        original = store.commit(store.load(), actions=[action()])
        before = store.action_views()
        store._conn.executescript("""
            CREATE TRIGGER reject_event_view BEFORE INSERT ON event_read_models
            BEGIN SELECT RAISE(ABORT, 'projection failed'); END;
        """)
        with pytest.raises(sqlite3.IntegrityError, match="projection failed"):
            store.transition_action("a", "running")
        assert store.load() == original
        assert store.actions()[0]["status"] == "prepared"
        assert store.action_views() == before
        assert store.events() == store.recent_event_views() == []
    finally:
        store.close()


def test_legacy_database_migrates_compact_views_without_changing_facts(tmp_path):
    path = tmp_path / "legacy.db"
    state = initial_state()
    state["revision"] = 14
    text = "Original legacy body. " * 50_000
    record = {"id": "legacy", "name": "fetch_url", "arguments": {"url": "https://example.com"},
              "status": "succeeded", "created_at": 12.0, "updated_at": 13.0,
              "result": {"status": 200, "text": text}}
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE subject (singleton INTEGER PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
                                 data TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE TABLE actions (id TEXT PRIMARY KEY, name TEXT NOT NULL, arguments TEXT NOT NULL,
                                  status TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
                                  result TEXT);
        """)
        connection.execute("INSERT INTO subject VALUES (1, ?)", (json.dumps(state),))
        connection.execute("INSERT INTO actions VALUES (?, ?, ?, ?, ?, ?, ?)", (
            record["id"], record["name"], json.dumps(record["arguments"]), record["status"],
            record["created_at"], record["updated_at"], json.dumps(record["result"]),
        ))
        connection.execute("INSERT INTO events(kind, data, created_at) VALUES (?, ?, ?)",
                           ("action.updated", json.dumps(record), 13.0))
    for _ in range(2):
        store = Store(path)
        try:
            assert store.load() == state
            assert store.actions() == [{**record, "execution": None, "due_at": None}]
            assert store.events() == [{"seq": 1, "kind": "action.updated", "data": record, "created_at": 13.0}]
            view = store.action_views()[0]
            assert view["result"] == {"status": 200}
            assert store.recent_event_views()[0]["data"] == view
            assert len(store.action_views()) == len(store.recent_event_views()) == 1
        finally:
            store.close()


def test_older_event_cursor_preserves_complete_history_while_new_events_arrive(tmp_path):
    store = Store(tmp_path / "life.db")
    try:
        store.commit(store.load(), events=[("observation", {"n": n}) for n in range(11)])
        history = store.recent_events(limit=3)
        assert [item["data"]["n"] for item in history] == [8, 9, 10]
        # New events must not shift an already-open backward history cursor.
        store.commit(store.load(), events=[("observation", {"n": n}) for n in (11, 12)])
        before = history[0]["seq"]
        while page := store.events_before(before, limit=3):
            assert len(page) <= 3
            assert [item["seq"] for item in page] == sorted(item["seq"] for item in page)
            assert all(item["seq"] < before for item in page)
            history = page + history
            before = page[0]["seq"]
        assert [item["data"]["n"] for item in history] == list(range(11))
        assert len({item["seq"] for item in history}) == len(history)
        assert store.events_before(history[0]["seq"]) == []
        assert [item["data"]["n"] for item in store.events(after=history[-1]["seq"])] == [11, 12]
    finally:
        store.close()


def test_execution_identity_survives_unknown_outcome_and_cleanup_is_indexed(tmp_path):
    path = tmp_path / "life.db"
    execution = {
        "backend": "docker-runsc", "version": 1, "owner": "synthetic-owner",
        "name": "intentide-python-synthetic", "image_ref": "python@sha256:" + "a" * 64,
        "image_id": "sha256:" + "b" * 64, "container_id": None,
        "input_sha256": {"test.py": "c" * 64}, "phase": "intent", "cleanup_pending": True,
    }
    store = Store(path)
    store.commit(store.load(), actions=[action("python"), action("ordinary")])
    store.transition_action("python", "running")
    store.record_execution("python", execution)
    execution = {**execution, "container_id": "d" * 64, "phase": "created",
                 "partial_result": {"stdout": "Retained before host interruption", "exit_code": None}}
    store.record_execution("python", execution)
    store.recover_actions()
    store.close()
    reopened = Store(path)
    try:
        receipt = reopened.action("python")
        assert receipt["status"] == "outcome_unknown"
        assert receipt["result"]["stdout"] == "Retained before host interruption"
        assert receipt["result"]["exit_code"] is None
        assert receipt["execution"] == execution
        assert reopened.action("missing") is None
        assert reopened.pending_execution_cleanup(limit=1) == [receipt]
        assert reopened.pending_execution_cleanup(after="python", limit=1) == []
        plan = reopened._conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM actions WHERE cleanup_pending = 1 AND id > ? ORDER BY id LIMIT ?",
            ("", 100),
        ).fetchall()
        assert any("actions_cleanup_pending" in row["detail"] for row in plan)
        for key, value in (("container_id", "e" * 64), ("owner", "another-owner"),
                           ("input_sha256", {"test.py": "f" * 64})):
            with pytest.raises(ValueError, match="cannot change"):
                reopened.record_execution("python", {**execution, key: value})
        result_before_cleanup = receipt["result"]
        cleaned = {**execution, "phase": "cleaned", "cleanup_pending": False}
        reopened.record_execution("python", cleaned)
        assert reopened.pending_execution_cleanup() == []
        assert reopened.action("python")["result"] == result_before_cleanup
        assert reopened.action("python")["execution"] == cleaned
        assert reopened.action_views()[0]["execution"] == cleaned
        with pytest.raises(ValueError, match="cannot start again"):
            reopened.record_execution("python", execution)
    finally:
        reopened.close()


def test_migration_reopens_only_old_unconfirmed_create_cleanup_and_preserves_outcome(tmp_path):
    path = tmp_path / "life.db"
    base = {
        "backend": "docker-runsc", "version": 1, "owner": "synthetic-owner",
        "name": "intentide-python-synthetic", "image_ref": "python@sha256:" + "a" * 64,
        "image_id": "sha256:" + "b" * 64, "container_id": None,
        "input_sha256": {"test.py": "c" * 64}, "phase": "cleaned", "cleanup_pending": False,
    }
    variants = {"legacy": {}, "known-id": {"container_id": "d" * 64},
                "explicit-rejection": {"create_rejected": True},
                "current-protocol": {"version": 2, "create_rejected": True}}
    store = Store(path)
    for identity, changes in variants.items():
        store.commit(store.load(), actions=[{**action(identity), "name": "run_python"}])
        store.transition_action(identity, "running")
        store.record_execution(identity, {**base, **changes})
        store.transition_action(identity, "outcome_unknown", {"reason": "Original interrupted request"})
    original = {item["id"]: item for item in store.actions()}
    original_events = store.events(limit=100)
    revision = store.load()["revision"]
    # Model a database written before this migration existed.
    store._conn.execute("PRAGMA user_version = 0")
    store.close()
    for _ in range(2):
        reopened = Store(path)
        try:
            assert [item["id"] for item in reopened.pending_execution_cleanup()] == ["legacy"]
            for identity in variants:
                current = reopened.action(identity)
                assert current["status"] == original[identity]["status"]
                assert current["result"] == original[identity]["result"]
                if identity != "legacy":
                    assert current == original[identity]
            assert reopened.action("legacy")["execution"]["phase"] == "cleanup_unknown"
            assert reopened.events(limit=len(original_events)) == original_events
            assert reopened.load()["revision"] == revision + 1
            assert len(reopened.events(limit=100)) == len(original_events) + 1
            assert next(item for item in reopened.action_views() if item["id"] == "legacy")["execution"]["cleanup_pending"]
        finally:
            reopened.close()
