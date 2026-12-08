"""Continue an actual offline World across two isolated wheel installations.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import argparse
from importlib.metadata import version
import json
from pathlib import Path
import sys
import tomllib

from installed_wheel_smoke import run_workspace


def require_installed_version(phase: str, installed_version: str, project_file: Path) -> None:
    # The historical seed is pinned by the release workflow's published checksum.
    # The resume wheel must match the source checkout being packaged, not the
    # previous release number or the wheel's own self-reported version.
    expected = "0.1.0a43"
    if phase == "resume":
        with project_file.open("rb") as project:
            expected = tomllib.load(project)["project"]["version"]
    assert installed_version == expected, (
        f"{phase}: expected Per Pulse {expected}, installed {installed_version}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("seed", "resume"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    root = args.directory.resolve() / "upgrade-world"
    receipt = args.directory.resolve() / "upgrade-receipt.json"
    installed_version = version("per-pulse")
    assert sys.prefix != sys.base_prefix, "Use the isolated installed wheel"
    require_installed_version(
        args.phase, installed_version, Path(__file__).resolve().parents[2] / "pyproject.toml",
    )
    if args.phase == "seed":
        assert not root.exists() and not receipt.exists()
        expected = run_workspace(root, example=False, fake_provider=False, exercise=True)
        assert (root / "world.db").is_file()
        run_workspace(root, example=False, fake_provider=False, expected=expected)
        receipt.write_text(json.dumps(expected), encoding="utf-8")
        print("Published a43: created and restarted sourced Home/Work history.")
    else:
        assert (root / "world.db").is_file()
        expected = json.loads(receipt.read_text(encoding="utf-8"))
        run_workspace(root, example=False, fake_provider=False, expected=expected)
        continued = run_workspace(
            root, example=False, fake_provider=False, expected=expected,
            continue_after_restore=True,
        )
        assert len(continued["homeMessageIds"]) == len(expected["homeMessageIds"]) + 1
        run_workspace(root, example=False, fake_provider=False, expected=continued)
        print(f"Installed {installed_version}: original World and Work continued, sourced return persisted after restart.")


if __name__ == "__main__":
    main()
