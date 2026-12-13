"""The existing Pi import is the only static reverse dependency allowed.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from pathlib import Path

import pytest

from scripts.check_modular_boundaries import check_harness_purity


def test_actual_harness_has_no_new_reverse_imports():
    assert check_harness_purity(Path(__file__).resolve().parents[2] / "src") == []


def test_guard_rejects_new_imports_inside_legacy_bridge(tmp_path):
    path = tmp_path / "pulse_harness/adapters/pi/adapter.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "from pulse_system.agent.harness.pi import PiHarnessRuntime\n"
        "from pulse_system.agent.harness.pi import NewRuntime\n"
        "import per_pulse\n", encoding="utf-8",
    )
    violations = check_harness_purity(tmp_path)
    assert len(violations) == 2
    assert any("from pulse_system.agent.harness.pi" in line for line in violations)
    assert any("import per_pulse" in line for line in violations)


def test_guard_rejects_missing_source_tree(tmp_path):
    with pytest.raises(FileNotFoundError):
        check_harness_purity(tmp_path)
