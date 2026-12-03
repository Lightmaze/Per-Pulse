"""Bounded Python experiments in disposable gVisor containers.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict
from collections.abc import Callable
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import time
from typing import Any
import uuid

import httpx

from .domain import ActionOutcomeUnknown


IMAGE = "python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
MAX_INPUT_BYTES = 256 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
WALL_SECONDS = 30.0
CLEANUP_SECONDS = 12.0
BACKEND = "docker-runsc"
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")

# The initial workspace is empty. All host reads happen before this bootstrap;
# the child sees only the immutable image and these explicitly supplied bytes.
BOOTSTRAP = """import base64,json,os,runpy,sys
from pathlib import Path
payload=json.loads(base64.b64decode(''.join(sys.argv[1:]),validate=True))
total=0
for item in payload['files']:
 name=item['path'];p=Path(name)
 if not p.parts or p.is_absolute() or '..' in p.parts:raise ValueError('Invalid input path')
 data=base64.b64decode(item['base64'],validate=True);total+=len(data)
 if total>262144:raise ValueError('Input exceeds 256 KiB')
 target=Path('/work')/p;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
entry=Path('/work')/payload['entrypoint']
os.chdir('/work')
sys.path[:0]=[str(entry.parent),'/work']
sys.argv=[str(entry)]
runpy.run_path(str(entry),run_name='__main__')
"""


class PythonSandbox:
    def __init__(self, root: Path, socket_path: str = "/var/run/docker.sock"):
        self.root = Path(root).resolve()
        self.socket_path = socket_path
        self.owner = hashlib.sha256(str(self.root).encode()).hexdigest()
        self.available = False
        self.unavailable_reason: str | None = None
        self.image_id: str | None = None
        self.docker: str | None = None
        self._lane = asyncio.Lock()
        self._deferred_creates: OrderedDict[str, dict] = OrderedDict()
        self._preflight()

    def _preflight(self) -> None:
        try:
            if not Path(self.socket_path).is_absolute() or not stat.S_ISSOCK(os.stat(self.socket_path).st_mode):
                raise ValueError
            executable = shutil.which("docker")
            if executable is None:
                raise ValueError
            path = Path(executable).resolve()
            info = path.stat()
            # Managed rootless hosts can expose system files with an unmapped
            # owner (65534). A non-writable system installation is still trusted.
            system_install = any(path.is_relative_to(prefix) for prefix in ("/usr/bin", "/usr/local/bin"))
            trusted_owner = info.st_uid in {0, os.getuid()} or system_install and not os.access(path, os.W_OK)
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022
                    or not trusted_owner or path.is_relative_to(self.root)):
                raise ValueError
            self.docker = str(path)
            with httpx.Client(transport=httpx.HTTPTransport(uds=self.socket_path),
                              base_url="http://docker", timeout=3, trust_env=False) as client:
                response = client.get("/info")
                response.raise_for_status()
                if "runsc" not in response.json().get("Runtimes", {}):
                    self.unavailable_reason = "Python execution requires the gVisor runsc runtime."
                    return
                response = client.get("/images/" + IMAGE + "/json")
                if response.status_code == 404:
                    self.unavailable_reason = "The fixed Python sandbox image is not installed."
                    return
                response.raise_for_status()
                image = response.json()
                if IMAGE not in image.get("RepoDigests", []) or not _IMAGE_ID.fullmatch(image.get("Id", "")):
                    raise ValueError
                self.image_id = image["Id"]
            self.available = True
        except (OSError, ValueError, httpx.HTTPError):
            self.unavailable_reason = "Python execution needs an accessible local Docker socket and trusted Docker CLI."

    @staticmethod
    def tool_definition() -> dict:
        return {"type": "function", "function": {
            "name": "run_python",
            "description": (
                "Run a Python file with its explicitly supplied inputs in an isolated, temporary workspace. "
                "Python standard library and supplied helper modules are available. No network, packages, "
                "subprocesses or threads. Limits: 256 KiB input, 128 MiB process address space, 2 CPU seconds, "
                "30 seconds elapsed time, 64 KiB combined output. Returns actual output and exit status; "
                "temporary generated files are discarded. Other activities can continue."
            ),
            "parameters": {"type": "object", "properties": {
                "path": {"type": "string", "description": "Workspace-relative main Python file."},
                "inputs": {"type": "array", "items": {"type": "string"}, "maxItems": 63,
                           "description": "Additional workspace-relative files, including imported helper modules."},
            }, "required": ["path"], "additionalProperties": False},
        }}

    def _inputs(self, arguments: dict) -> tuple[str, list[dict]]:
        if not isinstance(arguments, dict) or set(arguments) - {"path", "inputs"}:
            raise ValueError("Use path and optional inputs for Python execution")
        main, extra = arguments.get("path"), arguments.get("inputs", [])
        if not isinstance(extra, list) or len(extra) > 63:
            raise ValueError("inputs must contain at most 63 file paths")
        files, receipts, seen, total = [], [], set(), 0
        for index, name in enumerate([main, *extra]):
            if not isinstance(name, str) or not name or "\x00" in name or len(name.encode("utf-8")) > 1024:
                raise ValueError("Input paths must be nonempty workspace-relative paths of at most 1024 bytes")
            relative = PurePosixPath(name)
            if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                raise ValueError("Input paths must stay inside the materials workspace")
            name = str(relative)
            if index == 0:
                main = name
                if relative.suffix != ".py":
                    raise ValueError("The main file must be a Python .py file")
            if name in seen:
                continue
            seen.add(name)
            source = (self.root / name).resolve(strict=True)
            if not source.is_relative_to(self.root) or not source.is_file():
                raise ValueError("Inputs must be regular files inside the materials workspace")
            with source.open("rb") as handle:
                data = handle.read(MAX_INPUT_BYTES - total + 1)
            total += len(data)
            if total > MAX_INPUT_BYTES:
                raise ValueError("Combined Python inputs exceed 256 KiB")
            files.append({"path": name, "base64": base64.b64encode(data).decode("ascii")})
            receipts.append({"path": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        payload = json.dumps({"entrypoint": main, "files": files}, ensure_ascii=False, separators=(",", ":"))
        return base64.b64encode(payload.encode()).decode("ascii"), receipts

    def _identity(self, action: dict) -> dict:
        identity = str(uuid.UUID(action["id"]))
        return {"backend": BACKEND, "version": 2, "owner": self.owner,
                "name": "intentide-python-" + self.owner[:16] + "-" + uuid.UUID(identity).hex,
                "image_ref": IMAGE, "image_id": self.image_id, "input_sha256": {},
                "container_id": None, "create_rejected": False,
                "cleanup_pending": True, "phase": "intent"}

    def _config(self, metadata: dict, payload: str) -> dict:
        return {
            "Image": metadata["image_id"], "User": "65534:65534", "WorkingDir": "/work",
            "Entrypoint": ["/usr/local/bin/python3"],
            "Cmd": ["-I", "-S", "-u", "-c", BOOTSTRAP] + [payload[i:i + 32768] for i in range(0, len(payload), 32768)],
            "Env": ["PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/work", "TMPDIR=/tmp", "LANG=C.UTF-8"],
            "AttachStdout": True, "AttachStderr": True, "OpenStdin": False, "Tty": False,
            "Labels": {"intentide.owner": self.owner, "intentide.action": metadata["name"].rsplit("-", 1)[-1],
                       "intentide.backend": BACKEND},
            "HostConfig": {
                "Runtime": "runsc", "NetworkMode": "none", "ReadonlyRootfs": True,
                "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges:true"],
                "LogConfig": {"Type": "none", "Config": {}},
                "Tmpfs": {"/work": "rw,nosuid,nodev,noexec,size=16m,mode=1777",
                          "/tmp": "rw,nosuid,nodev,noexec,size=8m,mode=1777"},
                "Ulimits": [{"Name": name, "Soft": value, "Hard": value} for name, value in (
                    ("as", 128 * 1024 * 1024), ("cpu", 2), ("nproc", 1), ("nofile", 64), ("fsize", 8 * 1024 * 1024),
                )],
                "Mounts": [],
            },
        }

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=self.socket_path),
                                 base_url="http://docker", timeout=5, trust_env=False)

    async def _inspect(self, client: httpx.AsyncClient, metadata: dict) -> dict | None:
        response = await client.get("/containers/" + (metadata["container_id"] or metadata["name"]) + "/json")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        info = response.json()
        labels = info.get("Config", {}).get("Labels", {})
        if (not _CONTAINER_ID.fullmatch(info.get("Id", "")) or info.get("Image") != metadata["image_id"]
                or metadata["container_id"] is not None and info["Id"] != metadata["container_id"]
                or info.get("Name") != "/" + metadata["name"]
                or labels.get("intentide.owner") != metadata["owner"]
                or labels.get("intentide.action") != metadata["name"].rsplit("-", 1)[-1]
                or labels.get("intentide.backend") != BACKEND):
            raise ValueError("The sandbox container identity could not be verified")
        return info

    async def _cleanup(self, client: httpx.AsyncClient, metadata: dict) -> bool | None:
        """None means a possibly delayed, never-started create is still absent."""
        try:
            async with asyncio.timeout(CLEANUP_SECONDS):
                info = await self._inspect(client, metadata)
                if info is None:
                    return True if metadata["container_id"] or metadata.get("create_rejected") is True else None
                identity = info["Id"]
                metadata["container_id"] = identity
                response = await client.delete("/containers/" + identity, params={"force": "true", "v": "true"})
                if response.status_code not in {204, 404}:
                    return False
                return (await client.get("/containers/" + identity + "/json")).status_code == 404
        except (OSError, ValueError, httpx.HTTPError, TimeoutError):
            return False

    def _block(self) -> None:
        self.available = False
        self.unavailable_reason = "A Python execution could not be confirmed cleaned up. Restart the Intentide host to reconcile it."

    async def reconcile(self, actions: list[dict], record_execution: Callable[[str, dict], dict]) -> None:
        async with self._lane, self._client() as client:
            await self._reconcile_locked(client, actions, record_execution)

    async def _reconcile_locked(self, client: httpx.AsyncClient, actions: list[dict],
                                record_execution: Callable[[str, dict], dict]) -> None:
        for action in actions:
            metadata = action.get("execution")
            if (action.get("name") != "run_python" or not metadata
                    or metadata.get("phase") == "cleaned" and not metadata.get("cleanup_pending")):
                continue
            metadata = dict(metadata)
            expected = self._identity(action)
            if (metadata.get("backend") != BACKEND or metadata.get("version") not in {1, 2}
                    or metadata.get("owner") != self.owner or metadata.get("name") != expected["name"]
                    or metadata.get("image_ref") != IMAGE or not _IMAGE_ID.fullmatch(metadata.get("image_id", ""))
                    or metadata.get("container_id") is not None and not _CONTAINER_ID.fullmatch(metadata["container_id"])):
                self._block()
                continue
            cleaned = await self._cleanup(client, metadata)
            metadata.update(cleanup_pending=cleaned is not True,
                            phase="cleaned" if cleaned is True else "cleanup_unknown")
            try:
                record_execution(action["id"], metadata)
            except Exception:
                cleaned = False
            self._remember_cleanup(action, metadata, cleaned)

    def _remember_cleanup(self, action: dict, metadata: dict, cleaned: bool | None) -> None:
        if cleaned is None:
            # No ID was ever admitted to start. Retain the unresolved create
            # without preventing independent experiments from running.
            self._deferred_creates[action["id"]] = {
                "id": action["id"], "name": action["name"], "execution": dict(metadata),
            }
        else:
            self._deferred_creates.pop(action["id"], None)
            if not cleaned:
                self._block()

    @staticmethod
    def _create_response(response: httpx.Response, metadata: dict) -> None:
        # Only Docker's explicit parameter/image/name-conflict rejections prove
        # this request did not create a container. A 500 or malformed success
        # leaves the deterministic name eligible for later reconciliation.
        if response.status_code in {400, 404, 409}:
            metadata["create_rejected"] = True
        if response.status_code == 201:
            try:
                body = response.json()
            except ValueError:
                return
            identity = body.get("Id") if isinstance(body, dict) else None
            if isinstance(identity, str) and _CONTAINER_ID.fullmatch(identity):
                metadata.update(container_id=identity, phase="created")

    async def _collect(self, client: httpx.AsyncClient, metadata: dict, process: asyncio.subprocess.Process,
                       partial: dict) -> dict:
        buffers = {"stdout": bytearray(), "stderr": bytearray()}
        count = 0
        overflow = asyncio.Event()

        async def drain(stream: asyncio.StreamReader, field: str) -> None:
            nonlocal count
            while chunk := await stream.read(4096):
                room = max(0, MAX_OUTPUT_BYTES - count)
                buffers[field].extend(chunk[:room])
                count += min(room, len(chunk))
                if len(chunk) > room:
                    overflow.set()

        async def completion() -> None:
            await asyncio.gather(drain(process.stdout, "stdout"), drain(process.stderr, "stderr"), process.wait())

        completed = asyncio.create_task(completion())
        exceeded = asyncio.create_task(overflow.wait())
        reason = None
        try:
            done, _ = await asyncio.wait([completed, exceeded], timeout=WALL_SECONDS, return_when=asyncio.FIRST_COMPLETED)
            if exceeded in done or overflow.is_set():
                reason = "output_limit"
            elif completed not in done:
                reason = "timeout"
            if reason:
                response = await client.post("/containers/" + metadata["container_id"] + "/kill", params={"signal": "KILL"})
                if response.status_code not in {204, 409}:
                    response.raise_for_status()
            async with asyncio.timeout(5):
                await completed
            info = await self._inspect(client, metadata)
            state = info.get("State", {}) if info else {}
            if (state.get("Status") != "exited" or state.get("Running")
                    or not state.get("StartedAt") or state["StartedAt"].startswith("0001-")
                    or type(state.get("ExitCode")) is not int):
                raise ValueError("The execution result could not be confirmed")
            return {"exit_code": state["ExitCode"],
                    "stdout": buffers["stdout"].decode("utf-8", errors="replace"),
                    "stderr": buffers["stderr"].decode("utf-8", errors="replace"),
                    "termination_reason": reason or ("sandbox_error" if state.get("Error") else None),
                    "truncated": overflow.is_set()}
        finally:
            completed.cancel()
            exceeded.cancel()
            partial.update(stdout=buffers["stdout"].decode("utf-8", errors="replace"),
                           stderr=buffers["stderr"].decode("utf-8", errors="replace"),
                           truncated=overflow.is_set(), termination_reason=reason)
            await asyncio.gather(completed, exceeded, return_exceptions=True)

    async def run(self, action: dict, record_execution: Callable[[str, dict], dict]) -> dict:
        async with self._lane:
            if self._deferred_creates:
                # Rotate a bounded maintenance batch before new work; the full
                # pending set remains durable and is also checked at restart.
                deferred = []
                for _ in range(min(8, len(self._deferred_creates))):
                    identity = next(iter(self._deferred_creates))
                    deferred.append(self._deferred_creates[identity])
                    self._deferred_creates.move_to_end(identity)
                async with self._client() as client:
                    await self._reconcile_locked(client, deferred, record_execution)
            if not self.available:
                raise ValueError(self.unavailable_reason or "Python execution is unavailable")
            if action.get("execution"):
                raise ActionOutcomeUnknown("An existing Python execution must be reconciled, not replayed.")
            payload, inputs = await asyncio.to_thread(self._inputs, action["arguments"])
            metadata = self._identity(action)
            metadata["input_sha256"] = {item["path"]: item["sha256"] for item in inputs}
            record_execution(action["id"], dict(metadata))
            process = None
            spawning = None
            creating = None
            create_response_received = False
            cancelled = False
            error = None
            cleaned = False
            result = {"exit_code": None, "stdout": "", "stderr": "", "truncated": False,
                      "termination_reason": None}
            started = time.monotonic()
            async with self._client() as client:
                async def finalize() -> None:
                    nonlocal process, create_response_received, cleaned
                    # A lost create response can leave an inert container later.
                    # Await this request before resolving the deterministic name.
                    if creating is not None and not create_response_received:
                        try:
                            async with asyncio.timeout(16):
                                response = await asyncio.shield(creating)
                            create_response_received = True
                            self._create_response(response, metadata)
                        except (OSError, ValueError, httpx.HTTPError, TimeoutError, asyncio.CancelledError):
                            creating.cancel()
                            await asyncio.gather(creating, return_exceptions=True)
                    cleanup_outcome = await self._cleanup(client, metadata)
                    cleaned = cleanup_outcome is True
                    if spawning is not None:
                        try:
                            async with asyncio.timeout(3):
                                process = await asyncio.shield(spawning)
                            if process.returncode is None:
                                process.kill()
                            async with asyncio.timeout(3):
                                await process.wait()
                        except (OSError, TimeoutError):
                            cleaned = False
                            cleanup_outcome = False
                    metadata["phase"] = "cleaned" if cleaned else "cleanup_unknown"
                    metadata["cleanup_pending"] = not cleaned
                    if cancelled or error is not None or not cleaned:
                        metadata["partial_result"] = {
                            **result, "duration_seconds": time.monotonic() - started,
                            "termination_reason": "cancelled" if cancelled else
                            "cleanup_unknown" if not cleaned else result["termination_reason"] or "receipt_unknown",
                        }
                    try:
                        record_execution(action["id"], dict(metadata))
                    except Exception:
                        cleaned = False
                        cleanup_outcome = False
                        metadata["partial_result"] = {**result, "termination_reason": "recording_error",
                                                      "duration_seconds": time.monotonic() - started}
                    self._remember_cleanup(action, metadata, cleanup_outcome)

                try:
                    creating = asyncio.create_task(client.post("/containers/create", params={"name": metadata["name"]},
                                                               json=self._config(metadata, payload),
                                                               timeout=httpx.Timeout(15, connect=5)))
                    response = await asyncio.shield(creating)
                    create_response_received = True
                    self._create_response(response, metadata)
                    response.raise_for_status()
                    identity = metadata["container_id"]
                    if identity is None:
                        raise ValueError("Docker did not return an immutable container identity")
                    record_execution(action["id"], dict(metadata))
                    # Preserve the configured Docker credentials/configuration, but
                    # never inherit unrelated host environment into the CLI.
                    environment = {key: os.environ[key] for key in ("PATH", "HOME", "DOCKER_CONFIG") if key in os.environ}
                    spawning = asyncio.create_task(asyncio.create_subprocess_exec(
                        self.docker, "--host=unix://" + self.socket_path, "start", "--attach", identity,
                        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE, env=environment, start_new_session=True,
                    ))
                    process = await asyncio.shield(spawning)
                    result = await self._collect(client, metadata, process, result)
                except asyncio.CancelledError:
                    cancelled = True
                except Exception as exc:
                    error = exc
                finally:
                    finalization = asyncio.create_task(finalize())
                    while not finalization.done():
                        try:
                            await asyncio.shield(finalization)
                        except asyncio.CancelledError:
                            cancelled = True
                    finalization.result()
            if cancelled:
                raise asyncio.CancelledError
            if not cleaned:
                raise ActionOutcomeUnknown("The Python sandbox could not be confirmed cleaned up.",
                                           result=metadata["partial_result"])
            if error is not None:
                if spawning is not None:
                    raise ActionOutcomeUnknown("The Python execution ended without a confirmed result.",
                                               result=metadata["partial_result"]) from None
                raise ValueError("The Python sandbox could not be started.") from None
            return {**result, "duration_seconds": time.monotonic() - started, "inputs": inputs,
                    "image_id": metadata["image_id"], "image_ref": IMAGE}
