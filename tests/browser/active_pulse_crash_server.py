"""Actual OS-process death during active Pulse with a held sibling.

Synthetic HTTP only; native World, Kernel, approvals, file effects and lease.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import threading

import httpx
import uvicorn

from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter

# Reuse the existing explicit SSE fixture response shape.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "per_pulse"))
from material_fixture import MaterialFixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--mode", choices=("before-crash", "after-crash"), required=True)
    args = parser.parse_args()
    if os.environ.get('PER_PULSE_INSTALLED_WHEEL') == '1':
        import per_pulse.app
        import pulse_system
        import pulse_harness
        prefix = Path(sys.prefix).resolve()
        assert sys.prefix != sys.base_prefix, 'Use an isolated wheel installation'
        for module in (per_pulse.app, pulse_system, pulse_harness):
            assert Path(module.__file__).resolve().is_relative_to(prefix), module.__file__
        assert (Path(per_pulse.app.__file__).parent / 'static' / 'index.html').is_file()
    args.evidence_dir.mkdir(parents=True, exist_ok=True)
    journal = args.evidence_dir / "pulse-requests.jsonl"
    lock = threading.Lock()
    os.environ["PER_PULSE_SHUTDOWN_CONTINUITY_KEY"] = "explicit-synthetic-credential"
    evidence = "The north entrance is open; use the north entrance."
    late_reply = "An aborted transport must not publish this late reply."
    foreground_bytes = "# Current work\nComplete the independent checklist.\n"
    resumed_bytes = "# Access brief\n" + evidence + "\n"

    def record(row):
        # Survive SIGKILL; this records test HTTP requests, not World state.
        with journal.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    previous = [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []
    local_contexts = {row["task"]: row["context"] for row in previous
                      if row.get("task") in {"INTERRUPTED_READER", "RETAINED_ACCESS_BRIEF"}}

    def factory(scope):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            text = json.dumps(messages)
            user_indices = [i for i, row in enumerate(messages) if row["role"] == "user"]
            boundary = user_indices[-1] if user_indices else -1
            task = str(messages[boundary]["content"]) if boundary >= 0 else ""
            # The factory is bound to a session, not a turn. Its turn_id is
            # empty even during native propagation. Route this explicit HTTP
            # fixture using the observed destination session and incoming
            # prompt; the durable causal ledger below checks turn identity.
            with lock:
                for marker in ("INTERRUPTED_READER", "RETAINED_ACCESS_BRIEF"):
                    if task == marker:
                        previous = local_contexts.setdefault(marker, scope.context_id)
                        assert previous == scope.context_id
                record({"context": scope.context_id, "task": task, "hasEvidence": evidence in text})
                interrupted_turn = (scope.context_id == local_contexts.get("INTERRUPTED_READER")
                                    and task != "INTERRUPTED_READER")
                retained_turn = (scope.context_id == local_contexts.get("RETAINED_ACCESS_BRIEF")
                                 and task != "RETAINED_ACCESS_BRIEF")
            if "PUBLISH_ACCESS_EVIDENCE" in task:
                return MaterialFixture.response(evidence)
            # A delivered Work report is itself a native Home stimulus. It
            # may still need a model turn even while autonomous Pulse is held.
            if task.startswith("Selected update from Work "):
                for filename in ("foreground-checklist.md", "resumed-access.md"):
                    if filename in task:
                        return MaterialFixture.response(f"Received {filename}.")
                raise AssertionError(f"Unexpected Work report: {task!r}")
            if interrupted_turn:
                assert task == evidence, "The native propagation lost its source prompt."
                assert args.mode == "before-crash", "Interrupted Pulse was replayed after process death."
                record({"kind": "blocked", "context": scope.context_id})
                threading.Event().wait(120)
                return MaterialFixture.response(late_reply)
            if "FOREGROUND_CHECKLIST" in task:
                path, body = "foreground-checklist.md", foreground_bytes
            elif retained_turn:
                assert task == evidence, "The resumed propagation lost its source prompt."
                path, body = "resumed-access.md", resumed_bytes
            else:
                return MaterialFixture.response("Ready for the next contribution.")
            results = [json.loads(row["content"]) for row in messages[boundary + 1:]
                       if row["role"] == "tool"]
            if not results:
                return MaterialFixture.response(tool="mutate_file", arguments={
                    "path": path, "expected_digest": None, "content": body,
                })
            assert all(result["status"] == "succeeded" for result in results)
            if len(results) == 1:
                return MaterialFixture.response(tool="work", sequence=1, arguments={
                    "op": "report", "kind": "result", "note": "Completed the requested file.",
                    "artifact_path": path,
                })
            return MaterialFixture.response("The requested file is complete.")

        return ChatHTTPModelAdapter(
            ChatHTTPConfig("https://fixture.invalid/chat/completions", "shutdown-continuity-fixture",
                           credential_env="PER_PULSE_SHUTDOWN_CONTINUITY_KEY", max_retries=0),
            transport=httpx.MockTransport(respond),
        )

    app = create_app(
        args.data_dir, model_factory=factory, posture=False,
        allow_workspace_actions=True, auto_apply_edits=True,
        pulse=PulseSettings(enabled=True, spontaneous_rate=0, check_interval_seconds=.01,
                            refractory_seconds=0, max_background_pulses_per_hour=2,
                            max_propagation_depth=1),
    )

    @app.get("/api/__pulse-crash/status")
    def status():
        # Read only: no synthetic events or recovery policy mutations.
        runtime = app.state.pages.runtime
        rows = runtime.causal_ledger.list_events(kind="propagation", limit=20)
        return {
            "world": runtime.world_id, "subject": runtime.continuity_engram_id,
            "propagations": [{"id": row.id, "center": row.center_id,
                              "parent": row.parent_event_id, "status": row.status.value}
                             for row in rows],
        }

    @app.get("/api/__pulse-crash/event/{event_id}")
    def event_status(event_id: str):
        event = app.state.pages.runtime.causal_ledger.get_event(event_id)
        return {"status": event.status.value if event is not None else None}

    # Fixture read-only routes must precede the production SPA fallback.
    for _ in range(2):
        app.router.routes.insert(0, app.router.routes.pop())
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="error")


if __name__ == "__main__":
    main()
