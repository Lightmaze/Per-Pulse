"""Independent, asynchronous actions with user-local files and public HTTP reads."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import socket
import stat
import tempfile
import time
from typing import Any, TYPE_CHECKING
from urllib.request import getproxies, proxy_bypass_environment
from weakref import WeakValueDictionary

import httpx

from .domain import ActionCancelledBeforeStart

if TYPE_CHECKING:
    from .python_sandbox import PythonSandbox


MAX_READ_CHARS = 16_000
MAX_FETCH_BYTES = 2 * 1024 * 1024
FETCH_TIMEOUT_SECONDS = 30.0
MAX_REDIRECTS = 5
MAX_LIST_CHARS = 4000
DEFAULT_LIST_LIMIT = 25
MAX_LIST_LIMIT = 200


class ActionExecutor:
    """Execute actions beneath one explicitly supplied user's file root.

    Exceptions are propagated to the caller so the runtime records failures as
    failures. The executor does not create its own queue or persistence store.
    """

    def __init__(self, root: Path, *, python_sandbox: PythonSandbox | None = None):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not self.root.is_dir():
            raise ValueError("The action root must be a directory")
        self.python_sandbox = python_sandbox
        self._write_lanes: WeakValueDictionary[Path, asyncio.Lock] = WeakValueDictionary()

    def tool_definitions(self) -> list[dict[str, Any]]:
        def tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
            return {"type": "function", "function": {
                "name": name, "description": description,
                "parameters": {"type": "object", "properties": properties,
                               "required": required, "additionalProperties": False},
            }}

        path = {"type": "string", "description": "A path relative to your file workspace."}
        definitions = [
            tool("list_files", "List a page of immediate files and directories, ordered by filename. Continue with next_after until it is null. Pages keep complete names and paths; long entries can reduce the count. Each call reads the current directory: restart without after to see new names inserted before your cursor. Symlinks are listed without following them.",
                 {"path": {**path, "default": "."},
                  "after": {"type": "string", "maxLength": 4096,
                            "description": "The previous page's next_after filename, not a path."},
                  "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST_LIMIT,
                            "default": DEFAULT_LIST_LIMIT}}, []),
            tool("read_file", "Read UTF-8 text from your file workspace. Offsets and limits count characters; use next_offset to continue a truncated result.",
                 {"path": path,
                  "offset": {"type": "integer", "minimum": 0, "default": 0},
                  "limit": {"type": "integer", "minimum": 1, "maximum": MAX_READ_CHARS,
                            "default": MAX_READ_CHARS}}, ["path"]),
            tool("write_file", "Create or atomically replace a UTF-8 file in your workspace. Returns its actual path, SHA-256 digest, and byte count as an artifact receipt.",
                 {"path": path, "content": {"type": "string"}}, ["path", "content"]),
            tool("fetch_url", "Read a public HTTP or HTTPS URL, following up to five validated redirects. Returns HTTP status and at most 2 MiB of text, with a truncated flag. Requests time out after 30 seconds.",
                 {"url": {"type": "string", "description": "The complete public HTTP or HTTPS URL."}}, ["url"]),
            tool("alarm", "Deliver a labeled observation after the specified number of seconds. Its deadline survives host restarts; other activities can continue while it is pending. Stop cancels it.",
                 {"seconds": {"type": "number", "minimum": 0},
                  "label": {"type": "string", "description": "What this alarm should remind you about."}},
                 ["seconds", "label"]),
        ]
        if self.python_sandbox is not None and self.python_sandbox.available:
            definitions.append(self.python_sandbox.tool_definition())
        return definitions

    def capabilities(self) -> dict:
        sandbox = self.python_sandbox
        return {"python_execution": {
            "available": bool(sandbox is not None and sandbox.available),
            "reason": sandbox.unavailable_reason if sandbox is not None else
                      "Python execution requires a local Docker daemon with gVisor and the configured Python image.",
        }}

    async def execute_action(self, action: dict,
                             record_execution: Callable[[str, dict], dict]) -> dict:
        if action["name"] == "alarm":
            return await self._alarm(**action["arguments"], due_at=action["due_at"])
        if action["name"] == "run_python":
            if self.python_sandbox is None:
                raise ValueError(self.capabilities()["python_execution"]["reason"])
            return await self.python_sandbox.run(action, record_execution)
        return await self.execute(action["name"], action["arguments"])

    async def reconcile(self, actions: list[dict],
                        record_execution: Callable[[str, dict], dict]) -> None:
        if self.python_sandbox is not None:
            await self.python_sandbox.reconcile(actions, record_execution)

    async def execute(self, name: str, arguments: dict) -> dict:
        if not isinstance(arguments, dict):
            raise ValueError("Action arguments must be an object")
        if name == "write_file":
            return await self._ordered_write(**arguments)
        file_actions = {"list_files": self._list_files, "read_file": self._read_file}
        if name in file_actions:
            return await asyncio.to_thread(file_actions[name], **arguments)
        if name == "fetch_url":
            return await self._fetch_url(**arguments)
        if name == "alarm":
            return await self._alarm(**arguments)
        raise ValueError(f"Unknown action: {name}")

    async def _ordered_write(self, path: str, content: str) -> dict:
        target = self._path(path)
        lane = self._write_lanes.get(target)
        if lane is None:
            lane = self._write_lanes[target] = asyncio.Lock()
        try:
            await lane.acquire()
        except asyncio.CancelledError:
            raise ActionCancelledBeforeStart("Stopped before the file write was submitted") from None
        try:
            # Submission is the effect boundary. After it, cancellation cannot
            # stop the thread: retain both the worker and this target's lane
            # until the physical write returns its actual receipt or failure.
            operation = asyncio.get_running_loop().run_in_executor(
                None, partial(self._write_file, target.relative_to(self.root).as_posix(), content))
            while not operation.done():
                try:
                    await asyncio.shield(operation)
                except asyncio.CancelledError:
                    continue
            return operation.result()
        finally:
            lane.release()

    def _path(self, path: str) -> Path:
        if not isinstance(path, str) or not path or "\x00" in path:
            raise ValueError("A nonempty workspace-relative path is required")
        supplied = Path(path)
        if supplied.is_absolute() or ".." in supplied.parts:
            raise ValueError("Paths must stay inside the file workspace")
        resolved = (self.root / supplied).resolve()
        if not resolved.is_relative_to(self.root):
            raise ValueError("Paths must stay inside the file workspace")
        return resolved

    def _list_files(self, path: str = ".", after: str | None = None, limit: int = DEFAULT_LIST_LIMIT) -> dict:
        if type(limit) is not int or not 1 <= limit <= MAX_LIST_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_LIST_LIMIT}")
        if after is not None and (not isinstance(after, str) or len(after) > 4096 or "/" in after or "\x00" in after):
            raise ValueError("after must be a filename cursor, not a path")
        directory = self._path(path)
        if not directory.is_dir():
            raise ValueError("The requested path is not a directory")
        page = {"path": directory.relative_to(self.root).as_posix(), "entries": [], "next_after": None}
        entries = page["entries"]
        for child in sorted(directory.iterdir(), key=lambda item: item.name):
            if after is not None and child.name <= after:
                continue
            # Listing never follows links or reveals their outside destinations.
            try:
                details = child.lstat()
            except FileNotFoundError:
                # A page is a fresh directory observation, not a durable snapshot.
                continue
            if stat.S_ISLNK(details.st_mode):
                kind, size = "symlink", None
            elif stat.S_ISDIR(details.st_mode):
                kind, size = "directory", None
            elif stat.S_ISREG(details.st_mode):
                kind, size = "file", details.st_size
            else:
                kind, size = "other", None
            entry = {"name": child.name, "path": child.relative_to(self.root).as_posix(),
                     "kind": kind, "bytes": size}
            # Reserve the cursor in the size calculation even when this might
            # be the final entry. Look ahead to an actual surviving entry before
            # claiming another page exists.
            candidate = {"path": page["path"], "entries": [*entries, entry], "next_after": child.name}
            oversized = len(json.dumps(candidate, ensure_ascii=False)) > MAX_LIST_CHARS
            if entries and (len(entries) >= limit or oversized):
                page["next_after"] = entries[-1]["name"]
                break
            entries.append(entry)
            if oversized:
                page["oversized_entry"] = True
                page["note"] = "This single entry exceeds the normal page length; its full name and path are retained."
        return page

    def _read_file(self, path: str, offset: int = 0, limit: int = MAX_READ_CHARS) -> dict:
        if type(offset) is not int or offset < 0:
            raise ValueError("offset must be a nonnegative integer")
        if type(limit) is not int or not 1 <= limit <= MAX_READ_CHARS:
            raise ValueError(f"limit must be between 1 and {MAX_READ_CHARS} characters")
        target = self._path(path)
        if not target.is_file():
            raise ValueError("The requested path is not a regular file")
        with target.open("r", encoding="utf-8", errors="replace", newline="") as handle:
            remaining = offset
            while remaining:
                skipped = handle.read(min(remaining, 64 * 1024))
                if not skipped:
                    break
                remaining -= len(skipped)
            text = handle.read(limit + 1)
        truncated = len(text) > limit
        text = text[:limit]
        return {"path": str(target), "text": text, "offset": offset,
                "next_offset": offset + len(text), "truncated": truncated}

    def _write_file(self, path: str, content: str) -> dict:
        if not isinstance(content, str):
            raise ValueError("File content must be text")
        target = self._path(path)
        if target == self.root or target.is_dir():
            raise ValueError("The destination must be a file")
        target.parent.mkdir(parents=True, exist_ok=True)
        target = self._path(path)
        data = content.encode("utf-8")
        descriptor, temporary = tempfile.mkstemp(prefix=".intentide-", dir=target.parent)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return {"path": str(target), "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data)}

    async def _alarm(self, seconds: float, label: str, *, due_at: float | None = None) -> dict:
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise ValueError("Alarm seconds must be a finite nonnegative number")
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Alarm seconds must be a finite nonnegative number")
        if not isinstance(label, str):
            raise ValueError("The alarm label must be text")
        if due_at is None:
            due_at = time.time() + seconds
        if isinstance(due_at, bool) or not isinstance(due_at, (int, float)) or not math.isfinite(due_at):
            raise ValueError("Alarm deadline must be finite")
        while (remaining := due_at - time.time()) > 0:
            await asyncio.sleep(remaining)
        fired_at = time.time()
        return {"label": label, "seconds": seconds,
                "due_at": due_at, "fired_at": fired_at,
                "elapsed_seconds": max(0.0, fired_at - due_at + seconds)}

    @staticmethod
    def _environment_proxy(url: httpx.URL) -> str | None:
        proxies = getproxies()
        exclusions = {item.strip() for item in proxies.get("no", "").split(",")}
        if "*" in exclusions or proxy_bypass_environment(url.netloc.decode("ascii"), proxies):
            return None
        proxy = proxies.get(url.scheme) or proxies.get("all")
        if proxy and "://" not in proxy:
            proxy = "http://" + proxy
        return proxy

    async def _public_destination(self, url: str) -> tuple[httpx.URL, str | None, str | None]:
        if not isinstance(url, str):
            raise ValueError("A public HTTP or HTTPS URL is required")
        try:
            parsed = httpx.URL(url)
        except (httpx.InvalidURL, ValueError) as exc:
            raise ValueError("A valid public HTTP or HTTPS URL is required") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.host or parsed.userinfo:
            raise ValueError("Only public HTTP or HTTPS URLs without credentials are allowed")
        parsed = parsed.copy_with(fragment=None)
        hostname = parsed.host
        if hostname.lower().rstrip(".") == "localhost" or hostname.lower().rstrip(".").endswith(
            (".localhost", ".local", ".internal")
        ):
            raise ValueError("The URL must resolve only to public Internet addresses")
        proxy = self._environment_proxy(parsed)
        try:
            addresses = [ipaddress.ip_address(hostname)]
        except ValueError:
            try:
                async with asyncio.timeout(3.0):
                    records = await asyncio.get_running_loop().getaddrinfo(
                        hostname, parsed.port or (443 if parsed.scheme == "https" else 80),
                        type=socket.SOCK_STREAM,
                    )
            except (socket.gaierror, TimeoutError):
                if proxy:
                    # A managed proxy can resolve public hosts that local DNS
                    # cannot. Its configured egress policy remains authoritative;
                    # never retry a proxy failure through a direct connection.
                    return parsed, None, proxy
                raise
            addresses = list(dict.fromkeys(ipaddress.ip_address(item[4][0]) for item in records))
        if not addresses or any(not address.is_global or address.is_multicast for address in addresses):
            raise ValueError("The URL must resolve only to public Internet addresses")
        # Pin the actual connection to an already checked address. A hostname
        # preflight alone would leave a DNS-rebinding window in the HTTP client.
        address = next((item for item in addresses if item.version == 4), addresses[0])
        return parsed, str(address), proxy

    async def _fetch_url(self, url: str) -> dict:
        async with asyncio.timeout(FETCH_TIMEOUT_SECONDS):
            current = url
            for hop in range(MAX_REDIRECTS + 1):
                original, address, proxy = await self._public_destination(current)
                destination = original if proxy else original.copy_with(host=address)
                headers = {"Host": original.netloc.decode("ascii"),
                           "Accept-Encoding": "identity", "User-Agent": "Intentide/0.1"}
                # Resolve NO_PROXY against the original hostname, before IP
                # pinning. An explicit transport preserves the selected route
                # while trust_env retains the environment's TLS CA settings.
                transport = httpx.AsyncHTTPTransport(proxy=proxy, trust_env=True)
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(15.0, connect=10.0), transport=transport,
                    trust_env=True, follow_redirects=False,
                ) as client:
                    async with client.stream(
                        "GET", destination, headers=headers,
                        extensions={"sni_hostname": original.host},
                    ) as response:
                        if response.status_code in {301, 302, 303, 307, 308} and "location" in response.headers:
                            if hop == MAX_REDIRECTS:
                                raise ValueError("The URL exceeded five redirects")
                            current = str(original.join(response.headers["location"]))
                            continue
                        if response.headers.get("content-encoding", "identity").lower() != "identity":
                            raise ValueError("The server ignored the uncompressed response request")
                        body = bytearray()
                        truncated = False
                        async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                            available = MAX_FETCH_BYTES - len(body)
                            body.extend(chunk[:available])
                            if len(chunk) > available:
                                truncated = True
                                break
                        try:
                            text = body.decode(response.encoding or "utf-8", errors="replace")
                        except LookupError:
                            text = body.decode("utf-8", errors="replace")
                        return {"url": str(original), "status": response.status_code,
                                "text": text, "bytes": len(body), "truncated": truncated,
                                "content_type": response.headers.get("content-type", "")}
        raise RuntimeError("No HTTP response was received")
