"""The installed upgrade gate must track the exact candidate version.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from pathlib import Path
import runpy

import pytest


@pytest.mark.parametrize(
    "phase, candidate, installed, accepted",
    [
        ("seed", "0.1.0a45", "0.1.0a43", True),
        ("seed", "0.1.0a45", "0.1.0a44", False),
        ("resume", "0.1.0a44", "0.1.0a44", True),
        ("resume", "0.1.0a45", "0.1.0a45", True),
        ("resume", "0.1.0a45", "0.1.0a44", False),
        ("resume", "0.1.0a45", "0.1.0a46", False),
    ],
)
def test_installed_upgrade_version(monkeypatch, tmp_path, phase, candidate, installed, accepted):
    release = Path(__file__).resolve().parents[1] / "release"
    monkeypatch.syspath_prepend(str(release))
    check = runpy.run_path(str(release / "installed_upgrade.py"))["require_installed_version"]
    project = tmp_path / "pyproject.toml"
    project.write_text(f'[project]\nversion = "{candidate}"\n', encoding="utf-8")
    if accepted:
        check(phase, installed, project)
    else:
        expected = "0.1.0a43" if phase == "seed" else candidate
        with pytest.raises(AssertionError) as error:
            check(phase, installed, project)
        assert str(error.value) == f"{phase}: expected Per Pulse {expected}, installed {installed}"


@pytest.mark.parametrize("seed, installed, accepted", [
    ("0.1.0a43", "0.1.0a44", False),
    ("0.1.0a44", "0.1.0a43", False),
    ("0.1.0a44", "0.1.0a44", True),
    ("0.1.0a44", "0.1.0a45", False),
])
def test_selected_seed_version(monkeypatch, tmp_path, seed, installed, accepted):
    release = Path(__file__).resolve().parents[1] / "release"
    monkeypatch.syspath_prepend(str(release))
    check = runpy.run_path(str(release / "installed_upgrade.py"))["require_installed_version"]
    project = tmp_path / "pyproject.toml"
    project.write_text('[project]\nversion = "0.1.0a45"\n', encoding="utf-8")
    if accepted:
        check("seed", installed, project, seed)
    else:
        with pytest.raises(AssertionError):
            check("seed", installed, project, seed)
    check("resume", "0.1.0a45", project, seed)
    with pytest.raises(AssertionError):
        check("resume", "0.1.0a44", project, seed)


@pytest.mark.parametrize("seed", ["0.1.0a43", "0.1.0a44"])
def test_seed_receipt_binds_world_to_published_version(monkeypatch, tmp_path, seed):
    import json

    release = Path(__file__).resolve().parents[1] / "release"
    monkeypatch.syspath_prepend(str(release))
    load = runpy.run_path(str(release / "installed_upgrade.py"))["load_seed_receipt"]
    receipt = tmp_path / "upgrade-receipt.json"
    workspace = {"homeMessageIds": ["first", "second"]}
    receipt.write_text(json.dumps({"seedVersion": seed, "workspace": workspace}), encoding="utf-8")
    assert load(receipt, seed) == workspace
    other = "0.1.0a43" if seed == "0.1.0a44" else "0.1.0a44"
    with pytest.raises(AssertionError):
        load(receipt, other)
