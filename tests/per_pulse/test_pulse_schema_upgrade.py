"""Earlier bodies retain causal evidence during history-preserving upgrades.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
import json
import sqlite3

import pytest

from pulse_system.core.causality.ledger import CausalLedger
from pulse_system.substrate.storage.store import Storage


NEW_INDEXES = (
    "idx_harness_turns_result_event", "idx_causal_events_world_kind_status_seq",
    "idx_context_pulse_budget", "idx_context_pulse_recent",
)
WINDOW_INDEX = "idx_causal_events_world_subject_queue_time"
QUEUE_INDEX = "idx_causal_events_world_status_seq"
MESSAGE_INDEX = "idx_causal_events_world_center_seq"


@pytest.mark.parametrize("old_version", [7, 8, 9, 10])
def test_upgrade_preserves_history_and_uses_bounded_query_paths(tmp_path, old_version):
    path = tmp_path / "world.db"
    original = Storage(path)
    original.create_engram(engram_id="subject")
    ledger = CausalLedger(original)
    root = ledger.enqueue("world", kind="stimulus", domain="pulse", source="user",
                          engram_id="subject", content="Synthetic retained experience.")
    turn = ledger.begin_turn(root.id, "subject", root.content)
    _, result = ledger.settle_turn(turn.id, "A retained result.")
    background = ledger.enqueue("world", kind="spontaneous", domain="pulse", source="self",
                                engram_id="subject", parent_event_id=result.id,
                                metadata={"context_pulse": "reentry"})
    before_events = original._conn.execute("SELECT * FROM causal_events ORDER BY seq").fetchall()
    before_turns = original._conn.execute("SELECT * FROM harness_turns ORDER BY id").fetchall()
    original.close()
    # Reconstruct the earlier populated body before its index/table upgrades
    # without changing its native causal rows or turn receipts.
    with sqlite3.connect(path) as previous:
        obsolete = ((NEW_INDEXES if old_version == 7 else ())
                    + ((WINDOW_INDEX, QUEUE_INDEX) if old_version < 9 else ())
                    + ((MESSAGE_INDEX,) if old_version < 10 else ())
                    + ("idx_native_team_origin",) + FEEDBACK_INDEXES)
        for name in obsolete:
            previous.execute(f"DROP INDEX {name}")
        previous.execute("DROP TABLE local_notices")
        previous.execute("DELETE FROM schema_migrations WHERE version > ?", (old_version,))
        previous.execute(f"PRAGMA user_version = {old_version}")
    reopened = Storage(path)
    try:
        migration = reopened.schema_migration_result
        assert migration.from_version == old_version
        assert migration.to_version == 14
        assert migration.applied_versions == tuple(range(old_version + 1, 15))
        assert migration.backup_path is not None
        with sqlite3.connect(migration.backup_path) as backup:
            assert backup.execute("PRAGMA user_version").fetchone()[0] == old_version
            assert backup.execute("SELECT * FROM causal_events ORDER BY seq").fetchall() == before_events
        assert reopened._conn.execute("SELECT * FROM causal_events ORDER BY seq").fetchall() == before_events
        assert reopened._conn.execute("SELECT * FROM harness_turns ORDER BY id").fetchall() == before_turns
        assert reopened._conn.execute("PRAGMA foreign_key_check").fetchall() == []
        quota = ("SELECT COUNT(*) FROM causal_events WHERE world_id = ? "
                 "AND kind IN ('spontaneous', 'propagation') "
                 "AND (json_extract(metadata, '$.context_pulse') = 'reentry' "
                 "OR json_extract(metadata, '$.context_connection_id') IS NOT NULL) "
                 "AND julianday(created_at) >= julianday(?)")
        parameters = ("world", "2000-01-01T00:00:00+00:00")
        assert reopened._conn.execute(quota, parameters).fetchone()[0] == 1
        plan = reopened._conn.execute("EXPLAIN QUERY PLAN " + quota, parameters).fetchall()
        assert any("idx_context_pulse_budget" in row[-1] for row in plan)
        proof_plan = reopened._conn.execute(
            "EXPLAIN QUERY PLAN SELECT event_id, engram_id, state, prompt_accepted "
            "FROM harness_turns WHERE result_event_id = ?", (result.id,),
        ).fetchall()
        assert any("idx_harness_turns_result_event" in row[-1] for row in proof_plan)
        window_plan = reopened._conn.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM causal_events "
            "WHERE world_id = ? AND engram_id = ? AND status = 'queued' "
            "AND created_at <= ? ORDER BY created_at, seq LIMIT 501",
            ("world", "subject", background.created_at.isoformat()),
        ).fetchall()
        assert any(WINDOW_INDEX in row[-1] for row in window_plan)
        queue_plan = reopened._conn.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM causal_events "
            "WHERE world_id = ? AND status = 'queued' AND seq > ? ORDER BY seq LIMIT 500",
            ("world", 0),
        ).fetchall()
        assert any(QUEUE_INDEX in row[-1] for row in queue_plan)
        for center in (None, "an-existing-work-center"):
            message_plan = reopened._conn.execute(
                "EXPLAIN QUERY PLAN SELECT id, content FROM causal_events "
                "WHERE world_id = ? AND center_id IS ? AND seq < ? "
                "AND content IS NOT NULL AND kind IN ('stimulus', 'spontaneous', "
                "'propagation', 'assistant_result', 'delegation_result') "
                "ORDER BY seq DESC LIMIT 101", ("world", center, 100000),
            ).fetchall()
            assert any(MESSAGE_INDEX in row[-1] for row in message_plan)
            assert not any("TEMP B-TREE" in row[-1] for row in message_plan)
        assert CausalLedger(reopened).get_event(background.id).status.value == "queued"
    finally:
        reopened.close()
    final = Storage(path)
    try:
        assert final.schema_migration_result.applied_versions == ()
        assert final.schema_migration_result.backup_path is None
    finally:
        final.close()

FEEDBACK_INDEXES = (
    "idx_collaborator_feedback_global",
    "idx_collaborator_feedback_work",
)


def _legacy_feedback_window(conn, owner, work, expert, limit=129):
    clauses = [
        "component GLOB ?",
        "json_extract(state,'$.source.owner_id')=?",
        "json_extract(state,'$.current.withdrawn')=0",
    ]
    params = ["collaborator-feedback-v1:*", owner]
    if expert is not None:
        clauses.append("json_extract(state,'$.source.expert_id')=?")
        params.append(expert)
    clauses.append(
        "(json_extract(state,'$.current.scope')='collaborator' "
        "OR json_extract(state,'$.source.work_id')=?)"
    )
    return [row[0] for row in conn.execute(
        "SELECT state FROM component_state WHERE " + " AND ".join(clauses)
        + " ORDER BY updated_at DESC,component LIMIT ?", (*params, work, limit),
    )]


def test_feedback_window_upgrade_preserves_revisions_and_scope(tmp_path):
    """A long-lived World can reopen, change guidance and keep the same sources."""
    path = tmp_path / "world.db"
    original = Storage(path)
    original.close()
    prefix = "collaborator-feedback-v1:"
    records = []
    for i in range(1800):
        source = {
            "owner_id": "other" if i % 11 == 0 else "owner",
            "expert_id": "other" if i % 13 == 0 else "expert",
            "work_id": "target" if i % 3 == 0 else "elsewhere",
            "record_id": f"contribution-{i}",
        }
        current = {
            "scope": "collaborator" if i % 2 == 0 else "work",
            "withdrawn": i % 17 == 0,
            "content": f"Retained note {i}",
            "revision": 1,
        }
        if i % 19 == 0:
            current.pop("scope")
        entry = {"source": source, "current": current, "history": [current], "revision": 1}
        records.append((prefix + f"{i:08d}", json.dumps(entry), f"{i // 5:08d}"))
    with sqlite3.connect(path) as previous:
        for name in FEEDBACK_INDEXES:
            previous.execute(f"DROP INDEX {name}")
        previous.execute("DELETE FROM schema_migrations WHERE version = 14")
        previous.execute("PRAGMA user_version = 13")
        previous.executemany("INSERT INTO component_state VALUES (?, ?, ?)", records)
        previous.execute(
            "INSERT INTO component_state VALUES ('legacy-unrelated', 'not JSON', '0')"
        )
        before = previous.execute(
            "SELECT * FROM component_state ORDER BY component"
        ).fetchall()
        expected = _legacy_feedback_window(previous, "owner", "target", "expert")
        assert len(expected) == 129

    def verify_windows(storage):
        for owner in ("owner", "other", "missing"):
            for work in ("target", "elsewhere", None, "missing"):
                for expert in ("expert", "other", None, "missing"):
                    for limit in (4, 129):
                        assert storage.collaborator_feedback_states(
                            owner, work, expert, limit=limit,
                        ) == _legacy_feedback_window(
                            storage._conn, owner, work, expert, limit,
                        )

    reopened = Storage(path)
    try:
        migration = reopened.schema_migration_result
        assert (migration.from_version, migration.to_version) == (13, 14)
        assert migration.applied_versions == (14,)
        assert migration.backup_path is not None
        with sqlite3.connect(migration.backup_path) as backup:
            assert backup.execute("PRAGMA user_version").fetchone()[0] == 13
            assert backup.execute(
                "SELECT * FROM component_state ORDER BY component"
            ).fetchall() == before
        assert reopened._conn.execute(
            "SELECT * FROM component_state ORDER BY component"
        ).fetchall() == before
        verify_windows(reopened)
        traces = []
        reopened._conn.set_trace_callback(traces.append)
        try:
            assert reopened.collaborator_feedback_states(
                "owner", "target", "expert", limit=129,
            ) == expected
        finally:
            reopened._conn.set_trace_callback(None)
        plan = reopened._conn.execute("EXPLAIN QUERY PLAN " + traces[-1]).fetchall()
        assert all(any(name in row[-1] for row in plan) for name in FEEDBACK_INDEXES)
        # Model an already recorded withdrawal and scope revision on the
        # existing journal rows, including their retained revision histories.
        for offset, state in enumerate(expected[:2]):
            entry = json.loads(state)
            revised = {**entry["current"], "revision": 2, "scope": "work",
                       "withdrawn": offset == 0}
            entry["current"] = revised
            entry["revision"] = 2
            entry["history"].append(revised)
            key = prefix + f'{int(entry["source"]["record_id"].split("-")[-1]):08d}'
            reopened._conn.execute(
                "UPDATE component_state SET state=?,updated_at=? WHERE component=?",
                (json.dumps(entry), "99999999", key),
            )
        reopened._conn.commit()
        verify_windows(reopened)
    finally:
        reopened.close()

    final = Storage(path)
    try:
        assert final.schema_migration_result.applied_versions == ()
        assert final.schema_migration_result.backup_path is None
        verify_windows(final)
        assert final._conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        final.close()
