"""Check static imports at the Harness package boundary.

New Harness code imports lower-level contracts rather than ``pulse_system``
or ``per_pulse``. The existing Pi compatibility import is allowed explicitly.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""

from __future__ import annotations

import ast
from pathlib import Path
import sys


FORBIDDEN_IMPORTS_IN_HARNESS = ("pulse_system", "per_pulse")
# Single pre-existing legacy Pi bridge grandfathered; zero new violations allowed.
LEGACY_PI_PATH = "pulse_harness/adapters/pi/adapter.py"
LEGACY_PI_MODULE = "pulse_system.agent.harness.pi"


def check_harness_purity(src_root: Path) -> list[str]:
    violations: list[str] = []
    harness_root = src_root / "pulse_harness"
    if not harness_root.is_dir():
        raise FileNotFoundError(f"Harness source directory is missing: {harness_root}")
    for py_file in sorted(harness_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        rel = py_file.relative_to(src_root)
        legacy_allowed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top in FORBIDDEN_IMPORTS_IN_HARNESS:
                        violations.append(f"{rel}:{node.lineno}: forbidden import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".", 1)[0]
                if top in FORBIDDEN_IMPORTS_IN_HARNESS:
                    if (not legacy_allowed and rel.as_posix() == LEGACY_PI_PATH
                            and node.module == LEGACY_PI_MODULE
                            and len(node.names) == 1
                            and node.names[0].name == "PiHarnessRuntime"):
                        legacy_allowed = True
                        continue
                    violations.append(f"{rel}:{node.lineno}: forbidden import from {node.module}")
    return violations


def main() -> int:
    src_root = Path(__file__).resolve().parents[1] / "src"
    violations = check_harness_purity(src_root)
    if violations:
        for line in violations:
            print(line, file=sys.stderr)
        return 1
    print("OK: pulse_harness boundary purity verified (0 violations).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
