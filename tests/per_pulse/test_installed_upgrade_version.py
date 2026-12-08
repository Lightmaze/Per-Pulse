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
