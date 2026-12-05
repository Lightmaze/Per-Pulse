"""Check the actual release archives and write their SHA-256 checksums.

Run after building the client and distributions. Uses only the standard library.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import argparse
from configparser import ConfigParser
from email.parser import BytesParser
import hashlib
from pathlib import Path, PurePosixPath
import re
import tarfile
import tomllib
import zipfile


def check_paths(names: list[str]) -> None:
    for name in names:
        path = PurePosixPath(name)
        assert not path.is_absolute() and ".." not in path.parts, name
        assert not any(
            part in {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"}
            or part.startswith(".env")
            for part in path.parts
        ), f"Local/private file in distribution: {name}"
        assert not name.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3",
                                  ".jsonl", ".pyc", ".pem", ".key", ".p12")), name


def check_source_paths(read, names: set[str], prefix: str) -> None:
    """Only these exact public synthetic TLS bytes may accompany source tests."""
    fixtures = {
        prefix + "tests/fixtures/web_tls/cert.pem": "5f91ebfaaa08a8231e7c550f55329c3c981d2108cff42dfc9036ff81b291909d",
        prefix + "tests/fixtures/web_tls/key.pem": "4a2ec18c3606e562b460d177d63ed9267f900c41998d927d57a7635f063fca81",
    }
    check_paths([prefix.rstrip("/")])
    check_paths([name for name in names if name not in fixtures])
    for name, digest in fixtures.items():
        assert name in names, f"Missing public TLS fixture: {name}"
        assert hashlib.sha256(read(name)).hexdigest() == digest, f"Changed public TLS fixture: {name}"


def check_client(read, names: set[str], prefix: str, entry: str = "index.html",
                 required_notices: tuple[str, ...] = ("react-markdown", "remark-gfm")) -> None:
    assert prefix + entry in names, f"Missing client entry point: {prefix + entry}"
    html = read(prefix + entry).decode("utf-8")
    assert '<div id="root"></div>' in html, "Missing client entry point"
    assets = re.findall(r'(?:src|href)="(/assets/[^"?#]+)"', html)
    assert any(asset.endswith(".js") for asset in assets), "Missing compiled JavaScript"
    assert any(asset.endswith(".css") for asset in assets), "Missing compiled CSS"
    for asset in assets:
        name = prefix + asset.lstrip("/")
        assert name in names and len(read(name)) > 100, f"Missing/empty client asset: {name}"
    assert prefix + "THIRD_PARTY_NOTICES.txt" in names, f"Missing bundled licenses: {prefix}"
    notices = read(prefix + "THIRD_PARTY_NOTICES.txt")
    for package in required_notices:
        assert (package + " ").encode() in notices, f"Missing bundled license: {package}"
    assert b"Permission is hereby granted" in notices, "Missing bundled licenses"


def check_console_scripts(scripts: dict[str, str]) -> None:
    for command, target in {"per-pulse": "per_pulse.cli:main", "intentide": "intentide.cli:main"}.items():
        assert scripts.get(command) == target, f"Missing/incorrect console script: {command}"


def verify(directory: Path, version: str) -> list[Path]:
    wheels = list(directory.glob("*.whl"))
    sources = list(directory.glob("*.tar.gz"))
    assert len(wheels) == len(sources) == 1, "Expected one wheel and one source archive"
    wheel, source = wheels[0], sources[0]
    assert wheel.name == f"per_pulse-{version}-py3-none-any.whl", wheel.name
    assert source.name == f"per_pulse-{version}.tar.gz", source.name
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        check_paths(list(names))
        for package in ("per_pulse", "pulse_system", "pulse_harness", "intentide"):
            assert f"{package}/__init__.py" in names, f"Missing package: {package}"
        for module in ("intentide/cli.py", "intentide/__main__.py"):
            assert module in names, f"Missing CLI module: {module}"
        assert "pulse_harness/core/secrets.py" in names, "Missing runtime module"
        assert not any(name.startswith(("research/", "tests/", "per_pulse_research/")) for name in names)
        metadata = BytesParser().parsebytes(archive.read(f"per_pulse-{version}.dist-info/METADATA"))
        assert metadata["Name"] == "per-pulse" and metadata["Version"] == version
        entry_points = f"per_pulse-{version}.dist-info/entry_points.txt"
        assert entry_points in names, "Missing console script metadata"
        parser = ConfigParser()
        parser.read_string(archive.read(entry_points).decode("utf-8"))
        check_console_scripts(dict(parser["console_scripts"]) if parser.has_section("console_scripts") else {})
        for license_name in ("LICENSE", "NOTICE"):
            assert any(name.endswith("/licenses/" + license_name) for name in names), license_name
        check_client(archive.read, names, "per_pulse/static/")
        check_client(archive.read, names, "intentide/static/", "intentide.html", ("react-markdown",))
    with tarfile.open(source, "r:gz") as archive:
        raw_names = archive.getnames()
        assert len(raw_names) == len(set(raw_names)), "Duplicate source archive paths"
        names = set(raw_names)
        assert all(member.isfile() or member.isdir() for member in archive.getmembers()), "Archive has links/devices"
        prefix = f"per_pulse-{version}/"
        assert all(name.startswith(prefix) for name in names), "Unexpected source archive root"
        def read(name: str) -> bytes:
            handle = archive.extractfile(name)
            assert handle is not None, name
            return handle.read()
        check_source_paths(read, names, prefix)
        for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE", "SECURITY.md",
                     "CHANGELOG.md", "CONTRIBUTING.md", "scripts/verify_distribution.py",
                     f"docs/releases/v{version}.md"):
            assert prefix + name in names, f"Missing source documentation: {name}"
        source_config = tomllib.loads(read(prefix + "pyproject.toml").decode("utf-8"))
        assert source_config["project"]["version"] == version
        check_console_scripts(source_config["project"].get("scripts", {}))
        for module in ("__init__.py", "cli.py", "__main__.py"):
            assert prefix + "src/intentide/" + module in names, f"Missing Intentide source: {module}"
        check_client(read, names, prefix + "web/dist/")
        check_client(read, names, prefix + "web/intentide-dist/", "intentide.html", ("react-markdown",))
    files = [wheel, source]
    checksums = []
    for path in files:
        with path.open("rb") as handle:
            checksums.append(f"{hashlib.file_digest(handle, 'sha256').hexdigest()}  {path.name}\n")
    (directory / "SHA256SUMS").write_text("".join(checksums), encoding="utf-8")
    return files


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=Path("dist"))
    args = parser.parse_args()
    config = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    version = config["project"]["version"]
    for path in verify(args.directory, version):
        print(f"Verified {path.name} ({path.stat().st_size:,} bytes)")
    print("Wrote SHA256SUMS")
