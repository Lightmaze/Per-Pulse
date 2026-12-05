"""Host and control Intentide without coupling it to the legacy Pulse runtime."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys

import httpx

from .provider import ProviderError


class UnconfiguredProvider:
    """Keep the workspace inspectable without fabricating a model response."""

    async def respond(self, context: dict, tools: list[dict]):
        raise ProviderError("Model access is not configured. Connect an API key and select a model to continue.", code="configuration")


def default_data_dir() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")))
    return base / "intentide"


@contextmanager
def host_lock(path: Path):
    """One host per subject database; the OS releases the lock after a crash."""
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Intentide is already running with this data directory.") from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="intentide", description="A continuous, intent-driven agent.")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="Run the persistent subject and its local control API")
    serve.add_argument("--data-dir", type=Path, default=default_data_dir())
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=3000)
    serve.add_argument("--allowed-host", action="append", default=[])
    serve.add_argument("--model")
    serve.add_argument("--paused", action="store_true", help="Start a new subject paused")
    for name in ("status", "pause", "resume", "stop", "message", "events"):
        command = sub.add_parser(name)
        command.add_argument("--url", default="http://127.0.0.1:3000")
        if name == "message":
            command.add_argument("text")
        if name == "events":
            command.add_argument("--after", type=int, default=0)
            command.add_argument("--limit", type=int, default=100)
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            from .actions import ActionExecutor
            from .app import create_app
            from .provider import OpenAIResponsesProvider
            from .python_sandbox import PythonSandbox
            from .runtime import Runtime
            from .store import Store
            import uvicorn

            configuration_error = None
            try:
                provider = OpenAIResponsesProvider.from_env(model=args.model)
            except ProviderError as exc:
                if exc.code != "configuration":
                    raise
                provider = UnconfiguredProvider()
                configuration_error = str(exc)
            data = args.data_dir.expanduser().resolve()
            with host_lock(data / "host.lock"):
                fresh = not (data / "world.db").exists()
                store = Store(data / "world.db")
                try:
                    if configuration_error:
                        state = store.load()
                        state.update(mode="paused", last_error=configuration_error)
                        store.commit(state, events=[("provider.error", {"message": configuration_error, "retryable": False})])
                    materials = data / "materials"
                    materials.mkdir(parents=True, exist_ok=True, mode=0o700)
                    sandbox = PythonSandbox(materials)
                    runtime = Runtime(store, provider, ActionExecutor(materials, python_sandbox=sandbox))
                    app = create_app(runtime, start_awake=fresh and not args.paused and not configuration_error,
                                     allowed_hosts=["localhost", "127.0.0.1", "[::1]", *args.allowed_host])
                    uvicorn.run(app, host=args.host, port=args.port)
                finally:
                    store.close()
            return 0
        with httpx.Client(base_url=args.url, timeout=10, trust_env=False) as client:
            if args.command == "status":
                response = client.get("/api/state")
            elif args.command == "events":
                response = client.get("/api/events", params={"after": args.after, "limit": args.limit})
            elif args.command == "message":
                response = client.post("/api/message", json={"text": args.text})
            else:
                response = client.post("/api/control", json={"command": args.command})
            response.raise_for_status()
            print(json.dumps(response.json(), ensure_ascii=False, indent=2))
        return 0
    except (ValueError, RuntimeError, OSError, httpx.HTTPError, ProviderError) as exc:
        print(f"Intentide: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
