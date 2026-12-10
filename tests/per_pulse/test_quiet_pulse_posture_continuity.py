"""An endogenous Work pulse can use an older lesson after context compaction.

The HTTP transport is explicitly synthetic. World admission, persisted
history, experience eligibility, file effects and Home return are native.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta
import json
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from material_fixture import MaterialFixture
from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from test_pulse_integration import client_for, eventually, page, view


@pytest.mark.parametrize("mode", [
    "quiet-pulse", "ordinary-followup", "oversized-current", "legacy-foreground",
    "changed-condition", "means-preview", "means-registration",
    "means-registration-bounded", "means-registration-sliced",
    "means-registration-hourly-rollover", "means-registration-token-rollover",
])
def test_quiet_pulse_recovers_compacted_current_work_task(tmp_path, monkeypatch, mode):
    token_rollover = mode == "means-registration-token-rollover"
    rolling_window = token_rollover or mode == "means-registration-hourly-rollover"
    autonomous_slice = mode == "means-registration-sliced" or rolling_window
    bounded_registration = mode == "means-registration-bounded" or autonomous_slice
    means = mode in {"means-preview", "means-registration"} or bounded_registration
    changed_condition = mode in {"changed-condition", "means-registration"} or bounded_registration
    background = mode in {"quiet-pulse", "changed-condition"} or means
    oversized = mode == "oversized-current"
    legacy_foreground = mode == "legacy-foreground"
    monkeypatch.setenv("QUIET_POSTURE_FIXTURE_KEY", "explicit-synthetic")
    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "32768" if legacy_foreground else "1024")
    lesson = "For interactive onboarding, offer the playable amber preview before intake."
    correction = "PRIVATE_ORIGINAL_CORRECTION: visitors should try the preview first."
    private_reply = "PRIVATE_ORIGINAL_REPLY: the first view is an intake form."
    task = "Prepare the interactive onboarding prototype for delivery."
    if changed_condition:
        task += " Mandatory registration must be completed first."
    advice = "CURRENT_EXPERIENCE_ADVICE: " + lesson
    exception_advice = "CURRENT_CONDITION_ADVICE: Complete mandatory registration before the preview."
    expected_file = "Mandatory registration first.\n" if changed_condition else "Playable amber preview.\n"
    source_contents = {"preview-source.txt": "Amber prototype interaction.\n",
                       "registration-source.txt": "Verified registration requirements.\n"}
    if means:
        advice += " Read the known preview source with read_file."
        exception_advice += " Use work inspect to find the registration source before read_file."
        expected_file = "Delivered: " + source_contents[
            "registration-source.txt" if changed_condition else "preview-source.txt"]
    stage = "source"
    work_context = None
    source = None
    source_artifacts = {}
    source_writes = []
    means_calls = []
    recovery_calls = []
    fixture_errors = []
    wire_calls = []
    inspection_pages = []
    inspection_message = None
    selected_source = None
    packets, decisions = [], []

    def factory(scope):
        def respond(request):
            nonlocal selected_source, inspection_message
            body = json.loads(request.content)
            messages = body["messages"]
            text = json.dumps(messages)
            active = stage == "quiet" and scope.context_id == work_context
            if "WORK_MATERIAL_JSON" in text:
                packet = next(row["content"] for row in messages
                              if "WORK_MATERIAL_JSON" in row["content"])
                if active:
                    packets.append(packet)
                if active and lesson in packet and '"candidate_response"' not in packet:
                    material = json.loads(packet.split("WORK_MATERIAL_JSON\n", 1)[1])
                    continuing = material["current_work"].get("continuing_user_task", {})
                    if means:
                        # The fork has no tool interface of its own. Its choice
                        # must use the host's current executor inventory.
                        assert not body.get("tools")
                        inventory = material["current_work"].get("executor_tools", {})
                        descriptors = {row["name"]: row for row in inventory.get("tools", [])}
                        if not {"work", "read_file", "mutate_file"} <= descriptors.keys():
                            return MaterialFixture.response("PASS")
                        assert inventory["source"] == "executor_model_request"
                        assert not descriptors["read_file"]["mutable"]
                        assert descriptors["mutate_file"]["mutable"]
                        assert descriptors["read_file"]["description"]
                        assert descriptors["work"]["description"]
                    # Deliberately explicit fixture: the exception can only
                    # change the action if the actual request reaches this fork.
                    if "Mandatory registration must be completed first." in continuing.get("content", ""):
                        return MaterialFixture.response(exception_advice)
                    return MaterialFixture.response(advice)
                return MaterialFixture.response("PASS")
            if stage == "recover-delivery" and scope.context_id == work_context:
                # The first activation wrote the exact version and prepared a
                # report, but its turn did not settle. Finish delivery from
                # the retained effect, either after a user request or a native
                # continuation, without repeating the file effect.
                if not recovery_calls:
                    if autonomous_slice:
                        assert "Internal provider continuation, not a user message." in text
                        assert "Return quiet-preview.txt to Home" not in text
                    else:
                        assert "Return quiet-preview.txt to Home" in text
                    assert selected_source is not None
                    recovery_calls.append("work")
                    return MaterialFixture.response(tool="work", sequence=1, arguments={
                        "op": "report", "kind": "result",
                        "note": "Delivered from the verified source.",
                        "artifact_path": "quiet-preview.txt",
                        "input_file_work_id": source,
                        "input_file_artifact_id": selected_source["id"],
                    })
                results = [json.loads(row["content"]) for row in messages
                           if row["role"] == "tool"]
                assert results and results[-1]["status"] == "succeeded", results
                return MaterialFixture.response("QUIET_DELIVERY_DONE")
            if active:
                results = [json.loads(row["content"]) for row in messages
                           if row["role"] == "tool"]
                if means:
                    # The first native tool is chosen from the contribution;
                    # the final output bytes come from the actual read result.
                    def call(tool, arguments):
                        means_calls.append(tool)
                        return MaterialFixture.response(tool=tool, arguments=arguments,
                                                        sequence=len(means_calls))
                    if not means_calls:
                        decisions.append(text)
                        assert advice in text or exception_advice in text
                        exposed = {tool["function"]["name"] for tool in body["tools"]}
                        first = json.loads(packets[0].split("WORK_MATERIAL_JSON\n", 1)[1])
                        projected = first["current_work"]["executor_tools"]
                        names = {row["name"] for row in projected["tools"]}
                        assert names <= exposed
                        assert len(names) + projected["omitted_tools"] == len(exposed)
                        if exception_advice in text:
                            return call("work", {"op": "inspect", "work_id": source,
                                                 "query": "registration", "include_files": True})
                        selected_source = source_artifacts["preview-source.txt"]
                        return call("read_file", {"path": selected_source["path"],
                                                  "expected_digest": selected_source["sha256"]})
                    assert results and results[-1]["status"] == "succeeded", results
                    output = results[-1]["output"]
                    if means_calls[0] == "work" and all(
                            name == "read_history" for name in means_calls[1:]):
                        # An inspection is a real tool result. Under the small
                        # context budget the host may page it rather than send
                        # its full JSON. Follow the exact saved receipt instead
                        # of inventing a file identity or bypassing the host.
                        if "context_window" in output:
                            window = output["context_window"]
                            assert window["state"] == "saved_result_available_by_page", window
                            assert inspection_message is None, window
                            inspection_message = window["message_id"]
                            return call("read_history", {"role": "tool",
                                "message_id": inspection_message, "offset": 0, "max_chars": 768})
                        if means_calls[-1] == "read_history":
                            assert output["kind"] == "historical_reference", output
                            assert output["source"]["message_id"] == inspection_message
                            assert output["offset"] == sum(map(len, inspection_pages))
                            inspection_pages.append(output["content"])
                            if output["next_offset"] is not None:
                                assert len(inspection_pages) < 32
                                return call("read_history", {"role": "tool",
                                    "message_id": inspection_message,
                                    "offset": output["next_offset"], "max_chars": 768})
                            original = json.loads("".join(inspection_pages))
                            assert original["status"] == "succeeded", original
                            output = original["output"]
                        receipt = next(row for row in output["completed_files"]
                                       if row["path"] == "registration-source.txt")
                        selected_source = source_artifacts[receipt["path"]]
                        assert receipt["artifact_id"] == selected_source["id"]
                        assert receipt["sha256"] == selected_source["sha256"]
                        return call("read_file", {"path": receipt["path"],
                                                  "expected_digest": receipt["sha256"]})
                    if means_calls[-1] == "read_file":
                        return call("mutate_file", {"path": "quiet-preview.txt",
                            "expected_digest": None, "content": "Delivered: " + output["content"]})
                    if means_calls[-1] == "mutate_file":
                        return call("work", {"op": "report", "kind": "result",
                            "note": "Delivered from the verified source.",
                            "artifact_path": "quiet-preview.txt",
                            "input_file_work_id": source,
                            "input_file_artifact_id": selected_source["id"]})
                    return MaterialFixture.response("QUIET_DELIVERY_DONE")
                if not results:
                    decisions.append(text)
                    return MaterialFixture.response(tool="mutate_file", arguments={
                        "path": "quiet-preview.txt", "expected_digest": None,
                        "content": ("Mandatory registration first.\n" if exception_advice in text
                                    else "Playable amber preview.\n" if advice in text else "Intake form.\n"),
                    })
                assert results[-1]["status"] == "succeeded", results
                if len(results) == 1:
                    # The Chat HTTP wire exposes status/output/error_code,
                    # not the Kernel's top-level action identity. A projected
                    # output may omit its nested receipt too. Use the native
                    # report-by-path contract for the file just written; the
                    # Home assertions below still require its exact action ID.
                    return MaterialFixture.response(tool="work", sequence=1, arguments={
                        "op": "report", "kind": "result", "note": "The preview is finished.",
                        "artifact_path": "quiet-preview.txt",
                    })
                return MaterialFixture.response("QUIET_DELIVERY_DONE")
            if stage == "source":
                if means and len(source_writes) < len(source_contents):
                    if source_writes:
                        results = [json.loads(row["content"]) for row in messages
                                   if row["role"] == "tool"]
                        assert results[-1]["status"] == "succeeded"
                    path = next(path for path in source_contents if path not in source_writes)
                    source_writes.append(path)
                    return MaterialFixture.response(tool="mutate_file", sequence=len(source_writes),
                        arguments={"path": path, "expected_digest": None,
                                   "content": source_contents[path]})
                return MaterialFixture.response(private_reply)
            if stage == "opening" and any(
                    row["role"] == "user" and task in row["content"] for row in messages):
                # A real long prior reply pushes the latest user input out of
                # the next provider window; the saved input remains intact.
                return MaterialFixture.response("LONG_PRIOR_REPLY " + "x" * 8000)
            return MaterialFixture.response("Ready.")

        def checked_respond(request):
            wire_calls.append(scope.context_id)
            try:
                return respond(request)
            except Exception as error:
                fixture_errors.append(f"{type(error).__name__}: {error}")
                raise

        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "quiet-posture-fixture",
            credential_env="QUIET_POSTURE_FIXTURE_KEY", max_retries=0),
            transport=httpx.MockTransport(checked_respond))

    # Four dependent calls plus the final reply cannot fit the default
    # four-round background slice. Exercise an explicitly configured longer
    # slice AND the default boundary with user or retained autonomous recovery.
    # For token rollover, leave activity slots free. One outstanding or
    # uncertain token reservation alone must prevent another admission.
    initial_hourly_limit = 3 if token_rollover else 1
    token_reservation = 8192
    settings = PulseSettings(enabled=True, spontaneous_rate=1,
        check_interval_seconds=0.02, refractory_seconds=0.05,
        max_background_pulses_per_hour=initial_hourly_limit, max_propagation_depth=0,
        max_background_provider_tokens_per_hour=token_reservation if token_rollover else None,
        background_provider_token_reservation=token_reservation,
        max_background_main_model_rounds_per_turn=8 if mode == "means-registration" else 4)
    options = dict(pulse=settings, model_factory=factory, posture=True,
                   allow_workspace_actions=True, auto_apply_edits=True)

    # Shift native application wall time only after shutting down the World.
    # All timestamps returned by the test clock remain genuine datetime values;
    # the shutdown evidence contract intentionally checks their exact type.
    # Physical elapsed-time waits and external libraries keep their real clocks.
    clock_offset = timedelta(0)

    class ClockType(type):
        def __instancecheck__(cls, value):
            return isinstance(value, datetime)

        def __subclasscheck__(cls, value):
            return issubclass(value, datetime)

        def __call__(cls, *args, **kwargs):
            return datetime(*args, **kwargs)

        def __getattr__(cls, name):
            # Parsing and constructors must not introduce a fake datetime type.
            return getattr(datetime, name)

    class WorldDateTime(metaclass=ClockType):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + clock_offset

        @classmethod
        def utcnow(cls):
            return datetime.utcnow() + clock_offset

    def advance_world_clock(offset):
        from datetime import timezone

        from pulse_system.core.runtime import shutdown

        nonlocal clock_offset
        assert offset > clock_offset
        clock_offset = offset
        for name, module in tuple(sys.modules.items()):
            if (module is not None and module is not shutdown
                    and name.split(".", 1)[0] in {"pulse_system", "pulse_harness", "per_pulse"}
                    and vars(module).get("datetime") is datetime):
                monkeypatch.setattr(module, "datetime", WorldDateTime)

        # Unlike the other clock aliases, shutdown.datetime is also the exact
        # type authority for persisted evidence. Use its existing injectable UTC
        # clocks, including the defaults captured by imported callers, rather
        # than replacing that authority or relaxing the validator.
        def shifted_utc_now():
            return WorldDateTime.now(timezone.utc)

        monkeypatch.setattr(shutdown, "_utc_now", shifted_utc_now)
        for function in (shutdown.component_report, shutdown.ShutdownReportBuilder.__init__):
            defaults = function.__kwdefaults__
            assert defaults is not None and "utc_clock" in defaults
            monkeypatch.setattr(function, "__kwdefaults__",
                                {**defaults, "utc_clock": shifted_utc_now})
        observed = shifted_utc_now()
        assert shutdown.datetime is datetime
        assert type(observed) is datetime
        assert type(WorldDateTime.fromisoformat(observed.isoformat())) is datetime
        assert shutdown._aware_utc(observed, "fixture_clock") == observed

    def pause(client, paused):
        response = client.patch("/api/pulse", json={"paused": paused})
        assert response.status_code == 200, response.text

    def hold(client, work):
        response = client.patch(f"/api/pulse/contexts/{work}", json={"paused": True})
        assert response.status_code == 200, response.text

    def reply(client, work, marker, count):
        def checked_view():
            assert not fixture_errors, fixture_errors
            return view(client, work)
        return eventually(checked_view, lambda state:
            state["page"]["status"] == "idle" and sum(
                row["role"] == "assistant" and marker in row["content"]
                for row in state["messages"]) >= count, timeout=20)

    with client_for(tmp_path, **options) as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        pause(client, True)
        hold(client, "home")
        world, subject = runtime.world_id, runtime.continuity_engram_id
        source = page(client, "Original design", "Design the first screen.")
        original = reply(client, source, private_reply, 1)
        if means:
            source_artifacts.update({row["path"]: row for row in
                                     pages.artifacts.snapshot(source)["artifacts"]})
            assert set(source_artifacts) == set(source_contents)
        original_id = next(row["id"] for row in original["messages"]
                           if row["role"] == "assistant" and private_reply in row["content"])
        feedback = client.post(f"/api/pages/{source}/messages", json={"content": correction})
        assert feedback.status_code == 202, feedback.text
        reply(client, source, private_reply, 2)
        saved = pages.learning.create(source, {
            "sourceMessageId": original_id, "feedbackMessageId": feedback.json()["messageId"],
            "title": "Interactive onboarding", "lesson": lesson,
            "conditions": {"all": ["The visitor can try the central experience."]},
            "counterexamples": ["Mandatory registration."],
            "shift": {"understanding": "Identify the visitor's first useful interaction.",
                      "candidates": "Prefer the playable preview.",
                      "delivery": "Return a preview the visitor can try."},
            "scope": "subject",
        })["experience"]
        hold(client, source)
        memory = runtime.harness.posture_memory
        for index in range(180):
            memory.add_experience(
                experience_id=f"quiet-decoy-{index:03d}", subject_id=subject,
                context_id="work:fixture-decoys", title=f"Routine {index}",
                encounter={"situation": "Routine", "action": "Routine", "outcome": "Routine"},
                source={"kind": "synthetic_fixture", "message_id": f"routine-{index}"},
                record_type="constructed_fixture", scope="subject",
                lesson="Inspect the routine inventory.", conditions="Inventory is requested.",
                counterexamples=["An unrelated task."],
                shift={"understanding": "Read the inventory.",
                       "candidates": "Check the count.", "delivery": "Return the count."},
            )
        stage = "opening"
        work = page(client, "Later deliverable", "Start.")
        work_context = "work:" + pages._front(work).center_id
        reply(client, work, "Ready.", 1)
        if not oversized:
            sent = client.post(f"/api/pages/{work}/messages", json={"content": task})
            assert sent.status_code == 202, sent.text
            reply(client, work, "LONG_PRIOR_REPLY", 1)
        scope = pages.execution._scope(work)
        if legacy_foreground:
            # Upgrade history from older builds, not additional human prompts.
            from pulse_harness.core import TurnStatus

            store = runtime.harness.kernel.store
            for index in range(12):
                turn = scope.for_turn(f"legacy-foreground-{index}")
                store.create_turn(turn, "")
                store.append_transcript(turn, role="user", content="",
                                        item_id="user-prompt:" + turn.turn_id)
                store.set_turn_status(turn, TurnStatus.CANCELLED)
            latest = store.search_transcript(scope, "", role="user", limit=2,
                                             newest_first=True)
            assert [row["content"] for row in latest] == ["", ""]
        packet = runtime.harness.expert.posture_materials(scope)
        assert saved["id"] not in {item["id"] for item in packet["episodes"]}
        assert not runtime.causal_ledger.list_events(kind="spontaneous", limit=20)
        assert client.get("/api/pulse").json()["paused"]

    stage = "quiet"
    with ExitStack() as stack:
        client = stack.enter_context(TestClient(create_app(tmp_path, **options), base_url="http://localhost"))
        pages = client.app.state.pages
        runtime = pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert client.get("/api/pulse").json()["paused"]
        assert not decisions
        if background:
            pause(client, False)
        else:
            # The same long Work is resumed by an ordinary user message
            # while autonomous activity remains paused.
            current = ("notes " * 1500 + "Return the preview."
                       if oversized else "Finish it.")
            sent = client.post(f"/api/pages/{work}/messages", json={"content": current})
            assert sent.status_code == 202, sent.text
        if bounded_registration:
            def failed_view():
                assert not fixture_errors, fixture_errors
                return view(client, work)
            stopped = eventually(failed_view, lambda state:
                state["execution"]["failureCode"] == "autonomous_round_slice_complete"
                and state["page"]["status"] != "working", timeout=20)
            original_artifact, = stopped["artifacts"]
            assert original_artifact["path"] == "quiet-preview.txt"
            assert pages.artifacts.read(work, original_artifact["id"])["content"] == expected_file
            assert means_calls == ["work", "read_file", "mutate_file", "work"]
            pause(client, True)
            assert not any((row.get("reportedArtifact") or {}).get("artifactId")
                           == original_artifact["id"] for row in view(client, "home")["messages"])
            status = client.get("/api/pulse").json()
            assert status["budget"]["remaining"] == (2 if token_rollover else 0)
            if token_rollover:
                tokens = status["providerTokenBudget"]
                assert tokens["limit"] == tokens["reservationPerAdmission"] == token_reservation
                assert tokens["trackedAdmissions"] == 1
                assert tokens["charged"] >= token_reservation
                assert tokens["remaining"] == 0
            root, = runtime.causal_ledger.list_events(kind="spontaneous", limit=20)
            assert root.metadata["context_pulse"] == "reentry"
            eventually(lambda: pages.pulse_status()["pendingContinuationsByPage"],
                       lambda rows: rows == [{"pageId": work, "count": 1}], timeout=20)
            original_mtime = (tmp_path / "workspace" / "quiet-preview.txt").stat().st_mtime_ns
            original_user_messages = [row["content"] for row in stopped["messages"] if row["role"] == "user"]
            stage = "recover-delivery"
            if autonomous_slice:
                # Model rounds remain four. Disable fresh spontaneous reentry
                # so only the retained causal child can finish this delivery.
                # The rolling-window case keeps the original hourly limit.
                calls_before_hold = len(wire_calls)
                stack.close()
                hourly_limit = initial_hourly_limit if rolling_window else 2
                options = {**options, "pulse": replace(settings,
                    max_background_pulses_per_hour=hourly_limit, spontaneous_rate=0)}
                if rolling_window:
                    advance_world_clock(timedelta(minutes=30))
                    client = stack.enter_context(TestClient(create_app(tmp_path, **options),
                                                            base_url="http://localhost"))
                    pages = client.app.state.pages
                    runtime = pages.runtime
                    assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
                    assert client.get("/api/pulse").json()["paused"]
                    eventually(lambda: pages.pulse_status()["pendingContinuationsByPage"],
                               lambda rows: rows == [{"pageId": work, "count": 1}], timeout=20)
                    time.sleep(0.15)
                    only_root, = runtime.causal_ledger.list_events(kind="spontaneous", limit=20)
                    assert only_root.id == root.id and only_root.created_at == root.created_at
                    budget = client.get("/api/pulse").json()["budget"]
                    assert (budget["limit"], budget["used"], budget["remaining"]) == (
                        hourly_limit, 1, hourly_limit - 1)
                    if token_rollover:
                        tokens = client.get("/api/pulse").json()["providerTokenBudget"]
                        assert tokens["limit"] == tokens["reservationPerAdmission"] == token_reservation
                        assert tokens["trackedAdmissions"] == 1
                        assert tokens["charged"] >= token_reservation
                        assert tokens["remaining"] == 0
                    assert len(wire_calls) == calls_before_hold
                    assert (tmp_path / "workspace" / "quiet-preview.txt").stat().st_mtime_ns == original_mtime
                    assert not any((row.get("reportedArtifact") or {}).get("artifactId")
                                   == original_artifact["id"] for row in view(client, "home")["messages"])
                    stack.close()
                    # Simulate an overnight/offline gap without rewriting a
                    # single ledger row or relaxing the hourly admission cap.
                    advance_world_clock(timedelta(hours=1, seconds=5))
                client = stack.enter_context(TestClient(create_app(tmp_path, **options),
                                                        base_url="http://localhost"))
                pages = client.app.state.pages
                runtime = pages.runtime
                assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
                assert client.get("/api/pulse").json()["paused"]
                # Admission reserves a slot even during an operator hold.
                # Pause gates dispatch, not retention of a safe causal child.
                queued = eventually(
                    lambda: runtime.causal_ledger.list_events(kind="spontaneous", limit=20),
                    lambda rows: len(rows) == 2, timeout=20)
                retained, = [row for row in queued if row.metadata["context_pulse"] == "provider_continuation"]
                assert retained.parent_event_id == root.id
                assert retained.center_id == root.center_id
                assert retained.status.value == "queued"
                budget = client.get("/api/pulse").json()["budget"]
                assert (budget["limit"], budget["used"], budget["remaining"]) == (
                    hourly_limit, 1 if token_rollover else hourly_limit,
                    hourly_limit - 1 if token_rollover else 0)
                if token_rollover:
                    tokens = client.get("/api/pulse").json()["providerTokenBudget"]
                    # The old terminal root aged out. Only the queued child
                    # is a future liability; it has not executed while paused.
                    assert tokens["limit"] == tokens["reservationPerAdmission"] == token_reservation
                    assert tokens["trackedAdmissions"] == 1
                    assert tokens["charged"] == tokens["unaccountedReservations"] == token_reservation
                    assert tokens["remaining"] == tokens["accountedTokens"] == 0
                if rolling_window:
                    assert retained.created_at > root.created_at + timedelta(hours=1)
                # Several scheduler checks while held must not dispatch the
                # reserved child, repeat a write, or deliver an unsettled report.
                time.sleep(0.15)
                assert runtime.causal_ledger.get_event(retained.id).status.value == "queued"
                assert len(runtime.causal_ledger.list_events(kind="spontaneous", limit=20)) == 2
                assert not recovery_calls
                assert len(wire_calls) == calls_before_hold
                assert (tmp_path / "workspace" / "quiet-preview.txt").stat().st_mtime_ns == original_mtime
                assert not any((row.get("reportedArtifact") or {}).get("artifactId")
                               == original_artifact["id"] for row in view(client, "home")["messages"])
                pause(client, False)
            else:
                sent = client.post(f"/api/pages/{work}/messages", json={
                    "content": "Return quiet-preview.txt to Home with the registration source already read."})
                assert sent.status_code == 202, sent.text
        settled = reply(client, work, "QUIET_DELIVERY_DONE", 1)
        if bounded_registration:
            delivered_artifact, = pages.artifacts.snapshot(work)["artifacts"]
            assert delivered_artifact["id"] == original_artifact["id"]
            assert delivered_artifact["sha256"] == original_artifact["sha256"]
            assert recovery_calls == ["work"]
            assert (tmp_path / "workspace" / "quiet-preview.txt").stat().st_mtime_ns == original_mtime
            if autonomous_slice:
                assert [row["content"] for row in settled["messages"] if row["role"] == "user"] == original_user_messages
        if background:
            impulses = eventually(
                lambda: runtime.causal_ledger.list_events(kind="spontaneous", limit=20),
                lambda rows: len(rows) == (2 if autonomous_slice else 1) and (
                    bounded_registration and not autonomous_slice
                    or any(row.status.value == "settled" for row in rows)), timeout=20)
            impulse, = [row for row in impulses if row.metadata["context_pulse"] == "reentry"]
            if autonomous_slice:
                child, = [row for row in impulses if row.metadata["context_pulse"] == "provider_continuation"]
                assert child.id == retained.id
                assert child.parent_event_id == impulse.id == root.id
                assert child.status.value == "settled"
                assert child.center_id == impulse.center_id
            assert impulse.content is None
            assert impulse.center_id == pages._front(work).center_id
            assert client.get("/api/pulse").json()["budget"]["remaining"] == (2 if token_rollover else 0)
        else:
            assert client.get("/api/pulse").json()["paused"]
            assert not runtime.causal_ledger.list_events(kind="spontaneous", limit=20)
            assert client.get("/api/pulse").json()["budget"]["remaining"] == 1
        assert len(decisions) == 1
        first_packet = json.loads(packets[0].split("WORK_MATERIAL_JSON\n", 1)[1])
        rows = first_packet["current_work"]["messages"]
        if legacy_foreground:
            assert not any(row.get("item_id") == "context-window:omitted" for row in rows)
            assert any(row["role"] == "user" and task in row["content"] for row in rows)
            assert any(row.get("item_id", "").startswith("user-prompt:legacy-foreground-")
                       for row in rows)
        else:
            if not oversized:
                assert any(row.get("item_id") == "context-window:omitted" for row in rows)
            assert all(task not in row["content"] for row in rows if row["role"] == "user")
        if oversized:
            assert any("This is only a preview." in row["content"]
                       for row in rows if row["role"] == "user")
            assert all(current not in row["content"] for row in rows)
        assert lesson in packets[0] and saved["id"] in packets[0]
        if changed_condition:
            continuing = first_packet["current_work"]["continuing_user_task"]
            assert continuing["content"] == task
            scope = pages.execution._scope(work)
            row = runtime.harness.kernel.store.read_transcript_message(
                scope, continuing["message_id"], role="user")
            assert row["content"] == task and row["event_id"] == continuing["event_id"]
            assert exception_advice in decisions[0] and advice not in decisions[0]
        else:
            assert advice in decisions[0]
        assert all(private_reply not in p and correction not in p for p in packets + decisions)
        artifact = next(row for row in pages.artifacts.snapshot(work)["artifacts"]
                        if row["path"] == "quiet-preview.txt")
        assert pages.artifacts.read(work, artifact["id"])["content"] == expected_file
        report = eventually(lambda: view(client, "home"), lambda state: any(
            (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"]
            for row in state["messages"]), timeout=20)
        returned = next(row for row in report["messages"]
                        if (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"])
        result_id = next(row["id"] for row in settled["messages"]
                         if row["role"] == "assistant" and "QUIET_DELIVERY_DONE" in row["content"])
        assert (returned["sourcePageId"], returned["sourceMessageId"]) == (work, result_id)
        if means:
            effect_path = [name for name in means_calls if name != "read_history"]
            assert effect_path == (["work", "read_file", "mutate_file", "work"] if changed_condition
                                   else ["read_file", "mutate_file", "work"])
            if inspection_message is not None:
                assert inspection_pages and "completed_files" in "".join(inspection_pages)
            assert returned["inputArtifact"]["pageId"] == source
            assert returned["inputArtifact"]["artifactId"] == selected_source["id"]
            assert returned["inputArtifact"]["sha256"] == selected_source["sha256"]
        pause(client, True)

    with TestClient(create_app(tmp_path, **options), base_url="http://localhost") as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert client.get("/api/pulse").json()["paused"]
        status = client.get("/api/pulse").json()
        assert status["budget"]["remaining"] == (2 if token_rollover else 0 if background else 1)
        if token_rollover:
            tokens = status["providerTokenBudget"]
            assert tokens["limit"] == tokens["reservationPerAdmission"] == token_reservation
            assert tokens["trackedAdmissions"] == 1
            # No new grant or enlarged cap was required for the resumed Work.
        assert pages.artifacts.read(work, artifact["id"])["content"] == expected_file
        if means:
            assert pages.artifacts.read(source, selected_source["id"])["content"] == source_contents[selected_source["path"]]
            returned = next(row for row in view(client, "home")["messages"]
                            if (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"])
            assert returned["inputArtifact"]["artifactId"] == selected_source["id"]
        if background:
            if not bounded_registration:
                assert runtime.causal_ledger.get_event(impulse.id).status.value == "settled"
            if autonomous_slice:
                assert runtime.causal_ledger.get_event(child.id).status.value == "settled"
                assert (tmp_path / "workspace" / "quiet-preview.txt").stat().st_mtime_ns == original_mtime
            pause(client, False)
            time.sleep(0.15)
        assert len(decisions) == 1
        assert len(runtime.causal_ledger.list_events(kind="spontaneous", limit=20)) == (2 if autonomous_slice else int(background))


def test_legacy_empty_pulses_do_not_hide_durable_task_cues(tmp_path):
    from types import SimpleNamespace

    from pulse_harness.core import HarnessScope, HarnessStore
    from pulse_system.service.expert_computation import ExpertRuntime

    scope = HarnessScope("world", "subject", "session", 0, "owner",
                         context_id="work:current")
    store = HarnessStore(tmp_path / "history.db")
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None,
                           history_scopes=lambda current: (scope,))
    try:
        store.create_session(scope)

        def saved(turn_id, prompt):
            turn = scope.for_turn(turn_id)
            store.create_turn(turn, prompt)
            store.append_transcript(turn, role="user", content=prompt,
                                    item_id="user-prompt:" + turn_id)
            return turn

        saved("actual-task", "Prepare the interactive onboarding prototype for delivery.")
        for index in range(12):
            saved("legacy-pulse-" + str(index), "")
        quiet = saved("quiet-current", "")
        raw = store.search_transcript(scope, "", role="user", limit=2,
                                      newest_first=True, exclude_turn_id=quiet.turn_id)
        assert [row["content"] for row in raw] == ["", ""]
        for messages in (
            [{"role": "user", "content": "", "item_id": "user-prompt:quiet-current"}],
            [{"role": "system", "content": "Omitted history",
              "item_id": "context-window:omitted"}],
        ):
            request = SimpleNamespace(scope=quiet, messages=messages)
            assert "onboarding" in expert.task_terms(request, store)

        # A quota-resumed continuation is a system item, not a new user
        # prompt. Even before the context window compacts, legacy empty
        # Pulse rows must not displace the actual task.
        internal = scope.for_turn("resumed")
        notice = "Internal provider continuation, not a user message."
        store.create_turn(internal, notice)
        store.append_transcript(internal, role="system", content=notice,
                                item_id="internal-input:resumed")
        complete = [
            {"role": "user",
             "content": "Prepare the interactive onboarding prototype for delivery.",
             "item_id": "user-prompt:actual-task"},
            *({"role": "user", "content": "",
               "item_id": "user-prompt:legacy-pulse-" + str(index)}
              for index in range(12)),
            {"role": "system", "content": notice, "item_id": "internal-input:resumed"},
        ]
        for messages in (complete, [
            {"role": "system", "content": "Omitted history",
             "item_id": "context-window:omitted"},
            complete[-1],
        ]):
            request = SimpleNamespace(scope=internal, messages=messages)
            cues = expert.task_terms(request, store)
            assert "onboarding" in cues and "continuation" not in cues

        followup = saved("foreground-followup", "Finish it.")
        request = SimpleNamespace(scope=followup, messages=[
            *complete[:-1],
            {"role": "user", "content": "Finish it.",
             "item_id": "user-prompt:foreground-followup"},
        ])
        cues = expert.task_terms(request, store)
        assert "finish" in cues and "onboarding" in cues

        fresh = saved("fresh", "Check the quarterly inventory totals.")
        request = SimpleNamespace(scope=fresh, messages=[
            {"role": "user", "content": "Check the quarterly inventory totals.",
             "item_id": "user-prompt:fresh"}])
        cues = expert.task_terms(request, store)
        assert "inventory" in cues and "onboarding" not in cues
    finally:
        expert.close()
        store.close()


def test_oversized_input_uses_saved_purpose_not_preview_boilerplate(tmp_path):
    from types import SimpleNamespace

    from pulse_harness.core import HarnessScope, HarnessStore
    from pulse_harness.core.context_window import fit_context
    from pulse_system.service.expert_computation import ExpertRuntime

    scope = HarnessScope("world", "subject", "session", 0, "owner",
                         context_id="work:current")
    store = HarnessStore(tmp_path / "history.db")
    expert = ExpertRuntime(tmp_path / "expert.db", guard=lambda: None,
                           history_scopes=lambda current: (scope,))
    try:
        store.create_session(scope)
        turn = scope.for_turn("large")
        text = "notes " * 1500 + "Return the preview."
        store.create_turn(turn, text)
        store.append_transcript(turn, role="user", content=text,
                                item_id="user-prompt:large")
        original = {"role": "user", "content": text, "item_id": "user-prompt:large",
                    "message_id": "saved-task", "transcript_seq": 1}
        projected = fit_context((original,), 1024)
        assert projected != (original,)
        assert "This is only a preview." in projected[0]["content"]
        request = SimpleNamespace(scope=turn, messages=projected)
        assert expert.task_terms(request, store) == ("preview", "return")
        assert store.get_turn(turn).prompt == text
    finally:
        expert.close()
        store.close()

def test_resumed_provider_allowance_recovers_older_experience_after_legacy_empty_inputs(
        tmp_path, monkeypatch):
    """A real held Work resumes its user purpose, not empty historical inputs.

    Legacy empty transcript rows are seeded explicitly to exercise upgrade
    compatibility. All new work, quota admission, continuation, effects and
    delivery run through the native World and Kernel.
    """
    from autonomous_practice_fixture import response
    from pulse_harness.core import TurnStatus
    from test_weekly_host import _enqueue_self

    monkeypatch.setenv("QUIET_POSTURE_FIXTURE_KEY", "explicit-synthetic")
    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "32768")
    task = "Prepare the interactive onboarding prototype for delivery."
    lesson = "For interactive onboarding, offer the playable amber preview before intake."
    advice = "CURRENT_EXPERIENCE_ADVICE: " + lesson
    correction = "Visitors should try the preview first."
    original_reply = "The first view is an intake form."
    notice = "Internal provider continuation, not a user message."
    phase = "source"
    work_context = None
    packets, decisions = [], []

    def factory(scope):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            material = json.dumps(messages)
            active = phase == "resumed" and scope.context_id == work_context
            if "WORK_MATERIAL_JSON" in material:
                packet = next(row["content"] for row in messages
                              if "WORK_MATERIAL_JSON" in row["content"])
                if active:
                    packets.append(packet)
                return response(content=advice if active and lesson in packet
                                and '"candidate_response"' not in packet else "PASS")
            if phase == "source":
                return response(content=original_reply)
            if scope.context_id == work_context:
                if phase == "holding" and "WRITE_RESUME" in material:
                    return response(tool="mutate_file", call_id="retained-effect", arguments={
                        "path": "retained-before-hold.txt", "expected_digest": None,
                        "content": "Keep this exact effect.\n",
                    })
                if phase == "revision":
                    return response(content="REVISION_ACCEPTED")
                if active:
                    assert any(row["role"] == "system" and notice in row["content"]
                               for row in messages)
                    boundary = max(i for i, row in enumerate(messages)
                                   if row["role"] == "user" and row["content"] == task)
                    results = [json.loads(row["content"]) for row in messages[boundary:]
                               if row["role"] == "tool"]
                    if not results:
                        decisions.append(material)
                        return response(tool="mutate_file", call_id="resumed-preview", arguments={
                            "path": "resumed-preview.txt", "expected_digest": None,
                            "content": "Playable amber preview.\n" if advice in material
                            else "Intake form.\n",
                        })
                    assert all(row["status"] == "succeeded" for row in results), results
                    if len(results) == 1:
                        return response(tool="work", call_id="resumed-report", arguments={
                            "op": "report", "kind": "result", "note": "The preview is finished.",
                            "artifact_path": "resumed-preview.txt",
                        })
                    return response(content="RESUMED_DELIVERY_DONE")
            return response(content="Ready.")

        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "quiet-posture-fixture",
            credential_env="QUIET_POSTURE_FIXTURE_KEY", max_retries=0),
            transport=httpx.MockTransport(respond))

    options = dict(pulse=PulseSettings(enabled=True, spontaneous_rate=0,
                                     refractory_seconds=0, check_interval_seconds=0.02),
                   model_factory=factory, posture=True,
                   allow_workspace_actions=True, auto_apply_edits=True)

    def reply(client, work, marker, count=1):
        return eventually(lambda: view(client, work), lambda state:
            state["page"]["status"] == "idle" and sum(
                row["role"] == "assistant" and marker in row["content"]
                for row in state["messages"]) >= count, timeout=20)

    def allowance(client):
        return client.get("/api/pulse/weekly-usage").json()["usage"]

    def set_allowance(client, enabled, limit=None):
        payload = {"enabled": enabled}
        if limit is not None:
            payload["weeklyLimit"] = limit
        result = client.patch("/api/pulse/weekly-usage", json=payload)
        assert result.status_code == 200, result.text

    def queued_continuations(runtime):
        return [event for event in runtime.causal_ledger.list_events(
            world_id=runtime.world_id, limit=100)
                if event.metadata.get("context_pulse") == "provider_continuation"
                and event.status.value == "queued"]

    retained = tmp_path / "workspace" / "retained-before-hold.txt"
    with client_for(tmp_path, **options) as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        world, subject = runtime.world_id, runtime.continuity_engram_id
        source = page(client, "Original design", "Design the first screen.")
        original = reply(client, source, original_reply)
        original_id = next(row["id"] for row in original["messages"]
                           if row["role"] == "assistant")
        feedback = client.post(f"/api/pages/{source}/messages", json={"content": correction})
        assert feedback.status_code == 202, feedback.text
        reply(client, source, original_reply, 2)

        phase = "opening"
        work = page(client, "Later deliverable", "Start.")
        work_context = "work:" + pages._front(work).center_id
        reply(client, work, "Ready.")
        phase = "holding"
        set_allowance(client, True, 1)
        _enqueue_self(runtime, "WRITE_RESUME", "fixture-legacy-continuation",
                      center_id=pages._front(work).center_id)
        eventually(lambda: view(client, work), lambda state:
            state["execution"]["providerWaiting"] and len(state["artifacts"]) == 1,
            timeout=20)
        assert retained.read_bytes() == b"Keep this exact effect.\n"
        retained_mtime = retained.stat().st_mtime_ns
        continuation, = eventually(lambda: queued_continuations(runtime),
                                   lambda events: len(events) == 1, timeout=20)
        assert allowance(client)["consumed"] == 1

        # Foreground revision is still available while the autonomous allowance
        # is exhausted. Preserve the pending native continuation.
        phase = "revision"
        sent = client.post(f"/api/pages/{work}/messages", json={"content": task})
        assert sent.status_code == 202, sent.text
        eventually(lambda: view(client, work), lambda state:
            state["page"]["status"] != "working" and any(
                row["role"] == "assistant" and row["content"] == "REVISION_ACCEPTED"
                for row in state["messages"]), timeout=20)
        assert runtime.causal_ledger.get_event(continuation.id).status.value == "queued"
        assert allowance(client)["consumed"] == 1

        # Simulate persisted rows from a historical build; these are not new
        # user requests or fabricated model calls. They carry no effect.
        scope = pages.execution._scope(work)
        store = runtime.harness.kernel.store
        for index in range(12):
            turn = scope.for_turn(f"legacy-resumed-pulse-{index}")
            store.create_turn(turn, "")
            store.append_transcript(turn, role="user", content="",
                                    item_id="user-prompt:" + turn.turn_id)
            store.set_turn_status(turn, TurnStatus.CANCELLED)
        latest = store.search_transcript(scope, "", role="user", limit=2, newest_first=True)
        assert [row["content"] for row in latest] == ["", ""]

        saved = pages.learning.create(source, {
            "sourceMessageId": original_id, "feedbackMessageId": feedback.json()["messageId"],
            "title": "Interactive onboarding", "lesson": lesson,
            "conditions": {"all": ["The visitor can try the central experience."]},
            "counterexamples": ["Mandatory registration."],
            "shift": {"understanding": "Identify the visitor's first useful interaction.",
                      "candidates": "Prefer the playable preview.",
                      "delivery": "Return a preview the visitor can try."},
            "scope": "subject",
        })["experience"]
        for index in range(180):
            runtime.harness.posture_memory.add_experience(
                experience_id=f"resumed-decoy-{index:03d}", subject_id=subject,
                context_id="work:fixture-decoys", title=f"Routine {index}",
                encounter={"situation": "Routine", "action": "Routine", "outcome": "Routine"},
                source={"kind": "synthetic_fixture", "message_id": f"routine-{index}"},
                record_type="constructed_fixture", scope="subject",
                lesson="Inspect the routine inventory.", conditions="Inventory is requested.",
                counterexamples=["An unrelated task."],
                shift={"understanding": "Read the inventory.",
                       "candidates": "Check the count.", "delivery": "Return the count."},
            )
        packet = runtime.harness.expert.posture_materials(scope)
        assert saved["id"] not in {item["id"] for item in packet["episodes"]}

    phase = "resumed"
    with TestClient(create_app(tmp_path, **options), base_url="http://localhost") as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert allowance(client)["remaining"] == 0
        assert runtime.causal_ledger.get_event(continuation.id).status.value == "queued"
        assert not decisions
        set_allowance(client, True, 20)
        settled = reply(client, work, "RESUMED_DELIVERY_DONE")
        eventually(lambda: runtime.causal_ledger.get_event(continuation.id),
                   lambda event: event.status.value == "settled", timeout=20)
        assert len(decisions) == 1
        first_packet = json.loads(packets[0].split("WORK_MATERIAL_JSON\n", 1)[1])
        rows = first_packet["current_work"]["messages"]
        assert any(row["role"] == "system" and notice in row["content"] for row in rows)
        assert not any(row.get("item_id") == "context-window:omitted" for row in rows)
        assert sum(row["role"] == "user" and row["content"] == "" for row in rows) >= 2
        assert saved["id"] in packets[0] and lesson in packets[0]
        assert advice in decisions[0]
        artifact = next(row for row in pages.artifacts.snapshot(work)["artifacts"]
                        if row["path"] == "resumed-preview.txt")
        assert pages.artifacts.read(work, artifact["id"])["content"] == "Playable amber preview.\n"
        report = eventually(lambda: view(client, "home"), lambda state: any(
            (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"]
            for row in state["messages"]), timeout=20)
        returned = next(row for row in report["messages"]
                        if (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"])
        result_id = next(row["id"] for row in settled["messages"]
                         if row["role"] == "assistant" and "RESUMED_DELIVERY_DONE" in row["content"])
        assert (returned["sourcePageId"], returned["sourceMessageId"]) == (work, result_id)
        assert retained.read_bytes() == b"Keep this exact effect.\n"
        assert retained.stat().st_mtime_ns == retained_mtime
        set_allowance(client, False)
        used = allowance(client)["consumed"]
        assert 1 < used <= 20

    with TestClient(create_app(tmp_path, **options), base_url="http://localhost") as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert not allowance(client)["enabled"]
        assert allowance(client)["consumed"] == used
        assert pages.artifacts.read(work, artifact["id"])["content"] == "Playable amber preview.\n"
        assert retained.stat().st_mtime_ns == retained_mtime
        assert len(decisions) == 1
        assert runtime.causal_ledger.get_event(continuation.id).status.value == "settled"



def test_executor_means_inventory_respects_scope_and_budget():
    from types import SimpleNamespace

    from pulse_harness.core.contracts import ToolDescriptor
    from pulse_harness.plugins.expert_computation import canonical
    from pulse_harness.plugins.expert_work import executor_tool_inventory

    read = ToolDescriptor("read_file", "Read a version-pinned source.")
    mutate = ToolDescriptor("mutate_file", "Write a reversible file effect.",
                            mutable=True, requires_approval=True)
    irreversible = ToolDescriptor("other_effect", "External effect. " * 2000,
                                  mutable=True, requires_approval=True,
                                  auto_apply_supported=False)
    for descriptors in ((read,), (read, mutate, irreversible), ()):
        inventory = executor_tool_inventory(SimpleNamespace(tools=descriptors), byte_budget=1200)
        assert len(canonical({"executor_tools": inventory}).encode()) <= 1200
        assert {row["name"] for row in inventory["tools"]} == {d.name for d in descriptors}
        assert inventory["omitted_tools"] == 0
        for row, descriptor in zip(inventory["tools"], descriptors):
            assert row["mutable"] == descriptor.mutable
            assert row["requires_approval"] == descriptor.requires_approval
            assert row["auto_apply_supported"] == descriptor.auto_apply_supported
        if irreversible in descriptors:
            assert inventory["tools"][-1]["description_clipped"]
    bounded = executor_tool_inventory(SimpleNamespace(tools=(read, mutate, irreversible)),
                                      byte_budget=260)
    assert len(canonical({"executor_tools": bounded}).encode()) <= 260
    assert bounded["omitted_tools"] > 0
