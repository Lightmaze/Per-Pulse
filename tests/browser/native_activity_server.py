"""Browser-only transport fixture for native activity-plan acceptance.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

import pytest
import uvicorn

sys.path.insert(0, str(Path(__file__).parents[1] / "per_pulse"))
from test_native_activity_policy import fixture_app, rest, work


def decide(text, results):
    if "ACTIVITY_BROWSER_BUILD" in text:
        if not results:
            return "read_file", {"path": "activity-browser-source.md"}
        if len(results) == 1:
            import json
            assert "Verified measurement: 42." in json.dumps(results[-1])
            return "mutate_file", {"path": "activity-browser-result.md",
                                   "expected_digest": None,
                                   "content": "Measured result: 42.\n"}
        if len(results) == 2:
            return "attention", {"op": "plan", "options": [rest(300)]}
        if len(results) == 3:
            return "work", {"op": "report", "kind": "result",
                            "note": "Measurement synthesis ready.",
                            "artifact_path": "activity-browser-result.md"}
    elif "BROWSER_BUILD_SOURCE" in text and not results:
        return "mutate_file", {"path": "activity-browser-source.md",
                               "expected_digest": None,
                               "content": "Verified measurement: 42.\n"}
    elif "BROWSER_SET_REST" in text and not results:
        return "attention", {"op": "plan", "options": [rest(300)]}
    elif "BROWSER_SET_WORK" in text and not results:
        return "attention", {"op": "plan", "options": [
            work("synthesis", "ACTIVITY_BROWSER_BUILD")]}
    return None


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    with pytest.MonkeyPatch.context() as patch:
        make_app, requests = fixture_app(Path(args.data_dir), patch, decide,
                                         limit=4, rounds=6)
        app = make_app()

        @app.get("/__activity/status")
        def status():
            runtime = app.state.pages.runtime
            roots = runtime.causal_ledger.list_events(world_id=runtime.world_id, limit=100)
            return {"requests": len(requests), "world": runtime.world_id,
                    "subject": runtime.continuity_engram_id,
                    "roots": [{"id": event.id, "center": event.center_id,
                               "subject": event.engram_id, "status": event.status.value,
                               "selection": event.metadata["activity_selection"]}
                              for event in roots
                              if event.metadata.get("context_pulse") == "intended_activity"]}

        route = app.router.routes.pop()
        app.router.routes.insert(next(i for i, value in enumerate(app.router.routes)
                                      if getattr(value, "path", None) == "/{route:path}"), route)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
