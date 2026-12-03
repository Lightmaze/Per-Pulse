"""Held synthetic HTTP request; production browser, World and Kernel.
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

sys.path.insert(0, str(Path(__file__).parents[1] / "per_pulse"))
from material_fixture import MaterialFixture
from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter

REVISION = "REVISE_DURING_QUIET_PULSE: prepare a planning brief, not the old draft."
NOTICE = "Internal provider continuation, not a user message."


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    os.environ["PER_PULSE_REENTRY_HANDOFF_KEY"] = "explicit-synthetic"
    entered, release = threading.Event(), threading.Event()
    decisions = []
    workspace = args.data_dir / "workspace"
    retained = workspace / "retained-source.txt"
    revision = workspace / "revision.txt"
    brief = workspace / "planning-brief.md"

    def write(path, content, sequence):
        return MaterialFixture.response(tool="mutate_file", sequence=sequence, arguments={
            "path": path, "expected_digest": None, "content": content,
        })

    def factory(scope):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            text = json.dumps(messages)
            if "WORK_MATERIAL_JSON" in text:
                return MaterialFixture.response("PASS")
            if not scope.context_id.startswith("work:"):
                return MaterialFixture.response("Ready.")
            # Quiet activity may leave an empty input in legacy histories.
            # Only a genuine, nonempty user message can change the purpose.
            actual_user = max(
                i for i, row in enumerate(messages)
                if row["role"] == "user" and str(row["content"]).strip()
            )
            current = messages[actual_user:]
            notices = [
                i for i, row in enumerate(messages)
                if row["role"] == "system" and NOTICE in str(row["content"])
            ]
            if notices and notices[-1] > actual_user:
                assert messages[actual_user]["content"] == REVISION
                assert "retained-source.txt" in text
                assert revision.read_text() == "Prepare a planning brief.\n"
                results = [json.loads(row["content"]) for row in messages[notices[-1]:] if row["role"] == "tool"]
                assert all(row["status"] == "succeeded" for row in results), results
                if not results:
                    decisions.append("continuation")
                    return write("planning-brief.md",
                                 "# Planning brief\nUse the retained source; verify assumptions.\n", 3)
                if len(results) == 1:
                    return MaterialFixture.response(tool="work", sequence=4, arguments={
                        "op": "report", "kind": "result", "note": "The revised planning brief is ready.",
                        "artifact_path": "planning-brief.md",
                    })
                return MaterialFixture.response("Planning brief completed.")
            if current[0]["content"] == REVISION:
                if not any(row["role"] == "tool" for row in current):
                    decisions.append("revision")
                    assert retained.read_text() == "Original source receipt.\n"
                    return write("revision.txt", "Prepare a planning brief.\n", 2)
                return MaterialFixture.response("Revision recorded.")
            if not decisions and "Ready for quiet work." not in text:
                return MaterialFixture.response("Ready for quiet work.")
            if not entered.is_set():
                decisions.append("background-first")
                entered.set()
                if not release.wait(45):
                    return httpx.Response(504, text="Synthetic held request timed out.")
                return write("retained-source.txt", "Original source receipt.\n", 1)
            # The old scheduler takes this branch before the person's revision.
            # Finish rather than hang so the regression reports actual ordering.
            decisions.append("old-background-next-round")
            return MaterialFixture.response("Old background purpose completed.")

        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "inflight-reentry-handoff-fixture",
            credential_env="PER_PULSE_REENTRY_HANDOFF_KEY", max_retries=0,
        ), transport=httpx.MockTransport(respond))

    def settings(limit, *, spontaneous):
        return PulseSettings(
            enabled=True, spontaneous_rate=spontaneous, check_interval_seconds=0.02,
            refractory_seconds=0.05, max_propagation_depth=0,
            max_background_pulses_per_hour=limit,
            max_background_main_model_rounds_per_turn=4,
            adaptive_connections=False, spectrum_enabled=False,
        )


    app = create_app(args.data_dir, pulse=settings(2 if args.resume else 1,
                     spontaneous=0 if args.resume else 1),
                     model_factory=factory, posture=False,
                     allow_workspace_actions=True, auto_apply_edits=True)

    @app.get("/api/__reentry/status/{work_id}")
    def status(work_id: str):
        runtime = app.state.pages.runtime
        center = runtime.world.get_task_front(work_id).center_id
        rows = runtime.causal_ledger.list_events(world_id=runtime.world_id,
                                                center_id=center, kind="spontaneous", limit=20)
        return {"world": runtime.world_id, "subject": runtime.continuity_engram_id,
                "entered": entered.is_set(), "released": release.is_set(),
                "decisions": list(decisions),
                "events": [{"id": row.id, "parent": row.parent_event_id,
                            "status": row.status.value, "kind": row.metadata.get("context_pulse"),
                            "supersededBy": row.metadata.get("round_slice_superseded_by")}
                           for row in rows]}

    @app.get("/api/__reentry/event/{event_id}")
    def event_status(event_id: str):
        event = app.state.pages.runtime.causal_ledger.get_event(event_id)
        return {"status": event.status.value if event is not None else None}

    @app.post("/api/__reentry/release")
    def release_request():
        release.set()
        return {"released": True}

    for _ in range(3):
        app.router.routes.insert(0, app.router.routes.pop())
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
