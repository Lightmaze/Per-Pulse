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
    # With no admitted container ID, only an inert late create is possible.
    # Keep watching its name without preventing independent experiments.
    assert local_boundary.available


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "body", "rejected"), [
    (500, {}, False), (201, {}, False), (201, {"Id": 7}, False), (201, [], False),
    (400, {}, True), (404, {}, True), (409, {}, True),
])
async def test_create_response_only_settles_definite_rejection(local_boundary, tmp_path, monkeypatch,
                                                            status, body, rejected):
    (tmp_path / "main.py").write_text("print('synthetic')\n")

    def handler(request):
        return httpx.Response(status, json=body) if request.method == "POST" else httpx.Response(404)

    monkeypatch.setattr(local_boundary, "_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://docker"))
    records = []
    with pytest.raises(ValueError if rejected else ActionOutcomeUnknown):
        await local_boundary.run(action(), lambda identity, value: records.append(value))
    assert records[-1]["container_id"] is None
    assert records[-1]["create_rejected"] is rejected
    assert records[-1]["cleanup_pending"] is not rejected
    assert records[-1]["phase"] == ("cleaned" if rejected else "cleanup_unknown")
    assert local_boundary.available


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery", ["next-run", "restart", "cancelled-maintenance"])
async def test_delayed_create_survives_absent_recovery_and_is_cleaned_before_new_work(
        local_boundary, tmp_path, monkeypatch, recovery):
    """Real SQLite reopen with an explicitly delayed Docker protocol fixture."""
    (tmp_path / "main.py").write_text("print('next experiment')\n")
    old, new = action(), action()
    old_metadata = local_boundary._identity(old)
    old_metadata.update(version=1, phase="cleanup_unknown", input_sha256={"main.py": "d" * 64})
    path = tmp_path / "subject.sqlite3"
    store = Store(path)
    store.commit(store.load(), actions=[{key: value for key, value in old.items()
                                       if key not in {"status", "execution"}}])
    store.transition_action(old["id"], "running")
    store.record_execution(old["id"], old_metadata)
    old_result = {"reason": "The create response was lost"}
    store.transition_action(old["id"], "outcome_unknown", old_result)
    store.close()
    store = Store(path)
    containers, requests, starts = {}, [], []
    old_id, new_id = "b" * 64, "c" * 64
    maintenance_started = asyncio.Event()
    hold_maintenance = False

    def info(identity, name, labels):
        return {"Id": identity, "Name": "/" + name, "Image": local_boundary.image_id,
                "Config": {"Labels": labels},
                "State": {"Status": "created", "Running": False, "StartedAt": "0001-01-01T00:00:00Z", "ExitCode": 0}}

    async def handler(request):
        requests.append((request.method, request.url.path))
        if hold_maintenance and request.method == "GET" and request.url.path == "/containers/" + old_metadata["name"] + "/json":
            maintenance_started.set()
            await asyncio.Event().wait()
        if request.method == "POST" and request.url.path == "/containers/create":
            config = json.loads(request.content)
            containers[new_id] = info(new_id, request.url.params["name"], config["Labels"])
            return httpx.Response(201, json={"Id": new_id})
        key = request.url.path.split("/")[2]
        found = next((value for value in containers.values()
                      if key in {value["Id"], value["Name"][1:]}), None)
        if request.method == "DELETE":
            if found:
                del containers[found["Id"]]
            return httpx.Response(204)
        return httpx.Response(200, json=found) if found else httpx.Response(404)

    def client():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://docker")

    class FinishedProcess:
        returncode = 0

        def __init__(self):
            self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
            self.stdout.feed_data(b"next experiment\n")
            self.stdout.feed_eof()
            self.stderr.feed_eof()

        async def wait(self):
            return 0

    async def spawn(*argv, **kwargs):
        identity = argv[-1]
        starts.append(identity)
        containers[identity]["State"].update(Status="exited", StartedAt="2026-12-03T00:00:00Z")
        return FinishedProcess()

    monkeypatch.setattr(local_boundary, "_client", client)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    try:
        await local_boundary.reconcile(store.pending_execution_cleanup(), store.record_execution)
        assert requests == [("GET", "/containers/" + old_metadata["name"] + "/json")]
        assert store.pending_execution_cleanup()[0]["id"] == old["id"]
        assert store.action(old["id"])["execution"]["phase"] == "cleanup_unknown"
        assert local_boundary.available
        if recovery == "cancelled-maintenance":
            interrupted = action()
            store.commit(store.load(), actions=[{key: value for key, value in interrupted.items()
                                               if key not in {"status", "execution"}}])
            store.transition_action(interrupted["id"], "running")
            hold_maintenance = True
            task = asyncio.create_task(local_boundary.run(interrupted, store.record_execution))
            try:
                async with asyncio.timeout(3):
                    await maintenance_started.wait()
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
            finally:
                hold_maintenance = False
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            store.transition_action(interrupted["id"], "outcome_unknown", {"reason": "Cancelled during maintenance"})
            assert store.action(interrupted["id"])["execution"] is None
            assert starts == []
            assert store.pending_execution_cleanup()[0]["id"] == old["id"]
        # The daemon finishes the old create only after recovery observed 404.
        containers[old_id] = info(old_id, old_metadata["name"], {
            "intentide.owner": old_metadata["owner"], "intentide.action": uuid.UUID(old["id"]).hex,
            "intentide.backend": "docker-runsc",
        })
        sandbox = local_boundary
        if recovery == "restart":
            store.close()
            store = Store(path)
            sandbox = PythonSandbox(tmp_path)
            sandbox.available, sandbox.image_id, sandbox.docker = True, local_boundary.image_id, local_boundary.docker
            monkeypatch.setattr(sandbox, "_client", client)
            await sandbox.reconcile(store.pending_execution_cleanup(), store.record_execution)
        store.commit(store.load(), actions=[{key: value for key, value in new.items()
                                           if key not in {"status", "execution"}}])
        store.transition_action(new["id"], "running")
        result = await sandbox.run(new, store.record_execution)
        store.transition_action(new["id"], "succeeded", result)
        assert result["stdout"] == "next experiment\n"
        assert result["exit_code"] == 0
        assert starts == [new_id]
        assert containers == {}
        assert requests.index(("DELETE", "/containers/" + old_id)) < requests.index(("POST", "/containers/create"))
        assert store.action(old["id"])["status"] == "outcome_unknown"
        assert store.action(old["id"])["result"] == old_result
        assert store.action(old["id"])["execution"]["container_id"] == old_id
        assert store.pending_execution_cleanup() == []
        assert sandbox.available
    finally:
        store.close()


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
