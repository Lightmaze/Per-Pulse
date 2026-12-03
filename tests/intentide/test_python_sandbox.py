"""Python execution boundaries use synthetic files, never model credentials.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import uuid

import httpx
import pytest

from intentide.python_sandbox import IMAGE, MAX_INPUT_BYTES, PythonSandbox
from intentide.domain import ActionOutcomeUnknown
from intentide.store import Store


def action(path="main.py", inputs=None):
    return {"id": str(uuid.uuid4()), "name": "run_python", "status": "running",
            "arguments": {"path": path, "inputs": inputs or []}, "execution": None}


@pytest.fixture
def local_boundary(tmp_path, monkeypatch):
    monkeypatch.setattr(PythonSandbox, "_preflight", lambda self: None)
    sandbox = PythonSandbox(tmp_path)
    sandbox.available = True
    sandbox.image_id = "sha256:" + "a" * 64
    sandbox.docker = "/usr/local/bin/docker"
    return sandbox


def test_missing_local_socket_disables_execution(tmp_path):
    sandbox = PythonSandbox(tmp_path, socket_path=str(tmp_path / "absent.sock"))
    assert not sandbox.available
    assert "local Docker socket" in sandbox.unavailable_reason


def test_input_snapshot_is_confined_bounded_and_identified(local_boundary, tmp_path):
    (tmp_path / "main.py").write_text("print('initial')")
    (tmp_path / "helper.py").write_text("VALUE = 21")
    encoded, records = local_boundary._inputs({"path": "main.py", "inputs": ["helper.py"]})
    payload = json.loads(base64.b64decode(encoded))
    (tmp_path / "main.py").write_text("print('changed later')")
    assert base64.b64decode(payload["files"][0]["base64"]) == b"print('initial')"
    assert records[0]["sha256"] == hashlib.sha256(b"print('initial')").hexdigest()
    with pytest.raises(ValueError, match="inside"):
        local_boundary._inputs({"path": "../outside.py"})
    (tmp_path / "outside.py").symlink_to(Path(__file__).resolve())
    with pytest.raises(ValueError, match="inside"):
        local_boundary._inputs({"path": "outside.py"})
    (tmp_path / "large.py").write_bytes(b"x" * (MAX_INPUT_BYTES + 1))
    with pytest.raises(ValueError, match="256 KiB"):
        local_boundary._inputs({"path": "large.py"})


def test_container_configuration_has_no_host_authority(local_boundary):
    metadata = local_boundary._identity(action())
    config = local_boundary._config(metadata, "x" * 100_000)
    host = config["HostConfig"]
    assert config["Image"] == local_boundary.image_id
    assert metadata["image_ref"] == IMAGE
    assert config["User"] == "65534:65534"
    assert host["Mounts"] == []
    assert host["NetworkMode"] == "none"
    assert host["Runtime"] == "runsc"
    assert host["ReadonlyRootfs"]
    assert host["CapDrop"] == ["ALL"]
    assert host["SecurityOpt"] == ["no-new-privileges:true"]
    assert host["LogConfig"]["Type"] == "none"
    assert max(map(len, config["Cmd"][5:])) <= 32768
    assert {entry.split("=", 1)[0] for entry in config["Env"]} == {"PATH", "HOME", "TMPDIR", "LANG"}


@pytest.mark.asyncio
async def test_never_started_container_is_not_a_successful_test(local_boundary, monkeypatch):
    class FinishedCLI:
        stdout = asyncio.StreamReader()
        stderr = asyncio.StreamReader()

        async def wait(self):
            return 1

    process = FinishedCLI()
    process.stdout.feed_eof()
    process.stderr.feed_data(b"The container could not start.\n")
    process.stderr.feed_eof()

    async def inspect(*args):
        return {"State": {"Status": "created", "Running": False, "ExitCode": 0,
                          "StartedAt": "0001-01-01T00:00:00Z", "Error": "start failed"}}

    monkeypatch.setattr(local_boundary, "_inspect", inspect)
    partial = {"exit_code": None}
    with pytest.raises(ValueError, match="could not be confirmed"):
        await local_boundary._collect(None, {"container_id": "a" * 64}, process, partial)
    assert partial["stderr"] == "The container could not start.\n"
    assert partial["exit_code"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("foreign_owner", [False, True])
async def test_unconfirmed_cleanup_blocks_python_without_deleting_foreign_container(local_boundary, monkeypatch,
                                                                                  foreign_owner):
    item = action()
    metadata = local_boundary._identity(item)
    metadata.update(container_id="b" * 64, phase="created")
    item["execution"] = metadata
    deletes = []

    def handler(request):
        if request.method == "DELETE":
            deletes.append(request.url.path)
            return httpx.Response(500, json={"message": "Synthetic cleanup failure"})
        return httpx.Response(200, json={
            "Id": metadata["container_id"], "Image": metadata["image_id"], "Name": "/" + metadata["name"],
            "Config": {"Labels": {"intentide.owner": "foreign" if foreign_owner else metadata["owner"],
                                  "intentide.action": uuid.UUID(item["id"]).hex,
                                  "intentide.backend": "docker-runsc"}},
        })

    monkeypatch.setattr(local_boundary, "_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://docker"))
    saved = []
    await local_boundary.reconcile([item], lambda identity, value: saved.append(value))
    assert not local_boundary.available
    assert saved[-1]["cleanup_pending"]
    assert saved[-1]["phase"] == "cleanup_unknown"
    assert bool(deletes) is not foreign_owner
    with pytest.raises(ValueError, match="cleaned up"):
        await local_boundary.run(action(), lambda *args: None)


@pytest.mark.asyncio
async def test_lost_create_acknowledgement_retains_cleanup_pending(local_boundary, tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("print('synthetic')\n")

    def handler(request):
        if request.method == "POST":
            raise httpx.ReadTimeout("Synthetic lost create acknowledgement", request=request)
        return httpx.Response(404)

    monkeypatch.setattr(local_boundary, "_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://docker"))
    records = []
    with pytest.raises(ActionOutcomeUnknown) as caught:
        await local_boundary.run(action(), lambda identity, value: records.append(value))
    assert records[-1]["container_id"] is None
    assert records[-1]["phase"] == "cleanup_unknown"
    assert records[-1]["cleanup_pending"]
    assert caught.value.result["termination_reason"] == "cleanup_unknown"
    assert not local_boundary.available


@pytest.mark.asyncio
async def test_final_recording_failure_preserves_completed_output(local_boundary, tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("print('completed')\n")
    monkeypatch.setattr(local_boundary, "_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(201, json={"Id": "c" * 64})),
        base_url="http://docker"))

    class FinishedProcess:
        returncode = 0

        async def wait(self):
            return 0

    async def spawn(*args, **kwargs):
        return FinishedProcess()

    async def collect(*args):
        return {"exit_code": 0, "stdout": "completed\n", "stderr": "", "truncated": False,
                "termination_reason": None}

    async def cleanup(*args):
        return True

    def record(identity, metadata):
        if metadata["phase"] == "cleaned":
            raise RuntimeError("Synthetic durable write failure")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(local_boundary, "_collect", collect)
    monkeypatch.setattr(local_boundary, "_cleanup", cleanup)
    with pytest.raises(ActionOutcomeUnknown) as caught:
        await local_boundary.run(action(), record)
    assert caught.value.result["exit_code"] == 0
    assert caught.value.result["stdout"] == "completed\n"
    assert caught.value.result["termination_reason"] == "recording_error"
    assert not local_boundary.available


@pytest.mark.asyncio
async def test_real_sandbox_runs_frozen_multifile_inputs_and_persists_identity_before_start(tmp_path, monkeypatch):
    root = tmp_path / "materials"
    root.mkdir()
    (root / "tests").mkdir()
    main = root / "tests" / "main.py"
    main.write_text("""import os, sqlite3, sys
