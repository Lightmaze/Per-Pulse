"""HarnessStore keeps its own validated writes validated; outside changes are rechecked.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import sqlite3

import pytest

from pulse_harness.core import (
    ActionClassification, ActionStatus, HarnessScope, HarnessStore,
    TerminalOutcome, TurnStatus,
)
from pulse_harness.core.errors import StoreUnavailable


def _scope(turn: str) -> HarnessScope:
    return HarnessScope("world", "subject", "session", 0, "owner", context_id="work", turn_id=turn)


def _count_full_validations(store, monkeypatch) -> list[int]:
    calls = [0]
    original = store._validate_database_content_locked

    def counted(*args, **kwargs):
        calls[0] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "_validate_database_content_locked", counted)
    return calls


def test_own_writes_do_not_force_a_full_revalidation_on_each_read(tmp_path, monkeypatch):
    store = HarnessStore(tmp_path / "kernel.db")
    try:
        store.create_session(_scope("t0"))
        store.get_session(_scope("t0"))  # one full validation establishes the baseline
        calls = _count_full_validations(store, monkeypatch)
        for index in range(20):
            scope = _scope(f"t{index + 1}")
            store.create_turn(scope, f"Prompt {index}")
            assert store.get_turn(scope).prompt == f"Prompt {index}"
        assert calls[0] == 0, "the store's own writes stay validated"
    finally:
        store.close()


def test_an_outside_change_is_still_fully_validated(tmp_path, monkeypatch):
    path = tmp_path / "kernel.db"
    store = HarnessStore(path)
    try:
        scope = _scope("t1")
        store.create_session(scope)
        store.create_turn(scope, "Original prompt")
        store.get_turn(scope)
        calls = _count_full_validations(store, monkeypatch)
        other = sqlite3.connect(path)
        try:
            other.execute("PRAGMA user_version = 999")
            other.commit()
        finally:
            other.close()
        with pytest.raises(StoreUnavailable):
            store.get_turn(scope)
        assert calls[0] >= 1, "an external commit forces full validation"
    finally:
        store.close()


def test_event_index_upgrades_existing_store_and_retention_preserves_transcript(tmp_path):
    path = tmp_path / "kernel.db"
    store = HarnessStore(path, max_events_per_session=16)
    try:
        scope = _scope("t1")
        store.create_session(scope)
        store.create_turn(scope, "Original prompt")
        for index in range(12):
            store.append_transcript(scope, role="user", content=f"Message {index}",
                                    item_id=f"message-{index}")
        page = store.replay(scope, limit=16)
        assert not page.gap
        assert len(page.events) == 12
    finally:
        store.close()

    # Emulate a database created before the additive performance index.
    with sqlite3.connect(path) as old:
        old.execute("DROP INDEX events_session_item_progress")

    store = HarnessStore(path, max_events_per_session=8)
    try:
        store.append_transcript(scope, role="user", content="Message 12",
                                item_id="message-12")
        page = store.replay(scope, limit=8)
        assert page.gap
        assert [event.seq for event in page.events] == list(range(6, 14))
        assert page.retained_from == 6
        for index in range(13, 16):
            store.append_transcript(scope, role="user", content=f"Message {index}",
                                    item_id=f"message-{index}")
        assert [row["content"] for row in store.transcript_rows(scope)] == [
            f"Message {index}" for index in range(16)
        ]
    finally:
        store.close()

    store = HarnessStore(path, max_events_per_session=8)
    try:
        page = store.replay(scope, limit=8)
        assert page.gap and page.retained_from == 9
        assert [event.seq for event in page.events] == list(range(9, 17))
        assert len(store.transcript_rows(scope)) == 16
        with sqlite3.connect(path) as db:
            columns = [row[2] for row in db.execute(
                "PRAGMA index_info(events_session_item_progress)"
            )]
        assert columns == ["session_id", "item_id", "delta_seq", "revision"]
    finally:
        store.close()


def test_unsettled_turns_survive_recent_history_and_additive_index_upgrade(tmp_path):
    path = tmp_path / "kernel.db"
    original = _scope("old-open")
    blocked = _scope("old-blocked")
    foreign = HarnessScope("world", "subject", "other-session", 0, "owner",
                           context_id="other-work", turn_id="foreign-open")
    store = HarnessStore(path)
    try:
        store.create_session(original)
        store.create_turn(original, "Unresolved work")
        store.create_turn(blocked, "Blocked work")
        store.set_turn_status(blocked, TurnStatus.BLOCKED)
        for index in range(140):
            scope = _scope(f"completed-{index:03d}")
            store.create_turn(scope, "Later work")
            store.set_turn_status(scope, TurnStatus.CANCELLED)
        store.create_session(foreign)
        store.create_turn(foreign, "Separate Work")
        assert all(turn.status is TurnStatus.CANCELLED
                   for turn in store.turns_for_session(original, limit=128))
        assert {turn.scope for turn in store.unsettled_turns_for_session(original)} == {
            original, blocked,
        }
    finally:
        store.close()

    # Existing stores gain the two indexes on normal open without rewriting
    # turns or changing the recent-history contract.
    with sqlite3.connect(path) as old:
        old.execute("DROP INDEX turns_session_recent")
        old.execute("DROP INDEX turns_session_unsettled")

    store = HarnessStore(path)
    try:
        assert {turn.scope for turn in store.unsettled_turns_for_session(original)} == {
            original, blocked,
        }
        assert [turn.scope for turn in store.unsettled_turns_for_session(foreign)] == [foreign]
        assert len(store.turns_for_session(original)) == 142
        store.set_turn_status(original, TurnStatus.CANCELLED)
        assert [turn.scope for turn in store.unsettled_turns_for_session(original)] == [blocked]
        store.set_turn_status(blocked, TurnStatus.CANCELLED)
        assert store.unsettled_turns_for_session(original) == ()
        assert len(store.turns_for_session(original, limit=1)) == 1
        with sqlite3.connect(path) as db:
            indexes = {row[1]: row[4] for row in db.execute("PRAGMA index_list(turns)")}
        assert indexes["turns_session_recent"] == 0
        assert indexes["turns_session_unsettled"] == 1
    finally:
        store.close()


def test_turn_transcript_index_upgrades_long_work_without_changing_history(tmp_path):
    path = tmp_path / "kernel.db"
    first = _scope("first")
    current = _scope("current")
    session = _scope("")
    foreign = HarnessScope("world", "subject", "other-session", 0, "owner",
                           context_id="other-work", turn_id="current")
    store = HarnessStore(path, max_events_per_session=16)
    try:
        store.create_session(first)
        store.create_turn(first, "Original source")
        source = store.append_transcript(first, role="user", content="Original source",
                                         item_id="old-source")
        store.set_turn_status(first, TurnStatus.CANCELLED)
        for index in range(200):
            scope = _scope(f"later-{index:03d}")
            store.create_turn(scope, "Later work")
            store.append_transcript(scope, role="user", content=f"Later work {index}",
                                    item_id=f"later-{index}")
            store.set_turn_status(scope, TurnStatus.CANCELLED)
        store.create_turn(current, "Continue the work")
        request = store.append_transcript(current, role="user", content="Continue the work",
                                          item_id="current-request")
        store.create_session(foreign)
        store.create_turn(foreign, "Separate work")
        unrelated = store.append_transcript(foreign, role="user", content="Separate work",
                                            item_id="foreign-request")
        history = store.transcript_rows(session)
        assert len(history) == 202
        assert store.transcript_rows(current) == (request,)
    finally:
        store.close()

    # Opening an existing World upgrades its query index, not its transcript.
    with sqlite3.connect(path) as old:
        old.execute("DROP INDEX transcript_turn_seq")

    store = HarnessStore(path, max_events_per_session=16)
    try:
        assert store.transcript_rows(session) == history
        assert store.transcript_rows(first) == (source,)
        assert store.transcript_rows(current) == (request,)
        assert store.transcript_rows(foreign) == (unrelated,)
        reply = store.append_transcript(current, role="assistant", content="Finished the work.",
                                        item_id="current-reply")
        assert store.transcript_rows(current, after_transcript_seq=request["transcript_seq"]) == (reply,)
        assert store.transcript_rows(session) == (*history, reply)
        with sqlite3.connect(path) as db:
            # The exact native turn query must constrain both session and turn
            # in the index, not filter 200 older turns after a session scan.
            plan = db.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM transcript_messages "
                "WHERE session_id = ? AND transcript_seq > ? AND turn_id = ? "
                "ORDER BY transcript_seq ASC", (current.session_id, 0, current.turn_id)
            ).fetchall()
            assert any("transcript_turn_seq" in row[3] and "turn_id=?" in row[3]
                       for row in plan), plan
    finally:
        store.close()


@pytest.mark.parametrize("external", [True, False])
def test_action_claim_reuses_validated_snapshot_but_rechecks_other_work(
    tmp_path, monkeypatch, external
):
    path = tmp_path / "kernel.db"
    old_work = HarnessScope("world", "subject", "old-session", 0, "owner",
                            context_id="old-work", turn_id="history")
    current = _scope("current")
    store = HarnessStore(path)
    try:
        store.create_session(old_work)
        store.create_turn(old_work, "Previous work")
        store.get_turn(old_work)
        # Populate another Work using the original durable action lifecycle.
        for index in range(200):
            action_id = f"old-{index}"
            store.create_action(
                old_work, action_request_id=action_id, tool_name="read_file",
                arguments={"path": "source.txt"}, requires_approval=False,
                classification=ActionClassification.READ_ONLY_NOT_REQUIRED,
            )
            store.claim_action_start(old_work, action_id)
            store.mark_action_running(old_work, action_id)
            store.terminal_action(
                old_work, action_id, TerminalOutcome.SUCCEEDED,
                result={"text": "Original source"},
            )

        store.create_session(current)
        store.create_turn(current, "Read the next source")
        for action_id in ("first", "next"):
            store.create_action(
                current, action_request_id=action_id, tool_name="read_file",
                arguments={"path": "next.txt"}, requires_approval=False,
                classification=ActionClassification.READ_ONLY_NOT_REQUIRED,
            )
        store.get_action(current, "first")
        calls = [0]
        original = store._validate_action_classification_rows_locked

        def counted():
            calls[0] += 1
            return original()

        monkeypatch.setattr(store, "_validate_action_classification_rows_locked", counted)
        assert store.claim_action_start(current, "first").status is ActionStatus.STARTING
        assert calls == [0], "a validated World must not scan 200 unrelated actions"

        # Both outside commits and unexpected local DML invalidate the proof.
        sql = "DELETE FROM action_classifications WHERE action_request_id = 'old-0'"
        if external:
            with sqlite3.connect(path) as other:
                other.execute(sql)
        else:
            store._db.execute(sql)
            store._db.commit()
        with pytest.raises(StoreUnavailable, match="action classification cardinality"):
            store.claim_action_start(current, "next")
        assert calls == [1]
        with sqlite3.connect(path) as reader:
            assert reader.execute(
                "SELECT status FROM actions WHERE action_request_id = 'next'"
            ).fetchone()[0] == ActionStatus.INTENT.value
    finally:
        store.close()


def test_retention_range_is_scoped_and_keeps_exact_newest_rows_after_limit_change(tmp_path):
    path = tmp_path / "kernel.db"
    scope = _scope("t1")
    sibling = HarnessScope("world", "subject", "sibling", 0, "owner",
                           context_id="other-work", turn_id="t1")
    with HarnessStore(path, max_events_per_session=32) as store:
        for work in (scope, sibling):
            store.create_session(work)
            store.create_turn(work, "Read the source")
        for index in range(24):
            for work in (scope, sibling):
                store.append_transcript(work, role="user", content=f"Source {index}",
                                        item_id=f"{work.session_id}-source-{index}")
        other = store.replay(sibling, limit=32)
        assert len(other.events) == 24

    with HarnessStore(path, max_events_per_session=8) as store:
        # Changing the limit can require evicting many rows at once. The
        # sibling must not lose its observer rows just because this Work runs.
        store.append_transcript(scope, role="assistant", content="Finished",
                                item_id="result")
        page = store.replay(scope, limit=8)
        assert page.gap and page.retained_from == 18
        assert [event.seq for event in page.events] == list(range(18, 26))
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT COUNT(*) FROM events WHERE session_id = ?",
                              (sibling.session_id,)).fetchone()[0] == 24
        assert len(store.transcript_rows(scope)) == 25
        assert len(store.transcript_rows(sibling)) == 24

    with HarnessStore(path, max_events_per_session=8) as store:
        store.append_transcript(scope, role="assistant", content="Continued",
                                item_id="next-result")
        page = store.replay(scope, limit=8)
        assert page.retained_from == 19
        assert [event.seq for event in page.events] == list(range(19, 27))
        assert [row["content"] for row in store.transcript_rows(scope)] == [
            *(f"Source {index}" for index in range(24)), "Finished", "Continued",
        ]
