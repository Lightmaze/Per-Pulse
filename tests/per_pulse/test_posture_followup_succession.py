"""Ordinary Work can use an older shared correction after subject succession.

The HTTP model is an explicit scripted fixture; the World, Kernel, SQLite,
file effect, experience eligibility and Home report are native.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import cProfile
import json
import os
import pstats
import statistics
import time

import httpx

from per_pulse.service import PageService
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.core import TranscriptStore, turn_runner
from pulse_harness.core.context_window import OMITTED_NOTE, estimate_tokens
from pulse_harness.core.turn_advice import TURN_ADVICE_PREFIX, decode_advice
from pulse_system.service.expert_computation import _task_terms
from pulse_system.service.native_posture import capture_result_anchor
from test_native_report_sources import activate


def test_short_revision_keeps_shared_task_cues_without_importing_unrelated_cues():
    from types import SimpleNamespace

    previous = "Review interactive onboarding prototype and compare visible instructions."
    # Exercise the exact vocabulary of the preceding long Work as well as a
    # short preceding request. The revision has four literal cues, not three.
    for earlier in (previous, _review_brief(200)):
        request = SimpleNamespace(messages=(
            {"role": "user", "content": earlier},
            {"role": "user", "content": "Finish the reviewed prototype delivery."},
        ))
        terms = _task_terms(request)
        assert terms[:4] == ("prototype", "delivery", "reviewed", "finish")
        assert "interactive" in terms
        assert len(terms) <= 6
        for prompt, expected in (
            ("Reconcile payroll invoices.", ("reconcile", "invoices", "payroll")),
            ("Reconcile overdue payroll invoices.", ("reconcile", "invoices", "overdue", "payroll")),
        ):
            unrelated = SimpleNamespace(messages=(
                {"role": "user", "content": earlier},
                {"role": "user", "content": prompt},
            ))
            assert _task_terms(unrelated) == expected


def test_repeated_revisions_keep_the_task_but_stop_at_a_new_purpose():
    from types import SimpleNamespace

    def terms(*tasks):
        return _task_terms(SimpleNamespace(messages=tuple(
            {"role": "user", "content": task} for task in tasks)))

    original = _review_brief(200)
    revision = "Finish the reviewed prototype delivery."
    assert "interactive" in terms(original, revision, "Make it shorter.", "Send it again.")
    assert "interactive" in terms(original, revision, "Make it shorter.")
    changed = "Reconcile overdue payroll invoices."
    actual = terms(original, revision, changed, "Make it shorter.", "Send it again.")
    assert "invoices" in actual
    assert "interactive" not in actual
    assert len(actual) <= 6


def test_short_named_tasks_and_explicit_resets_do_not_cross_old_purpose():
    from types import SimpleNamespace

    original = "Prepare the interactive onboarding prototype for delivery."

    def terms(*tasks):
        request = SimpleNamespace(messages=tuple(
            {"role": "user", "content": task} for task in tasks))
        return _task_terms(request, previous_task=lambda: original)

    for task in ("Reconcile invoices.", "Audit payroll.", "New task: prototype inventory.",
                 "新任务：核对账单。"):
        changed = terms(original, task, "Make it shorter.", "Send it again.")
        assert "interactive" not in changed
        assert "onboarding" not in changed
    assert "invoices" in terms(original, "Reconcile invoices.", "Make it shorter.")
    assert "interactive" in terms(original, "Finish it.", "Send it again.")
    assert "interactive" in terms(original, "Use the alternative.")
    assert "interactive" in terms(original, "继续。")
    assert "interactive" not in terms("Reconcile invoices.")


def test_bounded_expert_view_avoids_impossible_previews_without_changing_material(monkeypatch):
    from types import SimpleNamespace

    from pulse_harness.plugins import expert_work

    # Old, long bilingual and escaped material, interspersed with short
    # receipts, including current-task results competing for the same budget.
    messages = [{"item_id": "origin", "role": "user", "content": "Original task",
                 "transcript_seq": 1}]
    for index in range(200):
        messages.append({
            "item_id": f"historical-{index}", "role": "assistant" if index % 3 else "tool",
            "content": ("old short receipt" if index % 11 == 0 else
                        (f'Original {index}: 中文 " \\ 😀 \n ' * 280)),
            "transcript_seq": index + 2,
        })
    messages.extend([
        {"item_id": "latest", "role": "user", "content": "Finish the sourced work.",
         "transcript_seq": 202},
        {"item_id": "first-receipt", "role": "tool", "content": "First evidence " * 400,
         "transcript_seq": 203},
        {"item_id": "second-receipt", "role": "tool", "content": "Second evidence " * 400,
         "transcript_seq": 204},
    ])
    request = SimpleNamespace(
        messages=messages, tools=(),
        scope=SimpleNamespace(as_dict=lambda: {"context_id": "work"}),
        as_dict=lambda: {"tool_results": []},
    )
    original_preview = expert_work.preview_work_message
    count = 0

    def counted_preview(text, limit=5000):
        nonlocal count
        count += 1
        return original_preview(text, limit)

    monkeypatch.setattr(expert_work, "preview_work_message", counted_preview)
    for budget in (800, 1600, 5000, 12000, 24000):
        count = 0
        actual = expert_work.working_view(request, byte_budget=budget)
        actual_calls = count
        count = 0
        with monkeypatch.context() as baseline:
            # Disabling only the conservative lower bound recovers the
            # original exhaustive admission path, with identical packing.
            baseline.setattr(expert_work, "_minimum_work_record_bytes", lambda row: 0)
            expected = expert_work.working_view(request, byte_budget=budget)
        assert actual == expected
        assert actual_calls < count
        if budget == 24000:
            view, source = actual
            assert {"origin", "latest", "first-receipt", "second-receipt"} <= set(source["visible_items"])
            assert view["omitted_messages"] > 0


def _review_brief(index):
    brief = "\n".join(
        f"Observation {index}.{item + 1}: compare the layout, "
        "keyboard focus, visible instructions and the visitor's "
        "ability to try the prototype without extra steps."
        for item in range(18)
    )
    return f"Review the interactive onboarding prototype, revision {index}.\n" + brief


def test_ordinary_followup_recalls_older_shared_lesson_after_succession(tmp_path, monkeypatch):
    monkeypatch.setenv("INHERITED_TASK_FIXTURE_KEY", "explicit-synthetic")
    lesson = "For interactive onboarding, offer the playable amber preview before intake."
    private_reply = "PRIVATE_ORIGINAL_REPLY: the first view is an intake form."
    correction = "PRIVATE_ORIGINAL_CORRECTION: visitors should try the preview first."
    work_task = "Prepare the interactive onboarding prototype for delivery."
    contribution = "CURRENT_EXPERIENCE_ADVICE: " + lesson
    stage = {"value": "source"}
    fork_requests, main_requests = [], []
    work_context = None
    review_artifact = None
    long_requests = []
    long_turns = int(os.environ.get("PER_PULSE_LONG_POSTURE_TURNS", "0"))
    old_marker = "EARLY_REVIEW_BATCH_001"
    window_samples = []
    phase_samples = []
    late_path = "late-delivery.txt"
    late_prefix = "Delivery review: "
    late_deliveries = []
    changed_deliveries = []

    def timed_phase(original, label):
        def measured(*args, **kwargs):
            if stage["value"] != "long-review":
                return original(*args, **kwargs)
            began = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                phase_samples.append((label, time.perf_counter() - began))
        return measured

    def measure_phase(owner, name, label):
        monkeypatch.setattr(owner, name, timed_phase(getattr(owner, name), label))

    if long_turns:
        # Exercise the shipping context budget, not an artificially tiny one.
        monkeypatch.delenv("P_PULSE_CONTEXT_TOKENS", raising=False)
        original_fit = turn_runner.ChapterIndex.compile

        def measured_fit(index, messages, max_tokens, *, auxiliary_tokens=0):
            began = time.perf_counter()
            retained = original_fit(index, messages, max_tokens, auxiliary_tokens=auxiliary_tokens)
            elapsed = time.perf_counter() - began
            if stage["value"] == "long-review":
                window_samples.append({
                    "fit_seconds": elapsed,
                    "input_messages": len(messages),
                    "retained_messages": len(retained),
                    "retained_tokens": sum(map(estimate_tokens, retained)),
                    "budget": max_tokens - auxiliary_tokens,
                })
            return retained

        monkeypatch.setattr(turn_runner.ChapterIndex, "compile", measured_fit)
        # Inclusive timings: runner_request contains transcript, authority,
        # stable_projection and fit; wire_body and HTTP build are later phases.
        # The mock responder also parses/scans the request, unlike a real
        # remote service. Measure that separately from host request creation.
        measure_phase(turn_runner.TurnRunner, "_request", "runner_request")
        measure_phase(turn_runner.TurnRunner, "_session_transcript", "transcript")
        measure_phase(turn_runner.TurnRunner, "_validate_assistant_transcript_authority", "authority")
        measure_phase(turn_runner._TranscriptCache, "stable_projection", "stable_projection")
        measure_phase(ChatHTTPModelAdapter, "request_body", "wire_body")
        measure_phase(httpx.Client, "build_request", "http_build")
    clipped_rounds = []

    def factory(scope):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            view = json.dumps(messages)
            latest = max(i for i, row in enumerate(messages) if row["role"] == "user")
            current = messages[latest:]
            results = [json.loads(row["content"]) for row in current if row["role"] == "tool"]
            delta = {"content": private_reply if stage["value"] == "source"
                     else "Completed synthetic reply."}
            reason = "stop"
            active = stage["value"] in {"current", "suppressed", "withdrawn", "long-review", "late-delivery", "changed-purpose"} and scope.context_id == work_context
            expert_request = "WORK_MATERIAL_JSON" in view
            if active and stage["value"] == "long-review":
                long_requests.append((expert_request, len(request.content)))
            if expert_request:
                if active and stage["value"] not in {"long-review", "late-delivery"}:
                    fork_requests.append(view)
                    if (stage["value"] == "suppressed" and lesson in view
                            and '"candidate_response"' not in view
                            and stage.get("withdraw_before_admission")):
                        stage.pop("withdraw_before_admission")()
                if active and stage["value"] in {"long-review", "late-delivery", "changed-purpose"}:
                    # Historical local computations can quote the lesson even
                    # when this round did not receive the original revision.
                    # Only the current structured packet earns a fresh offer.
                    packet = json.loads(next(
                        row["content"].split("WORK_MATERIAL_JSON\n", 1)[1]
                        for row in messages if "WORK_MATERIAL_JSON\n" in row["content"]))
                    offered = packet.get("posture_experiences", {}).get(
                        "offered_posture_revisions", [])
                    fresh = {"id": record["id"], "revision": record["revision"]} in offered
                    if "candidate_response" not in packet and packet["native_model_round"] == 0:
                        if stage["value"] == "changed-purpose":
                            assert not fresh, "A new named task must not rescue the old lesson"
                        else:
                            if not fresh:
                                print("Missing fresh posture revision", stage["value"],
                                      json.dumps(offered), flush=True)
                            assert fresh, "The pre-action packet must offer the original lesson revision"
                    delta = {"content": contribution if fresh
                             and "candidate_response" not in packet else "PASS"}
                else:
                    delta = {"content": contribution if active and lesson in view
                             and '"candidate_response"' not in view else "PASS"}
            elif active and stage["value"] == "changed-purpose":
                from material_fixture import MaterialFixture

                if not results:
                    return MaterialFixture.response(tool="mutate_file", arguments={
                        "path": late_path, "expected_digest": None,
                        "content": late_prefix,
                    })
                assert all(row["status"] == "succeeded" for row in results)
                if len(results) == 1:
                    return MaterialFixture.response(tool="work", sequence=1, arguments={
                        "op": "report", "kind": "result", "note": "Invoice reconciliation is ready.",
                        "artifact_id": results[0]["output"]["action_request_id"],
                    })
                assert len(results) == 2
                delta = {"content": "Completed the invoice reconciliation."}
            elif active and stage["value"] in {"long-review", "late-delivery"}:
                from material_fixture import MaterialFixture

                assert review_artifact is not None
                late = stage["value"] == "late-delivery"
                if not results:
                    assert contribution in view, "The current lesson must reach the decision before the read"
                    clipped_rounds.append(OMITTED_NOTE in view)
                    if late:
                        assert OMITTED_NOTE in view
                        assert old_marker not in view
                    return MaterialFixture.response(tool="read_file", arguments={
                        "path": review_artifact["path"],
                        "expected_digest": review_artifact["sha256"],
                    })
                assert all(row["status"] == "succeeded" for row in results), results
                source_bytes = results[0]["output"]["content"]
                assert source_bytes == "Playable amber preview.\n"
                if late and len(results) == 1:
                    return MaterialFixture.response(tool="mutate_file", sequence=1, arguments={
                        "path": late_path, "expected_digest": None,
                        "content": late_prefix + source_bytes,
                    })
                if late and len(results) == 2:
                    return MaterialFixture.response(tool="work", sequence=2, arguments={
                        "op": "report", "kind": "result", "note": "The reviewed delivery is ready.",
                        "artifact_id": results[1]["output"]["action_request_id"],
                    })
                assert len(results) == (3 if late else 1), results
                delta = {"content": "Reviewed the verified prototype: " + source_bytes}
            elif active:
                if not results:
                    main_requests.append(view)
                    name, args = "mutate_file", {
                        "path": stage["value"] + "-ordinary.txt",
                        "expected_digest": None,
                        "content": "Playable amber preview.\n" if contribution in view else "Intake form.\n",
                    }
                elif len(results) == 1:
                    assert results[0]["status"] == "succeeded", results
                    name, args = "work", {"op": "report", "kind": "result",
                        "note": "The deliverable is finished.",
                        "artifact_id": results[0]["output"]["action_request_id"]}
                else:
                    assert results[-1]["status"] == "succeeded", results
                    name = None
                if name is not None:
                    delta = {"tool_calls": [{"index": 0, "id": f"ordinary-{stage['value']}-{len(results)}",
                        "type": "function", "function": {"name": name,
                        "arguments": json.dumps(args)}}]}
                    reason = "tool_calls"
            payload = {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                content="data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n")
        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "inherited-task-fixture",
            credential_env="INHERITED_TASK_FIXTURE_KEY"), transport=httpx.MockTransport(
                timed_phase(respond, "fixture_response") if long_turns else respond))

    def open_pages():
        return PageService(tmp_path, model_factory=factory, posture=True,
                           allow_workspace_actions=True, auto_apply_edits=True)

    pages = open_pages()
    try:
        original = pages.create_page("Original design", "Design the first screen.")
        source_page = original["page"]["id"]
        outcome = activate(pages, source_page, original["initialMessageId"])
        followup = pages.send(source_page, correction)
        activate(pages, source_page, followup["messageId"])
        record = pages.learning.create(source_page, {
            "sourceMessageId": outcome.result_event_id,
            "feedbackMessageId": followup["messageId"],
            "title": "Interactive onboarding",
            "lesson": lesson,
            "conditions": {"all": ["The visitor can try the central experience."]},
            "counterexamples": ["Mandatory registration."],
            "shift": {"understanding": "Identify the visitor's first useful interaction.",
                      "candidates": "Prefer the playable preview.",
                      "delivery": "Return a preview the visitor can try."},
            "scope": "subject",
        })["experience"]
        runtime = pages.runtime
        predecessor = runtime.continuity_engram_id
        memory = runtime.harness.posture_memory
        # Keep the original correction outside the ordinary bounded recent
        # packet. These decoy lessons are explicitly constructed fixtures.
        for index in range(180):
            memory.add_experience(
                experience_id=f"routine-{index:03d}", subject_id=predecessor,
                context_id="work:fixture-decoys", title=f"Routine {index}",
                encounter={"situation": "Routine", "action": "Routine", "outcome": "Routine"},
                source={"kind": "synthetic_fixture", "message_id": f"routine-{index}"},
                record_type="constructed_fixture", scope="subject",
                lesson="Inspect the routine inventory.",
                conditions="A routine inventory is requested.",
                counterexamples=["An unrelated task."],
                shift={"understanding": "Read the inventory.",
                       "candidates": "Check the count.", "delivery": "Return the count."},
            )
        stage["value"] = "opening"
        # Ordinary Work: no source experience or source message is selected.
        created = pages.create_page("Later deliverable", work_task)
        work_id = created["page"]["id"]
        work_context = "work:" + pages._front(work_id).center_id
        activate(pages, work_id, created["initialMessageId"])
        stage["value"] = "summary"
        home = activate(pages, "home", pages.send("home", "Unrelated home checkpoint.")["messageId"])
        prepared = runtime._mgr.prepare_succession(
            predecessor, parent_event_id=home.result_event_id,
            runtime_fence=runtime._current_runtime_fence())
        successor = runtime._mgr.commit_succession(
            prepared, runtime_fence=runtime._current_runtime_fence()).new_id
        assert successor != predecessor
    finally:
        pages.runtime.close()

    pages = open_pages()
    try:
        runtime = pages.runtime
        assert runtime.continuity_engram_id == successor
        scope = pages.execution._scope(work_id)
        expert = runtime.harness.expert
        packet = expert.posture_materials(scope)
        assert record["id"] not in {item["id"] for item in packet["episodes"]}
        anchors = {}
        for state, expected in (("current", "Playable amber preview.\n"),
                                ("suppressed", "Intake form.\n"),
                                ("withdrawn", "Intake form.\n")):
            if state == "suppressed":
                # Withdraw after the provider received the old lesson but
                # before its contribution can enter the ordinary main round.
                stage["withdraw_before_admission"] = lambda: pages.learning.revise(
                    source_page, record["id"], record["revision"], {"active": False})
            stage["value"] = state
            start = len(fork_requests)
            # After the long delivery, isolate withdrawal from a second
            # ambiguous reference to the prior short revision. The original
            # short-request succession path remains exercised in normal CI.
            followup_task = ("Finish the interactive onboarding prototype."
                             if long_turns and state != "current" else "Finish it.")
            result = activate(pages, work_id, pages.send(work_id, followup_task)["messageId"])
            runtime._native_work.drain()
            sent = main_requests[-1]
            assert "SELECTED_SOURCE_STATUS_JSON" not in sent
            assert private_reply not in sent and correction not in sent
            new_forks = fork_requests[start:]
            assert new_forks
            assert all(private_reply not in fork and correction not in fork for fork in new_forks)
            if state == "current":
                assert any(lesson in fork and record["id"] in fork for fork in new_forks)
                assert contribution in sent
            elif state == "suppressed":
                assert "withdraw_before_admission" not in stage
                assert any(lesson in fork and record["id"] in fork for fork in new_forks)
                assert contribution not in sent
            else:
                assert all(lesson not in fork for fork in new_forks)
                assert contribution not in sent
            artifact = next(row for row in pages.artifacts.snapshot(work_id)["artifacts"]
                            if row["path"] == state + "-ordinary.txt")
            assert pages.artifacts.read(work_id, artifact["id"])["content"] == expected
            report = next(row for row in runtime.storage.native_work_requests(limit=32)
                          if row["arguments"].get("artifact_id") == artifact["id"])
            assert report["status"] == "delivered"
            returned = next(row for row in pages.view("home")["messages"] if row["id"] == report["event_id"])
            assert returned["sourcePageId"] == work_id
            assert returned["sourceMessageId"] == result.result_event_id
            assert returned["reportedArtifact"]["artifactId"] == artifact["id"]
            anchor = capture_result_anchor(runtime, successor, work_context,
                                           result.result_event_id, experience_id=record["id"])
            assert anchor["result_offered_revisions"] == ([record["revision"]] if state == "current" else [])
            anchors[state] = result.result_event_id
            if state == "suppressed":
                result_scope = scope.for_turn(anchor["result_turn_id"])
                receipts = [decode_advice(m.content) for m in TranscriptStore(runtime.kernel_service.store).messages(result_scope)
                            if m.item_id.startswith(TURN_ADVICE_PREFIX)]
                suppressed = [item for item in receipts
                              if item["receipt"].get("status") == "suppressed_before_admission"]
                assert any(item["context"] is None
                           and item["receipt"]["fork"]["status"] == "succeeded"
                           and {"id": record["id"], "revision": record["revision"]}
                               in item["receipt"]["offered_posture_revisions"]
                           for item in suppressed)
            if state == "current" and long_turns:
                # Each follow-up reads the actual previously reported artifact.
                # Keep Posture enabled and measure without a timing threshold.
                assert long_turns >= 2
                review_artifact = artifact
                stage["value"] = "long-review"
                samples = []
                count = min(20, max(1, long_turns // 4))
                profiles = {label: cProfile.Profile() for label in ("early", "late")}
                # Attribute the measured guarded SQLite growth to source
                # callers and statement shapes, without logging bound values.
                import sys
                import threading
                from pulse_system.substrate.storage.store import _RuntimeGuardedConnection

                sql_samples = {"early": {}, "late": {}}
                sql_period = None
                calling_thread = threading.get_ident()
                original_execute = _RuntimeGuardedConnection.execute

                def measured_execute(connection, sql, parameters=(), /):
                    period = sql_period
                    if period is None or threading.get_ident() != calling_thread:
                        return original_execute(connection, sql, parameters)
                    caller = sys._getframe(1)
                    key = (os.path.basename(caller.f_code.co_filename),
                           caller.f_lineno, caller.f_code.co_name,
                           " ".join(sql.split()))
                    started = time.perf_counter()
                    try:
                        return original_execute(connection, sql, parameters)
                    finally:
                        elapsed = time.perf_counter() - started
                        row = sql_samples[period].setdefault(key, [0, 0.0])
                        row[0] += 1
                        row[1] += elapsed

                monkeypatch.setattr(_RuntimeGuardedConnection, "execute", measured_execute)
                for index in range(long_turns):
                    offset = len(long_requests)
                    window_offset = len(window_samples)
                    phase_offset = len(phase_samples)
                    began = time.perf_counter()
                    # A realistic-sized review brief per turn, not a separate
                    # history insertion or a reduced context capacity.
                    marker = old_marker + "\n" if index == 0 else ""
                    # Profile only equal early and late samples in the caller
                    # thread. Worker wait time remains visible as wait time;
                    # it must not be attributed to a particular worker function.
                    profile = (profiles["early"] if index < count else
                               profiles["late"] if index >= long_turns - count else None)
                    sql_period = ("early" if index < count else
                                  "late" if index >= long_turns - count else None)
                    if profile is not None:
                        profile.enable()
                    try:
                        sent = pages.send(work_id, marker + _review_brief(index + 1))
                        after_send = time.perf_counter()
                        reviewed = activate(pages, work_id, sent["messageId"])
                        after_activate = time.perf_counter()
                    finally:
                        if profile is not None:
                            profile.disable()
                        sql_period = None
                    elapsed = after_activate - began
                    event = runtime.causal_ledger.get_event(reviewed.result_event_id)
                    assert event.content.strip() == "Reviewed the verified prototype: Playable amber preview."
                    calls = long_requests[offset:]
                    main = [size for expert_call, size in calls if not expert_call]
                    expert = [size for expert_call, size in calls if expert_call]
                    assert len(main) >= 2 and expert, calls
                    windows = window_samples[window_offset:]
                    assert windows
                    phases = phase_samples[phase_offset:]
                    phase_names = sorted({name for name, _ in phases})
                    assert {"runner_request", "stable_projection", "wire_body",
                            "http_build", "fixture_response"} <= set(phase_names), phase_names
                    samples.append({
                        "phase_seconds": {name: sum(seconds for key, seconds in phases if key == name)
                                          for name in phase_names},
                        "phase_calls": {name: sum(key == name for key, _ in phases)
                                        for name in phase_names},
                        "fit_seconds": sum(row["fit_seconds"] for row in windows),
                        "input_messages": max(row["input_messages"] for row in windows),
                        "retained_messages": max(row["retained_messages"] for row in windows),
                        "retained_tokens": max(row["retained_tokens"] for row in windows),
                        "budget": max(row["budget"] for row in windows),
                        "seconds": elapsed, "send_seconds": after_send - began,
                        "activate_seconds": after_activate - after_send,
                        "main_requests": len(main),
                        "expert_requests": len(expert), "main_bytes": sum(main),
                        "expert_bytes": sum(expert),
                    })
                    if (index + 1) % 20 == 0 or index + 1 == long_turns:
                        print("Long Posture follow-ups", index + 1,
                              json.dumps(samples[-20:], sort_keys=True), flush=True)
                # The timings cover execute itself, including its native guard,
                # but not later cursor iteration, fetches or commit.
                assert all(sql_samples.values()), "Guarded SQLite calls must be observed"
                sql_rows = []
                for key in sql_samples["early"].keys() | sql_samples["late"].keys():
                    early = sql_samples["early"].get(key, (0, 0.0))
                    late = sql_samples["late"].get(key, (0, 0.0))
                    filename, lineno, function, statement = key
                    sql_rows.append({
                        "caller": f"{filename}:{lineno}:{function}",
                        "statement": statement,
                        "early_calls": early[0], "late_calls": late[0],
                        "early_ms_per_turn": 1000 * early[1] / count,
                        "late_ms_per_turn": 1000 * late[1] / count,
                        "delta_ms_per_turn": 1000 * (late[1] - early[1]) / count,
                    })
                print("Long Posture guarded SQL " + json.dumps({
                    "turns_per_sample": count, "thread": "calling thread only",
                    "distinct_caller_statements": len(sql_rows),
                    "totals": {period: {
                        "calls": sum(row[0] for row in batch.values()),
                        "ms_per_turn": 1000 * sum(row[1] for row in batch.values()) / count,
                    } for period, batch in sql_samples.items()},
                    "rows": sorted(sql_rows, key=lambda row: row["delta_ms_per_turn"],
                                   reverse=True)[:25],
                    "slowest_late": sorted(sql_rows, key=lambda row: row["late_ms_per_turn"],
                                          reverse=True)[:15],
                }, sort_keys=True), flush=True)
                # Compare equal call-stack samples using exclusive times (no
                # nested double counting). Cumulative times identify callers,
                # but are not additive. Report growth in calls as well as time.
                stats = {label: pstats.Stats(profile).stats for label, profile in profiles.items()}
                rows = []
                for key in stats["early"].keys() | stats["late"].keys():
                    early = stats["early"].get(key, (0, 0, 0., 0., {}))
                    late = stats["late"].get(key, (0, 0, 0., 0., {}))
                    filename, lineno, name = key
                    rows.append({"function": f"{filename}:{lineno}:{name}",
                                 "early_calls": early[1], "late_calls": late[1],
                                 "early_self_ms": 1000 * early[2] / count,
                                 "late_self_ms": 1000 * late[2] / count,
                                 "delta_self_ms": 1000 * (late[2] - early[2]) / count,
                                 "early_total_ms": 1000 * early[3] / count,
                                 "late_total_ms": 1000 * late[3] / count})
                for field in ("delta_self_ms", "late_self_ms", "late_total_ms"):
                    print("Long Posture call profile " + json.dumps({
                        "ranked_by": field, "turns_per_sample": count,
                        "thread": "calling thread only",
                        "rows": sorted(rows, key=lambda row: row[field], reverse=True)[:25],
                    }, sort_keys=True), flush=True)
                for label, batch in (("early", samples[:count]), ("late", samples[-count:])):
                    print("Long Posture profile " + json.dumps({
                        "period": label, "turns": len(batch),
                        "median_seconds": statistics.median(row["seconds"] for row in batch),
                        "median_send_seconds": statistics.median(row["send_seconds"] for row in batch),
                        "median_activate_seconds": statistics.median(row["activate_seconds"] for row in batch),
                        "median_phase_seconds": {
                            name: statistics.median(row["phase_seconds"].get(name, 0.0)
                                                    for row in batch)
                            for name in sorted({name for row in batch for name in row["phase_seconds"]})
                        },
                        "phase_calls": {
                            name: sum(row["phase_calls"].get(name, 0) for row in batch)
                            for name in sorted({name for row in batch for name in row["phase_calls"]})
                        },
                        **{key: sum(row[key] for row in batch) for key in (
                            "main_requests", "expert_requests", "main_bytes", "expert_bytes",
                        )},
                    }, sort_keys=True), flush=True)
                assert clipped_rounds and not clipped_rounds[0]
                assert any(clipped_rounds), "The long Work must actually cross the context boundary"
                print("Long Posture window " + json.dumps({
                    "first_clipped_decision": clipped_rounds.index(True) + 1,
                    "early": samples[0], "late": samples[-1],
                }, sort_keys=True), flush=True)
                # Cold reopen after clipping, then deliver a distinct file
                # using the old lesson and the original version-pinned read.
                pages.runtime.close()
                pages = open_pages()
                runtime = pages.runtime
                assert runtime.continuity_engram_id == successor
                scope = pages.execution._scope(work_id)
                stage["value"] = "late-delivery"
                for task, late_path, late_prefix in (
                    ("Finish the reviewed prototype delivery.", "late-delivery.txt", "Delivery review: "),
                    ("Make it shorter.", "short-delivery.txt", "Short: "),
                    ("Send it again.", "copy-delivery.txt", "Copy: "),
                ):
                    # The fixture checks the fresh revision in the actual
                    # pre-action packet on every ordinary user request.
                    delivered = activate(pages, work_id, pages.send(
                        work_id, task)["messageId"])
                    runtime._native_work.drain()
                    output = next(row for row in pages.artifacts.snapshot(work_id)["artifacts"]
                                  if row["path"] == late_path)
                    expected = late_prefix + "Playable amber preview.\n"
                    assert pages.artifacts.read(work_id, output["id"])["content"] == expected
                    report = next(row for row in runtime.storage.native_work_requests(limit=32)
                                  if row["arguments"].get("artifact_id") == output["id"])
                    assert report["status"] == "delivered"
                    returned = next(row for row in pages.view("home")["messages"] if row["id"] == report["event_id"])
                    assert returned["sourcePageId"] == work_id
                    assert returned["sourceMessageId"] == delivered.result_event_id
                    assert returned["reportedArtifact"]["artifactId"] == output["id"]
                    late_anchor = capture_result_anchor(runtime, successor, work_context,
                                                        delivered.result_event_id, experience_id=record["id"])
                    assert late_anchor["result_offered_revisions"] == [record["revision"]]
                    late_deliveries.append((late_path, expected))
                    # The next terse request starts from a cold reopen too.
                    pages.runtime.close()
                    pages = open_pages()
                    runtime = pages.runtime
                    assert runtime.continuity_engram_id == successor
                    scope = pages.execution._scope(work_id)
                # Change purpose while the original experience is still active.
                # Its historical contributions can remain visible, but it must
                # no longer be freshly rescued by the unrelated short request.
                stage["value"] = "changed-purpose"
                for task, late_path, late_prefix in (
                    ("Reconcile invoices.", "invoice-reconciliation.txt", "Invoices reconciled.\n"),
                    ("Make it shorter.", "invoice-summary.txt", "Invoices checked.\n"),
                ):
                    delivered = activate(pages, work_id, pages.send(
                        work_id, task)["messageId"])
                    runtime._native_work.drain()
                    output = next(row for row in pages.artifacts.snapshot(work_id)["artifacts"]
                                  if row["path"] == late_path)
                    assert pages.artifacts.read(work_id, output["id"])["content"] == late_prefix
                    report = next(row for row in runtime.storage.native_work_requests(limit=32)
                                  if row["arguments"].get("artifact_id") == output["id"])
                    assert report["status"] == "delivered"
                    returned = next(row for row in pages.view("home")["messages"] if row["id"] == report["event_id"])
                    assert returned["sourcePageId"] == work_id
                    assert returned["sourceMessageId"] == delivered.result_event_id
                    assert returned["reportedArtifact"]["artifactId"] == output["id"]
                    anchor = capture_result_anchor(runtime, successor, work_context,
                                                   delivered.result_event_id, experience_id=record["id"])
                    assert anchor["result_offered_revisions"] == []
                    changed_deliveries.append((late_path, late_prefix))
                    pages.runtime.close()
                    pages = open_pages()
                    runtime = pages.runtime
                    assert runtime.continuity_engram_id == successor
                    scope = pages.execution._scope(work_id)
                # The original withdrawal and cold reopen assertions follow.
        assert len(main_requests) == 3
    finally:
        pages.runtime.close()

    pages = open_pages()
    try:
        runtime = pages.runtime
        assert runtime.continuity_engram_id == successor
        if long_turns:
            assert len(late_deliveries) == 3
            assert len(changed_deliveries) == 2
            for path, expected in late_deliveries + changed_deliveries:
                output = next(row for row in pages.artifacts.snapshot(work_id)["artifacts"]
                              if row["path"] == path)
                assert pages.artifacts.read(work_id, output["id"])["content"] == expected
        for state, event_id in anchors.items():
            anchor = capture_result_anchor(runtime, successor, work_context, event_id,
                                           experience_id=record["id"])
            assert anchor["result_offered_revisions"] == ([record["revision"]] if state == "current" else [])
            artifact = next(row for row in pages.artifacts.snapshot(work_id)["artifacts"]
                            if row["path"] == state + "-ordinary.txt")
            expected = "Playable amber preview.\n" if state == "current" else "Intake form.\n"
            assert pages.artifacts.read(work_id, artifact["id"])["content"] == expected
    finally:
        pages.runtime.close()


def test_scoped_cue_rescue_preserves_original_sql_rank_and_records(tmp_path):
    """Check the optimized query against the original scoped literal ranking."""
    from pulse_system.service.posture import PostureMemory
    from pulse_system.substrate.storage import Storage
    from test_posture_material_priority import SUBJECT, TARGET, _experience

    path = tmp_path / "cue-ranking.db"
    storage = Storage(path)
    try:
        memory = PostureMemory(storage, "world")
        for identity in (
            "interactive-prototype-instructions", "prototype-delivery",
            "interactive-prototype-delivery", "prototype-han", "unrelated",
            "private-interactive-prototype-instructions",
            "inactive-interactive-prototype-instructions",
        ):
            _experience(memory, identity)
        # IDs are ASCII authority keys; multilingual cues belong in the lesson.
        memory.revise_experience("prototype-han", expected_revision=1,
                                 changes={"lesson": "Review the prototype delivery (\u4ea4\u4ed8)."})
        memory.revise_experience("private-interactive-prototype-instructions",
                                 expected_revision=1, changes={"scope": "context"})
        memory.revise_experience("inactive-interactive-prototype-instructions",
                                 expected_revision=1, changes={"active": False})
        _experience(PostureMemory(storage, "foreign"), "interactive-prototype-instructions")
        for index in range(12):
            _experience(memory, f"new-routine-{index:02d}")
        memory.record_feedback("prototype-delivery", expected_revision=1,
                               verdict="useful", evidence="A later separate observation.")
        storage.close()
        storage = Storage(path)
        memory = PostureMemory(storage, "world")
        fields = ("title", "lesson", "excerpt", "note", "conditions", "shift")
        searchable = "lower(" + " || ' ' || ".join(
            f"coalesce(CAST(json_extract(e.record, '$.{field}') AS TEXT), '')"
            for field in fields) + ")"
        where = (" WHERE e.world_id=? AND e.subject_id IN (?) AND e.active=1"
                 " AND (e.context_id=? OR e.scope='subject')")
        args = ["world", SUBJECT, TARGET]
        for prioritize_content in (True, False):
            order = "e.content_updated_at" if prioritize_content else "e.updated_at"
            recent = [row[0] for row in storage._conn.execute(
                "SELECT e.experience_id FROM posture_experiences AS e" + where
                + f" ORDER BY {order} DESC, e.experience_id DESC LIMIT 3", args)]
            excluded = ",".join("?" for _ in recent)
            for terms in (("prototype",), ("交付",), ("nonexistent",),
                          ("interactive", "prototype", "instructions",
                           "delivery", "nonexistent", "交付")):
                matches = " OR ".join(f"instr({searchable}, ?) > 0" for _ in terms)
                score = " + ".join(
                    f"CASE WHEN instr({searchable}, ?) > 0 THEN {len(term.encode('utf-8'))} ELSE 0 END"
                    for term in terms)
                expected = list(storage._conn.execute(
                    "SELECT e.experience_id, e.record, e.content_updated_at "
                    "FROM posture_experiences AS e" + where
                    + f" AND e.experience_id NOT IN ({excluded})"
                    + " AND length(CAST(e.record AS BLOB)) <= 8192"
                    + f" AND ({matches}) ORDER BY ({score}) DESC, {order} DESC,"
                    + " e.experience_id DESC LIMIT 2",
                    [*args, *recent, *terms, *terms]))
                rows, omitted, count = memory._journal.list(
                    subjects={SUBJECT}, context_id=TARGET, include_inactive=False,
                    history=False, limit=3, prioritize_content=prioritize_content,
                    with_remaining=True, task_terms=terms, summary_only=True)
                assert [row["id"] for row, _ in rows] == recent + [row[0] for row in expected]
                assert omitted == []
                assert count == 17 - len(rows)
                if terms == ("交付",):
                    assert [record["id"] for record, _ in rows[3:]] == ["prototype-han"]
                if terms == ("nonexistent",):
                    assert len(rows) == 3
                for (record, content_time), (identity, raw, expected_time) in zip(rows[3:], expected):
                    assert record["id"] == identity and content_time == expected_time
                    assert {key: value for key, value in record.items()
                            if key not in {"feedback", "history"}} == json.loads(raw)
    finally:
        storage.close()
