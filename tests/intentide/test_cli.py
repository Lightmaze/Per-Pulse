"""Exercise host ownership and the console boundary without model credentials."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import httpx
import pytest
from fastapi.testclient import TestClient

from intentide import cli
from intentide.store import Store


SOURCE = Path(__file__).resolve().parents[2] / "src"
SYNTHETIC_SECRET = "synthetic-test-credential-must-not-be-printed"


@pytest.fixture(autouse=True)
def sandbox_roots(monkeypatch):
    """CLI tests describe an unavailable backend without probing the host daemon."""
    roots = []

    class UnavailableSandbox:
        available = False
        unavailable_reason = "The synthetic test host has no Python sandbox."

        def __init__(self, root):
            roots.append(root)

    monkeypatch.setattr("intentide.python_sandbox.PythonSandbox", UnavailableSandbox)
    return roots


def isolated_python(tmp_path: Path, *arguments: str, extra_env: dict[str, str] | None = None):
    # Construct a fresh environment; never inherit or inspect real credentials.
    environment = {"PYTHONPATH": str(SOURCE), "HOME": str(tmp_path),
                   "PATH": "/usr/bin:/bin", "PYTHONIOENCODING": "utf-8"}
    environment.update(extra_env or {})
    return subprocess.run([sys.executable, *arguments], cwd=tmp_path, env=environment,
                          capture_output=True, text=True, timeout=15)


@pytest.mark.skipif(sys.platform == "win32", reason="The host currently uses a POSIX file lock")
def test_host_lock_excludes_another_process_and_releases(tmp_path):
    lock = tmp_path / "subject" / "host.lock"
    contender = """
from pathlib import Path
import sys
from intentide.cli import host_lock
try:
    with host_lock(Path(sys.argv[1])):
        print('acquired')
except RuntimeError as error:
    print(str(error), file=sys.stderr)
    raise SystemExit(1)
"""
    with cli.host_lock(lock):
        rejected = isolated_python(tmp_path, "-c", contender, str(lock))
        assert rejected.returncode == 1
        assert "already running" in rejected.stderr
        assert "acquired" not in rejected.stdout
    acquired = isolated_python(tmp_path, "-c", contender, str(lock))
    assert acquired.returncode == 0, acquired.stderr
    assert acquired.stdout.strip() == "acquired"


@pytest.mark.parametrize("environment", [
    {"INTENTIDE_MODEL": "synthetic-model"},  # Missing key.
    {"OPENAI_API_KEY": SYNTHETIC_SECRET},  # Missing model.
    {"OPENAI_API_KEY": SYNTHETIC_SECRET, "INTENTIDE_MODEL": "   "},
])
def test_unconfigured_serve_opens_paused_workspace_without_model_calls(tmp_path, environment, monkeypatch, capsys, sandbox_roots):
    data = tmp_path / "subject"
    # Replace the environment mapping instead of reading the host's credentials.
    monkeypatch.setattr(cli.os, "environ", {"HOME": str(tmp_path), **environment})
    calls = []

    async def forbidden_model_request(self, context, tools):
        calls.append(context)
        raise AssertionError("An unconfigured workspace must not start model work")

    monkeypatch.setattr(cli.UnconfiguredProvider, "respond", forbidden_model_request)
    servers = []

    def serve_without_socket(app, **kwargs):
        servers.append(kwargs)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            response = client.get("/api/state")
            assert response.status_code == 200
            snapshot = response.json()
            assert snapshot["runtime_running"]
            assert not snapshot["model_running"]
            assert snapshot["subject"]["mode"] == "paused"
            assert snapshot["subject"]["cycles"] == 0
            assert snapshot["capabilities"]["python_execution"] == {
                "available": False, "reason": "The synthetic test host has no Python sandbox.",
            }
            assert "Configure an OpenAI API key and an explicit Intentide model" in snapshot["subject"]["last_error"]
            accepted = client.post("/api/message", json={"text": "Read this when model access is ready."})
            assert accepted.status_code == 200
            assert accepted.json()["mode"] == "paused"

    monkeypatch.setattr("uvicorn.run", serve_without_socket)
    assert cli.main(["serve", "--data-dir", str(data)]) == 0
    assert len(servers) == 1
    assert calls == []
    assert sandbox_roots == [data / "materials"]
    output = capsys.readouterr()
    assert "Traceback" not in output.err + output.out
    assert SYNTHETIC_SECRET not in output.err + output.out
    reopened = Store(data / "world.db")
    try:
        assert reopened.load()["mode"] == "paused"
        assert reopened.load()["cycles"] == 0
        assert any(event["kind"] == "human.message" for event in reopened.events())
        assert SYNTHETIC_SECRET not in json.dumps(reopened.events())
    finally:
        reopened.close()


def install_mock_http(monkeypatch, handler):
    client_type = httpx.Client

    def client(**kwargs):
        return client_type(**kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(cli.httpx, "Client", client)


def test_status_reads_existing_host_without_model_setup(monkeypatch, capsys):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"subject": {"mode": "sleeping", "cycles": 12}})

    install_mock_http(monkeypatch, handler)
    assert cli.main(["status", "--url", "http://intentide.test:3000"]) == 0
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert str(requests[0].url) == "http://intentide.test:3000/api/state"
    assert json.loads(capsys.readouterr().out)["subject"] == {"mode": "sleeping", "cycles": 12}


def test_message_preserves_user_text_and_returns_receipt(monkeypatch, capsys):
    text = "Keep reading this material.\n然后告诉我新的发现。"
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"accepted": True, "revision": 8})

    install_mock_http(monkeypatch, handler)
    assert cli.main(["message", text, "--url", "http://intentide.test:3000"]) == 0
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert requests[0].url.path == "/api/message"
    assert json.loads(requests[0].content) == {"text": text}
    assert json.loads(capsys.readouterr().out) == {"accepted": True, "revision": 8}


def test_http_failure_has_no_traceback_or_response_body(monkeypatch, capsys):
    install_mock_http(monkeypatch, lambda request: httpx.Response(
        503, json={"private_detail": SYNTHETIC_SECRET},
    ))
    assert cli.main(["status", "--url", "http://intentide.test:3000"]) == 1
    output = capsys.readouterr()
    assert "503" in output.err
    assert "Traceback" not in output.err
    assert SYNTHETIC_SECRET not in output.err + output.out
