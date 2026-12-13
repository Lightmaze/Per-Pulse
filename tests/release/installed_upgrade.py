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


SEED_VERSIONS = ("0.1.0a43", "0.1.0a44")


def require_installed_version(
    phase: str, installed_version: str, project_file: Path,
    seed_version: str = SEED_VERSIONS[0],
) -> None:
    # The historical seed is pinned by the release workflow's published checksum.
    # The resume wheel must match the source checkout being packaged, not the
    # previous release number or the wheel's own self-reported version.
    assert seed_version in SEED_VERSIONS, seed_version
    expected = seed_version
    if phase == "resume":
        with project_file.open("rb") as project:
            expected = tomllib.load(project)["project"]["version"]
    assert installed_version == expected, (
        f"{phase}: expected Per Pulse {expected}, installed {installed_version}"
    )


def load_seed_receipt(receipt: Path, seed_version: str) -> dict:
    saved = json.loads(receipt.read_text(encoding="utf-8"))
    assert saved["seedVersion"] == seed_version, (
        f"Expected seed {seed_version}, receipt belongs to {saved['seedVersion']}"
    )
    return saved["workspace"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("seed", "resume"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--seed-version", choices=SEED_VERSIONS, default=SEED_VERSIONS[0])
    args = parser.parse_args()
    root = args.directory.resolve() / "upgrade-world"
    receipt = args.directory.resolve() / "upgrade-receipt.json"
    installed_version = version("per-pulse")
    assert sys.prefix != sys.base_prefix, "Use the isolated installed wheel"
    require_installed_version(
        args.phase, installed_version, Path(__file__).resolve().parents[2] / "pyproject.toml",
        args.seed_version,
    )
    if args.phase == "seed":
        assert not root.exists() and not receipt.exists()
        expected = run_workspace(root, example=False, fake_provider=False, exercise=True)
        assert (root / "world.db").is_file()
        run_workspace(root, example=False, fake_provider=False, expected=expected)
        receipt.write_text(json.dumps({
            "seedVersion": args.seed_version, "workspace": expected,
        }), encoding="utf-8")
        print(f"Published {args.seed_version}: created and restarted sourced Home/Work history.")
    else:
        assert (root / "world.db").is_file()
        expected = load_seed_receipt(receipt, args.seed_version)
        run_workspace(root, example=False, fake_provider=False, expected=expected)
        continued = run_workspace(
            root, example=False, fake_provider=False, expected=expected,
            continue_after_restore=True,
        )
        assert len(continued["homeMessageIds"]) == len(expected["homeMessageIds"]) + 1
        run_workspace(root, example=False, fake_provider=False, expected=continued)
        print(f"Published {args.seed_version} -> installed {installed_version}: "
              "original World and Work continued, sourced return persisted after restart.")


if __name__ == "__main__":
    main()