from helper import VALUE
from sibling import OTHER
assert 'INTENTIDE_SYNTHETIC_CANARY' not in os.environ
db=sqlite3.connect('/work/test.db')
db.execute('create table sample(value)')
db.execute('insert into sample values (1)')
db.rollback()
assert db.execute('select count(*) from sample').fetchone()[0] == 0
db.close()
print('answer=' + str(VALUE + OTHER))
print('stderr-is-retained', file=sys.stderr)
""")
    (root / "helper.py").write_text("VALUE = 21\n")
    (root / "tests" / "sibling.py").write_text("OTHER = 21\n")
    monkeypatch.setenv("INTENTIDE_SYNTHETIC_CANARY", "synthetic, not a credential")
    sandbox = PythonSandbox(root)
    if not sandbox.available:
        pytest.skip(sandbox.unavailable_reason)
    store = Store(tmp_path / "test.db")
    item = action("tests/main.py", ["helper.py", "tests/sibling.py"])
    store.commit(store.load(), actions=[{key: value for key, value in item.items() if key not in {"status", "execution"}}])
    store.transition_action(item["id"], "running")
    phases = []

    def record(identity, metadata):
        result = store.record_execution(identity, metadata)
        phases.append(metadata["phase"])
        if metadata["phase"] == "created":
            with httpx.Client(transport=httpx.HTTPTransport(uds=sandbox.socket_path),
                              base_url="http://docker", trust_env=False, timeout=3) as client:
                info = client.get("/containers/" + metadata["container_id"] + "/json").json()
            assert info["State"]["Status"] == "created"
            assert not info["State"]["Running"]
            main.write_text("raise AssertionError('The host file changed after the snapshot')\n")
        return result

    try:
        result = await sandbox.run(item, record)
        assert result["exit_code"] == 0
        assert result["stdout"] == "answer=42\n"
        assert result["stderr"] == "stderr-is-retained\n"
        assert result["termination_reason"] is None
        assert not result["truncated"]
        assert phases == ["intent", "created", "cleaned"]
        assert len(result["inputs"]) == 3
        assert not store.action(item["id"])["execution"]["cleanup_pending"]
        assert not (root / "test.db").exists()
        store.transition_action(item["id"], "succeeded", result)
        assert store.action(item["id"])["result"] == result
    finally:
        store.close()


@pytest.mark.asyncio
async def test_real_sandbox_preserves_nonzero_exit(tmp_path):
    (tmp_path / "failure.py").write_text("import sys\nprint('actual failure', file=sys.stderr)\nraise SystemExit(7)\n")
    sandbox = PythonSandbox(tmp_path)
    if not sandbox.available:
        pytest.skip(sandbox.unavailable_reason)
    records = []
    result = await sandbox.run(action("failure.py"), lambda identity, value: records.append(value))
    assert result["exit_code"] == 7
    assert result["stderr"] == "actual failure\n"
    assert records[-1]["phase"] == "cleaned"
    assert not records[-1]["cleanup_pending"]


@pytest.mark.asyncio
async def test_real_double_cancellation_finishes_cleanup_and_retains_output(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("import time\nprint('before cancellation', flush=True)\ntime.sleep(60)\n")
    sandbox = PythonSandbox(tmp_path)
    if not sandbox.available:
        pytest.skip(sandbox.unavailable_reason)
    observed, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_collect, original_cleanup = sandbox._collect, sandbox._cleanup

    async def collect(client, metadata, process, partial):
        reader = process.stdout
        received = bytearray()

        class ObservedReader:
            async def read(self, size):
                # Exercise real stream fragmentation, and cancel only after
                # every byte asserted below has reached the collector. A print
                # call may deliver its text and newline in separate reads.
                data = await reader.read(min(size, 3))
                received.extend(data)
                if b"before cancellation\n" in received:
                    observed.set()
                return data

        process.stdout = ObservedReader()
        return await original_collect(client, metadata, process, partial)

    async def cleanup(client, metadata):
        cleaning.set()
        await release.wait()
        return await original_cleanup(client, metadata)

    monkeypatch.setattr(sandbox, "_collect", collect)
    monkeypatch.setattr(sandbox, "_cleanup", cleanup)
    records = []
    task = asyncio.create_task(sandbox.run(action(), lambda identity, value: records.append(value)))
    try:
        async with asyncio.timeout(20):
            await observed.wait()
            task.cancel()
            await cleaning.wait()
            task.cancel()  # Stop followed immediately by host shutdown.
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert records[-1]["phase"] == "cleaned"
        assert not records[-1]["cleanup_pending"]
        assert records[-1]["partial_result"]["stdout"] == "before cancellation\n"
        assert records[-1]["partial_result"]["termination_reason"] == "cancelled"
        assert sandbox.available
        async with sandbox._client() as client:
            assert (await client.get("/containers/" + records[-1]["container_id"] + "/json")).status_code == 404
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
