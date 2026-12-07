"""Browser-only transport fixture for native activity-plan acceptance.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import argparse
import json
import os
import random
from pathlib import Path
import sys

import pytest
import uvicorn

if os.environ.get("PER_PULSE_INSTALLED_WHEEL") == "1":
    import importlib
    import importlib.metadata

    prefix = Path(sys.prefix).resolve()
    assert sys.prefix != sys.base_prefix, "Use an isolated wheel installation"
    assert sys.flags.isolated, "Do not import product code from the checkout"
    for name in ("per_pulse.app", "pulse_system", "pulse_harness"):
        module = importlib.import_module(name)
        assert Path(module.__file__).resolve().is_relative_to(prefix), module.__file__
    from per_pulse.app import default_web_dir
    web = default_web_dir().resolve()
    assert web.is_relative_to(prefix) and (web / "index.html").is_file(), web
    print("Installed native activity journey:", importlib.metadata.version("per-pulse"),
          "assets:", web, flush=True)

# Only the explicit model transport fixture is loaded from the test checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "per_pulse"))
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


def held_replacement_decider(text, results):
    messages = json.loads(text)
    first = json.dumps(messages[0])
    if any(m["role"] == "system" and m["content"].startswith(
            "Internal provider continuation, not a user message.")
            for m in messages[1:]):
        if not results:
            return "mutate_file", {"path": "obsolete-browser-result.md",
                                   "expected_digest": None, "content": "Obsolete.\n"}
        return None
    if "BROWSER_HELD_PLAN" in first and not results:
        return "attention", {"op": "plan", "options": [
            work("measurement", "BROWSER_HELD_MEASUREMENT")]}
    if "BROWSER_HELD_MEASUREMENT" in first and not results:
        return "mutate_file", {"path": "held-browser-measurement.md",
                               "expected_digest": None, "content": "Confirmed measurement: 42.\n"}
    if "Archive only the confirmed measurement" in first and not results:
        return "attention", {"op": "plan", "options": [
            work("measurement", "BROWSER_ARCHIVE_MEASUREMENT"), rest(300)]}
    if "BROWSER_ARCHIVE_MEASUREMENT" in first:
        if not results:
            return "read_file", {"path": "held-browser-measurement.md"}
        if len(results) == 1:
            assert "Confirmed measurement: 42." in json.dumps(results[-1])
            return "mutate_file", {"path": "held-browser-archive.md",
                                   "expected_digest": None, "content": "Archived measurement: 42 units.\n"}
        if len(results) == 2:
            return "work", {"op": "report", "kind": "result",
                            "note": "Archived measurement.", "artifact_path": "held-browser-archive.md"}
    return None


def learning_decider(directory):
    # The first process creates the source. Reopened processes exercise the
    # same activity purpose with the actual source available to read.
    # After a completed piece of work, the fixture chooses a real local rest
    # plan before replying. Otherwise the repeating work plan may admit another
    # activation in the interval between completion and the human's Pause click.
    source_phase = not (directory / "workspace" / "rated-browser-source.md").exists()

    def choose(text, results):
        if "BROWSER_RATE_CLEAR" in text and not results:
            return "attention", {"op": "clear_plan"}
        if "BROWSER_RATE_SOURCE" in text and not results:
            return "attention", {"op": "plan", "options": [
                work("review", "ACTIVITY_BROWSER_REVIEW")]}
        if "BROWSER_RATE_REST" in text and not results:
            return "attention", {"op": "plan", "options": [
                work("review", "ACTIVITY_BROWSER_REVIEW"), dict(rest(300), weight=3)]}
        if "BROWSER_RATE_TARGET" in text:
            if not results:
                return "posture", {"op": "find", "query": "Rated source result"}
            if len(results) == 1:
                found = results[0]["output"]["experiences"]
                mode = os.environ.get("PER_PULSE_SHARED_ACTIVITY_EXPERIENCE", "0")
                aliases = mode == "3"
                source = next(e for e in found if e["title"] == "Rated source result") if aliases else found[0]
                alternative = next(e for e in found if e["title"] == "Rated source result (alternative)") if aliases else source
                shared = mode == "1"
                if mode in ("2", "3"):
                    return "attention", {"op": "plan", "options": [
                        dict(work("recheck", "ACTIVITY_BROWSER_RECHECK"), rated_experience_id=source["id"]),
                        dict(work("recheck-alt", "ACTIVITY_BROWSER_RECHECK_ALTERNATIVE"), weight=1 if aliases else 2,
                             rated_experience_id=alternative["id"]),
                        dict(work("fallback", "ACTIVITY_BROWSER_FALLBACK"), weight=2 if aliases else 3),
                        dict(rest(60), weight=0)]}
                target = work("review", "ACTIVITY_BROWSER_REVIEW") if shared else work(
                    "recheck", "ACTIVITY_BROWSER_RECHECK")
                fallback = work("fallback", "ACTIVITY_BROWSER_FALLBACK")
                if shared:
                    fallback["rated_experience_id"] = source["id"]
                return "attention", {"op": "plan", "options": [
                    dict(target, rated_experience_id=source["id"]),
                    fallback, dict(rest(60), weight=0)]}
        if "ACTIVITY_BROWSER_REVIEW" in text or "ACTIVITY_BROWSER_RECHECK" in text:
            if source_phase and not results:
                return "mutate_file", {"path": "rated-browser-source.md",
                                       "expected_digest": None,
                                       "content": "Verified source: 42.\n"}
            if source_phase and len(results) == 1:
                return "attention", {"op": "plan", "options": [rest(300)]}
            if not source_phase:
                if not results:
                    return "read_file", {"path": "rated-browser-source.md"}
                if len(results) == 1:
                    assert "Verified source: 42." in json.dumps(results[-1])
                    return "mutate_file", {"path": "rated-browser-review.md",
                                           "expected_digest": None,
                                           "content": "Reviewed source: 42.\n"}
                if len(results) == 2:
                    return "attention", {"op": "plan", "options": [rest(300)]}
                if len(results) == 3:
                    return "work", {"op": "report", "kind": "result",
                                    "note": "Review complete.",
                                    "artifact_path": "rated-browser-review.md"}
        if "ACTIVITY_BROWSER_FALLBACK" in text:
            if not results:
                return "mutate_file", {"path": "rated-browser-fallback.md",
                                       "expected_digest": None,
                                       "content": "Fallback result.\n"}
            if len(results) == 1:
                return "attention", {"op": "plan", "options": [rest(300)]}
            if len(results) == 2:
                return "work", {"op": "report", "kind": "result",
                                "note": "Fallback complete.",
                                "artifact_path": "rated-browser-fallback.md"}
        return None
    return choose


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--learning", action="store_true")
    parser.add_argument("--held-replacement", action="store_true")
    parser.add_argument("--observation", action="store_true")
    args = parser.parse_args()
    with pytest.MonkeyPatch.context() as patch:
        if args.learning:
            from pulse_system.core.pulse import activity_policy
            original = activity_policy.sample
            patch.setattr(activity_policy, "sample",
                          lambda options, now, seq: original(options, now, seq, random.Random(
                              19 if os.environ.get("PER_PULSE_SHARED_ACTIVITY_EXPERIENCE") == "3" else 5)))
        if args.held_replacement:
            from pulse_system.core.pulse import activity_policy
            original = activity_policy.sample
            rng = random.Random(4)
            patch.setattr(activity_policy, "sample", lambda options, now, seq:
                          original(options, now, seq, rng) if len(options) == 2
                          else original(options, now, seq))
        choose = (held_replacement_decider if args.held_replacement else
                  learning_decider(Path(args.data_dir)) if args.learning else decide)
        # The learning journey isolates the three intended activity roots
        # under the same finite admission limit. Learned cross-context edges
        # can otherwise admit a genuine unrelated Home propagation between
        # browser actions. Dedicated propagation journeys exercise that lane.
        make_app, requests = fixture_app(Path(args.data_dir), patch, choose,
                                         limit=4, rounds=6,
                                         adaptive_connections=not (args.learning or args.held_replacement),
                                         include_history=args.held_replacement)
        observation = None
        if args.observation:
            # Reuse the Native regression's explicit provider decisions.
            from test_observation_learning_continuation import ObservationFixture
            from per_pulse.app import create_app
            from per_pulse.service import PulseSettings

            patch.setenv("P_PULSE_EXPERT_COMPUTATION", "0")
            observation = ObservationFixture(patch.setenv)
            requests = observation.requests
            app = create_app(Path(args.data_dir), posture=True,
                             model_factory=observation.factory,
                             pulse=PulseSettings(enabled=True, spontaneous_rate=0,
                                 refractory_seconds=0, check_interval_seconds=.01,
                                 adaptive_connections=False, max_background_pulses_per_hour=4,
                                 max_background_main_model_rounds_per_turn=6),
                             allow_workspace_actions=True, auto_apply_edits=True)
        else:
            app = make_app(posture=args.learning)

        @app.get("/__activity/status")
        def status(week: str | None = None):
            runtime = app.state.pages.runtime
            roots = runtime.causal_ledger.list_events(world_id=runtime.world_id, limit=100)
            captures = []
            experiences = []
            if observation is not None:
                captures = [r for r in runtime._native_posture._requests()
                            if r["arguments"]["op"] == "remember_reading"]
                experiences = runtime.harness.posture_memory.list_experiences(
                    subject_id=runtime.continuity_engram_id)
            accounting = {}
            if args.held_replacement:
                from pulse_system.service.weekly_requests import world_source_for_event
                reports = [event for event in roots if event.source.value == "self"
                           and event.metadata.get("stimulus_class") == "subject_reflection"
                           and event.content.startswith("Selected update from Work ")
                           and "Archived measurement." in event.content]
                accounting["reportInputs"] = [
                    {"id": event.id, "status": event.status.value,
                     "origin": world_source_for_event(runtime.causal_ledger, runtime.world_id, event.id)}
                    for event in reports]
                accounting["requestScopes"] = [
                    {"contextId": scope.context_id,
                     "archive": "BROWSER_ARCHIVE_MEASUREMENT" in text,
                     "report": "Archived measurement." in text}
                    for scope, text in requests]
                if week is not None:
                    ledger = runtime.storage.load_component_state(
                        f"autonomous-provider-week-v1:{runtime.world_id}:{week}"
                    ) or {}
                    accounting["completedOrigins"] = [
                        attempt["source_event_id"] for attempt in ledger.get("attempts", {}).values()
                        if attempt["status"] == "completed"]
            return {**accounting, "requests": len(requests), "world": runtime.world_id,
                    "observationCaptures": captures, "observationExperiences": experiences,
                    "selectedPaths": observation.selected_paths if observation is not None else [],
                    "subject": runtime.continuity_engram_id,
                    "admissions": [{"id": event.id, "center": event.center_id,
                                    "status": event.status.value,
                                    "lane": event.metadata.get("context_pulse"),
                                    "connection": event.metadata.get("context_connection_id")}
                                   for event in roots
                                   if event.metadata.get("context_pulse") in
                                   {"reentry", "first_departure", "provider_continuation", "intended_activity"}
                                   or event.metadata.get("context_connection_id")],
                    "roots": [{"id": event.id, "center": event.center_id,
                               "subject": event.engram_id, "status": event.status.value,
                               "selection": event.metadata["activity_selection"]}
                              for event in roots
                              if event.metadata.get("context_pulse") == "intended_activity"]}

        route = app.router.routes.pop()
        app.router.routes.insert(next(i for i, value in enumerate(app.router.routes)
                                      if getattr(value, "path", None) == "/{route:path}"), route)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
