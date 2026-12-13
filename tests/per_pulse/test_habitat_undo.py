"""Habitat Undo uses original receipts and the native publication authority.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from pulse_system.core.habitat import (
    Action, HabitatPreimageMissing, HabitatUndoConflict, ManagedHabitat,
)
from pulse_system.core.habitat.managed import ManagedHabitatEffectUncertain
from pulse_system.core.runtime.publication import RuntimePublicationGate

def _make_habitat(tmp_path: Path) -> ManagedHabitat:
    gate = RuntimePublicationGate("stage1-test-owner", 1)
    return ManagedHabitat(
        workspace=tmp_path,
        world_id="world-stage1",
        publication_authority=gate.publication_permit,
    )


def test_habitat_undo_create_overwrite_and_append(tmp_path: Path) -> None:
    habitat = _make_habitat(tmp_path)

    # 1. Create new file -> undo deletes it cleanly with after_digest=None
    r_create = habitat.act(Action(verb="write", target="regions/alpha/note.md", payload="v1\n"))
    create_receipt = r_create[0].effect_receipt
    assert create_receipt is not None
    assert create_receipt.before_digest is None

    undo_del = habitat.undo_effect(create_receipt.journal_effect_id, correlation_id="undo-1")
    assert undo_del.kind == "habitat_file_undo_delete"
    assert undo_del.after_digest is None
    assert not (habitat.root / "regions/alpha/note.md").exists()
    assert habitat.verify_effect_receipt(undo_del.to_dict()) is not None
    assert habitat.poll_changes() == []  # undo must not trigger spurious world speech

    # 2. Write v1, overwrite with v2 -> undo restores exact v1 bytes
    r_v1 = habitat.act(Action(verb="write", target="regions/alpha/note.md", payload="hello v1"))
    v1_digest = r_v1[0].effect_receipt.after_digest
    r_v2 = habitat.act(Action(verb="write", target="regions/alpha/note.md", payload="hello v2"))
    v2_receipt = r_v2[0].effect_receipt
    assert v2_receipt is not None

    undo_v2 = habitat.undo_effect(v2_receipt.journal_effect_id, correlation_id="undo-2")
    assert undo_v2.kind == "habitat_file_undo_restore"
    assert undo_v2.after_digest == v1_digest
    assert (habitat.root / "regions/alpha/note.md").read_text(encoding="utf-8") == "hello v1"
    assert habitat.verify_effect_receipt(undo_v2.to_dict()) is not None

    # 3. Append -> undo restores pre-append content
    r_app = habitat.act(Action(verb="append", target="regions/alpha/note.md", payload=" + extra"))
    app_receipt = r_app[0].effect_receipt
    assert (habitat.root / "regions/alpha/note.md").read_text(encoding="utf-8") == "hello v1 + extra"
    undo_app = habitat.undo_effect(app_receipt.journal_effect_id)
    assert undo_app.after_digest == v1_digest
    assert (habitat.root / "regions/alpha/note.md").read_text(encoding="utf-8") == "hello v1"


def test_habitat_undo_rejects_cas_conflict(tmp_path: Path) -> None:
    habitat = _make_habitat(tmp_path)
    r1 = habitat.act(Action(verb="write", target="regions/beta/doc.txt", payload="base"))
    r2 = habitat.act(Action(verb="write", target="regions/beta/doc.txt", payload="mid"))
    r3 = habitat.act(Action(verb="write", target="regions/beta/doc.txt", payload="latest"))

    # Attempting to undo r2 after r3 landed must raise HabitatUndoConflict without clobbering r3
    with pytest.raises(HabitatUndoConflict):
        habitat.undo_effect(r2[0].effect_receipt.journal_effect_id)
    assert (habitat.root / "regions/beta/doc.txt").read_text(encoding="utf-8") == "latest"


def _write(habitat, content):
    return habitat.act(Action(verb="write", target="regions/lab/note.txt", payload=content))[0].effect_receipt


def test_undo_restart_reuses_original_receipt_without_replaying(tmp_path):
    habitat = _make_habitat(tmp_path)
    _write(habitat, "first\n")
    effect = _write(habitat, "second\n")
    undone = habitat.undo_effect(effect.journal_effect_id, correlation_id="undo-request")
    reopened = _make_habitat(tmp_path)
    path = reopened.root / "regions/lab/note.txt"
    path.write_bytes(b"a later external edit")
    journal = (reopened.root / ".managed-effect-journal.jsonl").read_bytes()
    assert reopened.undo_effect(effect.journal_effect_id) == undone
    assert reopened.verify_effect_receipt(undone.to_dict()) is not None
    assert path.read_bytes() == b"a later external edit"
    assert (reopened.root / ".managed-effect-journal.jsonl").read_bytes() == journal


@pytest.mark.parametrize("point,expected", [
    ("before_external_effect_commit", b"second"),
    ("after_business_replace_before_terminal_evidence", b"first"),
])
def test_interrupted_undo_stays_uncertain_after_restart(tmp_path, monkeypatch, point, expected):
    habitat = _make_habitat(tmp_path)
    _write(habitat, "first")
    effect = _write(habitat, "second")

    def fail(name):
        if name == point:
            raise OSError("explicit interruption fixture")

    monkeypatch.setattr(habitat, "_failpoint", fail)
    with pytest.raises(ManagedHabitatEffectUncertain):
        habitat.undo_effect(effect.journal_effect_id)
    reopened = _make_habitat(tmp_path)
    path = reopened.root / "regions/lab/note.txt"
    assert path.read_bytes() == expected
    journal = (reopened.root / ".managed-effect-journal.jsonl").read_bytes()
    with pytest.raises(ManagedHabitatEffectUncertain):
        reopened.undo_effect(effect.journal_effect_id)
    assert path.read_bytes() == expected
    assert (reopened.root / ".managed-effect-journal.jsonl").read_bytes() == journal
    assert reopened.recovery_snapshot()["prepared"] == 1


def test_delete_undo_has_prepared_evidence_before_physical_delete(tmp_path, monkeypatch):
    habitat = _make_habitat(tmp_path)
    effect = _write(habitat, "new file")

    def fail(name):
        if name == "after_business_replace_before_terminal_evidence":
            raise OSError("explicit delete interruption")

    monkeypatch.setattr(habitat, "_failpoint", fail)
    with pytest.raises(ManagedHabitatEffectUncertain):
        habitat.undo_effect(effect.journal_effect_id)
    assert not (habitat.root / "regions/lab/note.txt").exists()
    reopened = _make_habitat(tmp_path)
    with pytest.raises(ManagedHabitatEffectUncertain):
        reopened.undo_effect(effect.journal_effect_id)
    assert reopened.recovery_snapshot()["prepared"] == 1


def test_revocation_between_undo_prepare_and_commit_preserves_file(tmp_path, monkeypatch):
    gate = RuntimePublicationGate("undo-owner", 1)
    habitat = ManagedHabitat(tmp_path, "undo-world", publication_authority=gate.publication_permit)
    _write(habitat, "first")
    effect = _write(habitat, "second")

    def revoke(name):
        if name == "before_external_effect_commit":
            gate.revoke(reason="explicit_test_shutdown")

    monkeypatch.setattr(habitat, "_failpoint", revoke)
    with pytest.raises(ManagedHabitatEffectUncertain):
        habitat.undo_effect(effect.journal_effect_id)
    assert (habitat.root / "regions/lab/note.txt").read_bytes() == b"second"


def test_undo_rechecks_external_edit_after_staging(tmp_path, monkeypatch):
    habitat = _make_habitat(tmp_path)
    _write(habitat, "first")
    effect = _write(habitat, "second")
    path = habitat.root / "regions/lab/note.txt"

    def external_edit(name):
        if name == "before_external_effect_commit":
            path.write_bytes(b"external edit during staging")

    monkeypatch.setattr(habitat, "_failpoint", external_edit)
    with pytest.raises(HabitatUndoConflict):
        habitat.undo_effect(effect.journal_effect_id)
    with pytest.raises(HabitatUndoConflict):
        _make_habitat(tmp_path).undo_effect(effect.journal_effect_id)
    assert path.read_bytes() == b"external edit during staging"
    assert habitat.recovery_snapshot()["unresolved"] == 0


def test_undo_restores_exact_binary_preimage_and_keeps_blobs_private(tmp_path):
    habitat = _make_habitat(tmp_path)
    path = habitat.root / "regions/lab/note.txt"
    path.parent.mkdir(parents=True)
    original = b"\xff\x00\r\noriginal bytes\r\n"
    path.write_bytes(original)
    effect = _write(habitat, "replacement")
    assert habitat.poll_changes() == []
    assert ".managed-blobs" not in habitat.perceive("directory")
    habitat.undo_effect(effect.journal_effect_id)
    assert path.read_bytes() == original
    assert habitat.poll_changes() == []


def test_corrupted_preimage_refuses_before_mutating_target(tmp_path):
    habitat = _make_habitat(tmp_path)
    _write(habitat, "first")
    effect = _write(habitat, "second")
    digest = hashlib.sha256(b"first").hexdigest()
    (habitat.root / ".managed-blobs" / digest[:2] / digest).write_bytes(b"corrupted")
    with pytest.raises(HabitatPreimageMissing, match="corrupted"):
        habitat.undo_effect(effect.journal_effect_id)
    assert (habitat.root / "regions/lab/note.txt").read_bytes() == b"second"


def test_incomplete_journal_blocks_undo_before_mutating_target(tmp_path):
    habitat = _make_habitat(tmp_path)
    effect = _write(habitat, "new file")
    with (habitat.root / ".managed-effect-journal.jsonl").open("a", encoding="utf-8") as stream:
        stream.write('{"effect_id":')
    with pytest.raises(ManagedHabitatEffectUncertain):
        habitat.undo_effect(effect.journal_effect_id)
    assert (habitat.root / "regions/lab/note.txt").read_bytes() == b"new file"


def test_private_blob_symlink_cannot_redirect_writes_or_reads(tmp_path):
    habitat = _make_habitat(tmp_path)
    _write(habitat, "first")
    outside = tmp_path / "external-private"
    outside.mkdir()
    try:
        (habitat.root / ".managed-blobs").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("This host requires additional permission to create symlinks")
    refused = habitat.act(Action(verb="write", target="regions/lab/note.txt", payload="second"))
    assert refused[0].effect_receipt is None
    assert (habitat.root / "regions/lab/note.txt").read_bytes() == b"first"
    assert list(outside.iterdir()) == []

def test_missing_preimage_preserves_current_file(tmp_path):
    habitat = _make_habitat(tmp_path)
    _write(habitat, "first")
    effect = _write(habitat, "second")
    digest = hashlib.sha256(b"first").hexdigest()
    blob_path = habitat.root / ".managed-blobs" / digest[:2] / digest
    blob_path.unlink()
    with pytest.raises(HabitatPreimageMissing):
        habitat.undo_effect(effect.journal_effect_id)
    assert (habitat.root / "regions/lab/note.txt").read_bytes() == b"second"


def test_read_alias_cannot_expose_private_preimages(tmp_path):
    habitat = _make_habitat(tmp_path)
    _write(habitat, "PRIVATE_ORIGINAL_BYTES")
    effect = _write(habitat, "second")
    digest = effect.before_digest
    alias = habitat.root / "regions/lab/alias.txt"
    try:
        alias.symlink_to(habitat.root / ".managed-blobs" / digest[:2] / digest)
    except OSError:
        pytest.skip("This host requires additional permission to create symlinks")
    assert "PRIVATE_ORIGINAL_BYTES" not in habitat.perceive("file", "regions/lab/alias.txt")
    assert habitat.poll_changes() == []


def test_poll_does_not_enumerate_private_blob_history(tmp_path, monkeypatch):
    habitat = _make_habitat(tmp_path)
    _write(habitat, "first")
    _write(habitat, "second")
    original_scandir = os.scandir

    def scandir(path):
        assert ".managed-blobs" not in Path(path).parts
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    external = habitat.root / "regions/lab/external.txt"
    external.write_text("An external observation", encoding="utf-8")
    changes = habitat.poll_changes()
    assert [change.path for change in changes] == ["regions/lab/external.txt"]


@pytest.mark.parametrize("later", [("Y", "X"), ("X",)])
def test_old_create_cannot_delete_later_same_digest(tmp_path, later):
    habitat = _make_habitat(tmp_path)
    original = _write(habitat, "X")
    for data in later:
        newest = _write(habitat, data)
    habitat = _make_habitat(tmp_path)
    path = habitat.root / "regions/lab/note.txt"
    journal_path = habitat.root / ".managed-effect-journal.jsonl"
    journal = journal_path.read_bytes()
    with pytest.raises(HabitatUndoConflict):
        habitat.undo_effect(original.journal_effect_id)
    assert path.read_bytes() == b"X"
    assert journal_path.read_bytes() == journal
    assert habitat.verify_effect_receipt(newest.to_dict()) is not None


def test_reverse_order_undo_preserves_new_write_on_retry(tmp_path):
    habitat = _make_habitat(tmp_path)
    a, b, c = [_write(habitat, value) for value in ("X", "Y", "X")]
    path = habitat.root / "regions/lab/note.txt"
    habitat = _make_habitat(tmp_path)
    habitat.undo_effect(c.journal_effect_id)
    assert path.read_bytes() == b"Y"
    habitat = _make_habitat(tmp_path)
    habitat.undo_effect(b.journal_effect_id)
    assert path.read_bytes() == b"X"
    habitat = _make_habitat(tmp_path)
    receipt = habitat.undo_effect(a.journal_effect_id)
    assert not path.exists()
    _write(habitat, "new independent work")
    journal = (habitat.root / ".managed-effect-journal.jsonl").read_bytes()
    habitat = _make_habitat(tmp_path)
    assert habitat.undo_effect(a.journal_effect_id) == receipt
    assert path.read_bytes() == b"new independent work"
    assert (habitat.root / ".managed-effect-journal.jsonl").read_bytes() == journal


@pytest.mark.parametrize("later_undo", [False, True])
def test_older_undo_preserves_uncertain_later_same_path_effect(tmp_path, monkeypatch, later_undo):
    habitat = _make_habitat(tmp_path)
    original = _write(habitat, "X")
    later = _write(habitat, "X") if later_undo else None

    def fail(name):
        if name == "before_external_effect_commit":
            raise OSError("explicit interruption after prepare")

    monkeypatch.setattr(habitat, "_failpoint", fail)
    if later_undo:
        with pytest.raises(ManagedHabitatEffectUncertain):
            habitat.undo_effect(later.journal_effect_id)
    else:
        refused = habitat.act(Action(verb="write", target="regions/lab/note.txt", payload="Y"))
        assert refused[0].effect_receipt is None
    habitat = _make_habitat(tmp_path)
    path = habitat.root / "regions/lab/note.txt"
    journal_path = habitat.root / ".managed-effect-journal.jsonl"
    assert habitat.recovery_snapshot()["prepared"] == 1
    journal = journal_path.read_bytes()
    with pytest.raises(ManagedHabitatEffectUncertain):
        habitat.undo_effect(original.journal_effect_id)
    assert path.read_bytes() == b"X"
    assert journal_path.read_bytes() == journal


def test_external_discontinuity_cannot_revive_old_creation(tmp_path):
    habitat = _make_habitat(tmp_path)
    original = _write(habitat, "X")
    path = habitat.root / "regions/lab/note.txt"
    path.write_bytes(b"outside edit")
    later = _write(habitat, "Y")
    habitat = _make_habitat(tmp_path)
    habitat.undo_effect(later.journal_effect_id)
    assert path.read_bytes() == b"outside edit"
    path.write_bytes(b"X")
    journal_path = habitat.root / ".managed-effect-journal.jsonl"
    journal = journal_path.read_bytes()
    with pytest.raises(HabitatUndoConflict):
        habitat.undo_effect(original.journal_effect_id)
    assert path.read_bytes() == b"X"
    assert journal_path.read_bytes() == journal
