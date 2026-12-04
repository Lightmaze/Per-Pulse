"""One transactional source of truth for Intentide state and action receipts.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import math
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Iterator

from .domain import ACTION_STATUSES, MAX_HUMAN_DIRECTION_CHARS, MODES, TERMINAL_ACTION_STATUSES, initial_state


class ConflictError(RuntimeError):
    """The subject changed after the caller read its state."""


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be nonempty text")
    return value


_EXCERPT = "… [Excerpt; full content is retained in history.]"


def _compact(value: Any, remaining: list[int] | None = None, depth: int = 0) -> Any:
    """Bound a display value without decoding its full form on every UI poll."""
    if remaining is None:
        remaining = [6000]
    if remaining[0] <= 0 or depth >= 5:
        return _EXCERPT
    remaining[0] -= 8
    if isinstance(value, str):
        limit = min(1600, max(remaining[0], 0))
        remaining[0] -= min(len(value), limit)
        return value if len(value) <= limit else value[:limit] + _EXCERPT
    if isinstance(value, dict):
        result = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 32 or remaining[0] <= 0:
                result["_view_truncated"] = True
                break
            # JSON permits numeric, boolean and null object keys too.
            display_key = (key if isinstance(key, str) else json.dumps(key))[:160]
            remaining[0] -= len(display_key)
            result[display_key] = _compact(item, remaining, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        result = []
        for index, item in enumerate(value):
            if index >= 32 or remaining[0] <= 0:
                result.append(_EXCERPT)
                break
            result.append(_compact(item, remaining, depth + 1))
        return result
    return value


def _action_view(record: dict[str, Any]) -> dict[str, Any]:
    view = {key: record[key] for key in ("id", "name", "status", "created_at", "updated_at")}
    if record.get("due_at") is not None:
        view["due_at"] = record["due_at"]
    omitted = []
    for field in ("arguments", "result"):
        data = record[field]
        if isinstance(data, dict):
            # File bodies and fetched pages belong to the retained receipt, not
            # the continuously refreshed activity list.
            omitted.extend(f"{field}.{key}" for key in data if key in {"content", "text", "body", "html"})
            data = {key: item for key, item in data.items() if key not in {"content", "text", "body", "html"}}
        view[field] = _compact(data)
    if omitted:
        view["_view_omitted"] = omitted
    if record.get("execution") is not None:
        view["execution"] = _compact(record["execution"])
    return view


def _event_view_data(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    if kind == "action.updated" and all(key in data for key in (
        "id", "name", "status", "created_at", "updated_at", "arguments", "result",
    )):
        return _action_view(data)
    if kind in {"human.message", "cycle.completed"} and isinstance(data.get("text"), str):
        view = _compact({key: item for key, item in data.items() if key != "text"})
        message = data["text"]
        view["text"] = message if len(message) <= 16_000 else message[:16_000] + _EXCERPT
        if len(message) > 16_000:
            view["_view_truncated"] = True
        return view
    return _compact(data)


class Store:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=10)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS subject (
                singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                data TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS actions (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                arguments TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN (
                    'prepared', 'running', 'succeeded', 'failed', 'cancelled', 'outcome_unknown'
                )),
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                result TEXT,
                due_at REAL,
                execution TEXT,
                cleanup_pending INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS actions_status ON actions(status);
            CREATE TABLE IF NOT EXISTS event_read_models (
                seq INTEGER PRIMARY KEY,
                kind TEXT NOT NULL,
                data TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS action_read_models (
                action_id TEXT PRIMARY KEY,
                position INTEGER NOT NULL,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS action_read_models_status ON action_read_models(status);
            CREATE INDEX IF NOT EXISTS action_read_models_recent ON action_read_models(created_at, position);
        """)
        # Upgrade the same source of truth; old receipts retain their values.
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(actions)")}
        if "execution" not in columns:
            self._conn.execute("ALTER TABLE actions ADD COLUMN execution TEXT")
        if "cleanup_pending" not in columns:
            self._conn.execute("ALTER TABLE actions ADD COLUMN cleanup_pending INTEGER NOT NULL DEFAULT 0")
        if "due_at" not in columns:
            self._conn.execute("ALTER TABLE actions ADD COLUMN due_at REAL")
        self._conn.execute("CREATE INDEX IF NOT EXISTS actions_cleanup_pending "
                           "ON actions(id) WHERE cleanup_pending = 1")
        self._conn.execute("INSERT OR IGNORE INTO subject(singleton, data) VALUES (1, ?)",
                           (_encode(initial_state()),))
        self._backfill_read_models()
        self._repair_unacknowledged_creates()

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def _load(self) -> dict[str, Any]:
        state = json.loads(self._conn.execute("SELECT data FROM subject WHERE singleton = 1").fetchone()[0])
        # Older subjects have no human direction. Reading them does not create
        # a new instruction or rewrite their existing history.
        state.setdefault("human_direction", {"text": "", "version": 0})
        return state

    def load(self) -> dict[str, Any]:
        with self._lock:
            return self._load()

    def set_human_direction(self, text: str, expected_version: int) -> dict[str, Any]:
        """Replace human-owned direction and invalidate older model decisions."""
        if not isinstance(text, str) or len(text) > MAX_HUMAN_DIRECTION_CHARS:
            raise ValueError(f"Human direction must be text of at most {MAX_HUMAN_DIRECTION_CHARS} characters")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("Expected direction version must be a nonnegative integer")
        with self._transaction():
            state = self._load()
            version = state["human_direction"]["version"]
            if expected_version != version:
                raise ConflictError(f"Expected direction version {expected_version}; current version is {version}")
            direction = {"text": text, "version": version + 1}
            state["human_direction"] = direction
            state["generation"] += 1
            state["revision"] += 1
            self._save(state)
            self._event("human.direction", direction, time.time())
            return state

    def _save(self, state: dict[str, Any]) -> None:
        self._conn.execute("UPDATE subject SET data = ? WHERE singleton = 1", (_encode(state),))

    def _event(self, kind: str, data: dict[str, Any], now: float) -> None:
        _text(kind, "event kind")
        if not isinstance(data, dict):
            raise ValueError("event data must be an object")
        cursor = self._conn.execute("INSERT INTO events(kind, data, created_at) VALUES (?, ?, ?)",
                                    (kind, _encode(data), now))
        self._event_read_model(cursor.lastrowid, kind, data, now)

    def _event_read_model(self, seq: int, kind: str, data: dict, now: float) -> None:
        self._conn.execute("INSERT INTO event_read_models(seq, kind, data, created_at) VALUES (?, ?, ?, ?)",
                           (seq, kind, _encode(_event_view_data(kind, data)), now))

    def _action_read_model(self, record: dict, position: int) -> None:
        self._conn.execute(
            "INSERT INTO action_read_models(action_id, position, status, created_at, data) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(action_id) DO UPDATE SET status = excluded.status, data = excluded.data",
            (record["id"], position, record["status"], record["created_at"], _encode(_action_view(record))),
        )

    def _backfill_read_models(self) -> None:
        """Upgrade existing databases atomically, reading old bodies in small batches."""
        with self._transaction():
            after = 0
            while rows := self._conn.execute(
                "SELECT e.* FROM events e LEFT JOIN event_read_models v ON v.seq = e.seq "
                "WHERE e.seq > ? AND v.seq IS NULL ORDER BY e.seq LIMIT 16", (after,),
            ).fetchall():
                for row in rows:
                    self._event_read_model(row["seq"], row["kind"], json.loads(row["data"]), row["created_at"])
                after = rows[-1]["seq"]
            after = 0
            while rows := self._conn.execute(
                "SELECT a.rowid AS position, a.* FROM actions a "
                "LEFT JOIN action_read_models v ON v.action_id = a.id "
                "WHERE a.rowid > ? AND v.action_id IS NULL ORDER BY a.rowid LIMIT 16", (after,),
            ).fetchall():
                for row in rows:
                    self._action_read_model(self._action_record(row), row["position"])
                after = rows[-1]["position"]

    def _repair_unacknowledged_creates(self) -> None:
        """Reopen version-one cleanup claims made without a create identity.

        This one-time migration changes cleanup eligibility only. The original
        action outcome and historical receipt remain intact.
        """
        with self._transaction():
            if self._conn.execute("PRAGMA user_version").fetchone()[0] >= 1:
                return
            after, repaired = 0, False
            now = time.time()
            while rows := self._conn.execute(
                "SELECT rowid AS position, id, execution FROM actions WHERE rowid > ? "
                "AND name = 'run_python' AND execution IS NOT NULL AND cleanup_pending = 0 "
                "ORDER BY rowid LIMIT 100", (after,),
            ).fetchall():
                for row in rows:
                    execution = json.loads(row["execution"])
                    if (execution.get("backend") != "docker-runsc" or execution.get("version") != 1
                            or execution.get("phase") != "cleaned" or execution.get("container_id") is not None
                            or execution.get("create_rejected") is True):
                        continue
                    execution.update(phase="cleanup_unknown", cleanup_pending=True)
                    self._conn.execute(
                        "UPDATE actions SET execution = ?, cleanup_pending = 1, updated_at = ? WHERE id = ?",
                        (_encode(execution), now, row["id"]),
                    )
                    self._action_read_model(self.action(row["id"]), row["position"])
                    self._event("action.execution", {
                        "id": row["id"], "execution": execution,
                        "reason": "An older cleanup record had no confirmed create identity; retain the name for later reconciliation.",
                    }, now)
                    repaired = True
                after = rows[-1]["position"]
            if repaired:
                state = self._load()
                state["revision"] += 1
                self._save(state)
            self._conn.execute("PRAGMA user_version = 1")

    def commit(self, state: dict[str, Any], *, events: list[tuple[str, dict]] | None = None,
               actions: list[dict] | None = None, stop_actions: bool = False) -> dict[str, Any]:
        """Commit one decision and its pending effects, or commit none of it."""
        if not isinstance(state, dict) or type(state.get("revision")) is not int:
            raise ValueError("state revision must be an integer")
        if type(state.get("generation")) is not int or state["generation"] < 0:
            raise ValueError("state generation must be a nonnegative integer")
        if state.get("mode") not in MODES:
            raise ValueError("unknown subject mode")
        if stop_actions and state["mode"] != "stopped":
            raise ValueError("stopping actions requires a stopped subject")
        candidate = json.loads(_encode(state))
        now = time.time()
        with self._transaction():
            current = self._load()
            if candidate["revision"] != current["revision"]:
                raise ConflictError(f"expected revision {candidate['revision']}, current {current['revision']}")
            candidate.setdefault("human_direction", current["human_direction"])
            if candidate["human_direction"] != current["human_direction"]:
                raise ValueError("Use the human direction operation to change persistent direction")
            candidate["revision"] = current["revision"] + 1
            self._save(candidate)
            for kind, data in events or []:
                self._event(kind, data, now)
            for action in actions or []:
                if not isinstance(action, dict):
                    raise ValueError("action must be an object")
                identity = _text(action.get("id"), "action id")
                name = _text(action.get("name"), "action name")
                arguments = action.get("arguments")
                if not isinstance(arguments, dict):
                    raise ValueError("action arguments must be an object")
                if action.get("status", "prepared") != "prepared":
                    raise ValueError("new actions must be prepared")
                cursor = self._conn.execute(
                    "INSERT INTO actions(id, name, arguments, status, created_at, updated_at, result) "
                    "VALUES (?, ?, ?, 'prepared', ?, ?, NULL)",
                    (identity, name, _encode(arguments), now, now),
                )
                self._action_read_model({"id": identity, "name": name, "arguments": arguments,
                                         "status": "prepared", "created_at": now, "updated_at": now,
                                         "result": None}, cursor.lastrowid)
            if stop_actions:
                # An undispatched effect and an unpublished internal alarm can
                # be cancelled conclusively, in the same commit as human Stop.
                for row in self._conn.execute(
                    "SELECT * FROM actions WHERE status = 'prepared' "
                    "OR (name = 'alarm' AND status = 'running') ORDER BY rowid",
                ).fetchall():
                    record = self._action_record(row)
                    reason = ("Stopped by user before dispatch" if record["status"] == "prepared"
                              else "Stopped by user before alarm delivery")
                    self._transition(record, "cancelled", {"reason": reason}, now)
        return candidate

    @staticmethod
    def _event_record(row: sqlite3.Row) -> dict[str, Any]:
        return {"seq": row["seq"], "kind": row["kind"], "data": json.loads(row["data"]),
                "created_at": row["created_at"]}

    @staticmethod
    def _limit(value: int) -> int:
        if type(value) is not int or value < 1:
            raise ValueError("limit must be a positive integer")
        return value

    def events(self, after: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        if type(after) is not int or after < 0:
            raise ValueError("after must be a nonnegative event sequence")
        with self._lock:
            rows = self._conn.execute("SELECT * FROM events WHERE seq > ? ORDER BY seq LIMIT ?",
                                      (after, self._limit(limit))).fetchall()
        return [self._event_record(row) for row in rows]

    def has_event_after(self, kind: str, after: int) -> bool:
        """Check for pending input without loading any retained event bodies."""
        _text(kind, "event kind")
        if type(after) is not int or after < 0:
            raise ValueError("after must be a nonnegative event sequence")
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM events WHERE seq > ? AND kind = ? LIMIT 1", (after, kind),
            ).fetchone() is not None

    def recent_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM events ORDER BY seq DESC LIMIT ?",
                                      (self._limit(limit),)).fetchall()
        return [self._event_record(row) for row in reversed(rows)]

    def recent_event_views(self, limit: int = 100) -> list[dict[str, Any]]:
        """A bounded display window; full values remain available through events()."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM event_read_models ORDER BY seq DESC LIMIT ?",
                                      (self._limit(limit),)).fetchall()
        return [self._event_record(row) for row in reversed(rows)]

    def events_before(self, before: int, limit: int = 100) -> list[dict[str, Any]]:
        if type(before) is not int or before < 1:
            raise ValueError("before must be a positive event sequence")
        with self._lock:
            rows = self._conn.execute("SELECT * FROM events WHERE seq < ? ORDER BY seq DESC LIMIT ?",
                                      (before, self._limit(limit))).fetchall()
        return [self._event_record(row) for row in reversed(rows)]

    @staticmethod
    def _action_record(row: sqlite3.Row) -> dict[str, Any]:
        return {"id": row["id"], "name": row["name"], "arguments": json.loads(row["arguments"]),
                "status": row["status"], "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "result": json.loads(row["result"]) if row["result"] is not None else None,
                "due_at": row["due_at"],
                "execution": json.loads(row["execution"]) if row["execution"] is not None else None}

    def action(self, identity: str) -> dict[str, Any] | None:
        """Read one complete receipt without scanning the action history."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM actions WHERE id = ?", (identity,)).fetchone()
        return self._action_record(row) if row is not None else None

    def pending_execution_cleanup(self, *, after: str = "", limit: int = 100) -> list[dict[str, Any]]:
        """Page only retained execution identities that still require cleanup."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM actions WHERE cleanup_pending = 1 AND id > ? ORDER BY id LIMIT ?",
                (after, self._limit(limit)),
            ).fetchall()
        return [self._action_record(row) for row in rows]

    def record_execution(self, identity: str, execution: dict) -> dict[str, Any]:
        """Persist an execution identity before start, independently of its result."""
        if not isinstance(execution, dict) or type(execution.get("cleanup_pending")) is not bool:
            raise ValueError("execution requires a cleanup_pending boolean")
        if execution.get("phase") not in {"intent", "created", "cleaned", "cleanup_unknown"}:
            raise ValueError("unknown execution phase")
        if (execution["phase"] == "cleaned") == execution["cleanup_pending"]:
            raise ValueError("only a cleaned execution can finish cleanup")
        encoded = _encode(execution)
        candidate = json.loads(encoded)
        with self._transaction():
            row = self._conn.execute("SELECT rowid AS position, * FROM actions WHERE id = ?", (identity,)).fetchone()
            if row is None:
                raise KeyError(identity)
            record = self._action_record(row)
            prior = record["execution"]
            if prior is None and record["status"] != "running":
                raise ValueError("an execution can only begin on a running action")
            if prior is not None:
                for key in ("backend", "version", "owner", "name", "action_id", "image_ref", "image_id", "container_id", "input_sha256"):
                    if prior.get(key) is not None and candidate.get(key) != prior[key]:
                        raise ValueError(f"execution {key} cannot change")
                if not prior["cleanup_pending"] and candidate["cleanup_pending"]:
                    raise ValueError("a cleaned execution cannot start again")
                if candidate == prior:
                    return record
            now = time.time()
            self._conn.execute("UPDATE actions SET execution = ?, cleanup_pending = ?, updated_at = ? WHERE id = ?",
                               (encoded, int(candidate["cleanup_pending"]), now, identity))
            updated = {**record, "execution": candidate, "updated_at": now}
            self._action_read_model(updated, row["position"])
            self._event("action.execution", {"id": identity, "execution": candidate}, now)
            state = self._load()
            state["revision"] += 1
            self._save(state)
            return updated

    def actions(self, statuses: list[str] | tuple[str, ...] | set[str] | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if statuses is None:
                rows = self._conn.execute("SELECT * FROM actions ORDER BY created_at, rowid").fetchall()
            else:
                if isinstance(statuses, str):
                    raise ValueError("statuses must be a collection of status names")
                values = tuple(statuses)
                if any(status not in ACTION_STATUSES for status in values):
                    raise ValueError("unknown action status")
                if not values:
                    return []
                placeholders = ",".join("?" for _ in values)
                rows = self._conn.execute(
                    f"SELECT * FROM actions WHERE status IN ({placeholders}) ORDER BY created_at, rowid", values,
                ).fetchall()
        return [self._action_record(row) for row in rows]

    def action_views(self, limit: int = 200) -> list[dict[str, Any]]:
        """Recent display receipts plus every active action, in creation order."""
        with self._lock:
            rows = self._conn.execute(
                "WITH recent AS (SELECT position, created_at, data FROM action_read_models "
                "ORDER BY created_at DESC, position DESC LIMIT ?), selected AS ("
                "SELECT * FROM recent UNION SELECT position, created_at, data FROM action_read_models "
                "WHERE status IN ('prepared', 'running')) "
                "SELECT data FROM selected ORDER BY created_at, position", (self._limit(limit),),
            ).fetchall()
        return [json.loads(row["data"]) for row in rows]

    def _transition(self, record: dict[str, Any], status: str, result: Any, now: float) -> dict[str, Any]:
        self._conn.execute("UPDATE actions SET status = ?, result = ?, updated_at = ? WHERE id = ?",
                           (status, _encode(result), now, record["id"]))
        updated = {**record, "status": status, "result": result, "updated_at": now}
        position = self._conn.execute("SELECT rowid FROM actions WHERE id = ?", (record["id"],)).fetchone()[0]
        self._action_read_model(updated, position)
        self._event("action.updated", updated, now)
        return updated

    def transition_action(self, identity: str, status: str, result: Any = None) -> dict[str, Any]:
        if status not in ACTION_STATUSES:
            raise ValueError("unknown action status")
        with self._transaction():
            row = self._conn.execute("SELECT * FROM actions WHERE id = ?", (identity,)).fetchone()
            if row is None:
                raise KeyError(identity)
            record = self._action_record(row)
            if record["status"] == status:
                return record
            if record["status"] in TERMINAL_ACTION_STATUSES:
                raise ValueError("a terminal action cannot be overwritten")
            permitted = ({"running", "failed", "cancelled"} if record["status"] == "prepared"
                         else TERMINAL_ACTION_STATUSES)
            if status not in permitted:
                raise ValueError(f"cannot transition action from {record['status']} to {status}")
            now = time.time()
            if record["name"] == "alarm" and status == "running" and record["due_at"] is None:
                record = self._schedule_alarm(record, now)
            updated = self._transition(record, status, result, now)
            state = self._load()
            state["revision"] += 1
            self._save(state)
            return json.loads(_encode(updated))

    def _schedule_alarm(self, record: dict, started_at: float) -> dict:
        """Fix an internal deadline before its first wait, within a transaction."""
        arguments = record["arguments"]
        if set(arguments) != {"seconds", "label"}:
            raise ValueError("Alarm arguments must contain seconds and label")
        seconds = arguments["seconds"]
        if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                or not math.isfinite(seconds) or seconds < 0):
            raise ValueError("Alarm seconds must be a finite nonnegative number")
        if not isinstance(arguments["label"], str):
            raise ValueError("The alarm label must be text")
        due_at = started_at + seconds
        if not math.isfinite(due_at):
            raise ValueError("Alarm deadline must be finite")
        self._conn.execute("UPDATE actions SET due_at = ? WHERE id = ?", (due_at, record["id"]))
        return {**record, "due_at": due_at}

    def recover_actions(self) -> list[dict[str, Any]]:
        """Retain internal timers; never replay an interrupted external effect."""
        with self._transaction():
            state = self._load()
            rows = self._conn.execute(
                "SELECT * FROM actions WHERE status = 'running' "
                "OR (name = 'alarm' AND status = 'prepared') ORDER BY rowid",
            ).fetchall()
            if not rows:
                return []
            now = time.time()
            recovered = []
            for row in rows:
                record = self._action_record(row)
                if record["name"] == "alarm":
                    if state["mode"] == "stopped":
                        recovered.append(self._transition(record, "cancelled", {
                            "reason": "Stopped by user before alarm delivery",
                        }, now))
                    elif record["status"] == "running" and record["due_at"] is None:
                        # Older running timers have no deadline column. Their
                        # last update was the original dispatch, not this reopen.
                        try:
                            record = self._schedule_alarm(record, record["updated_at"])
                        except ValueError as exc:
                            recovered.append(self._transition(record, "failed", {"error": str(exc)}, now))
                        else:
                            recovered.append(self._transition(record, "running", record["result"], now))
                    continue
                execution = record.get("execution")
                partial = execution.get("partial_result") if isinstance(execution, dict) else None
                recovered.append(self._transition(record, "outcome_unknown", {
                    **(partial if isinstance(partial, dict) else {}),
                    "error": "process_interrupted",
                    "message": "The process stopped before this action's outcome was recorded.",
                }, now))
            if recovered:
                state["revision"] += 1
                self._save(state)
            return recovered

    def close(self) -> None:
        with self._lock:
            self._conn.close()
