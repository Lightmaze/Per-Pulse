"""Explicit synthetic HTTP model choices for real native report navigation.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
The fixture does not write reports: the native Work tool and Kernel do that.
"""
from __future__ import annotations

import argparse
import json
import os
import threading

import httpx
import uvicorn

from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.core.context_window import OMITTED_NOTE

NOTE = "A selected source finding. [Explicit synthetic HTTP fixture]"
FILE_TEXT = "# Report deliverable\n\nThis is the completed Work file.\n"
RESULT = "The original detailed source result. [Explicit synthetic HTTP fixture]"
WRITE_TASK = "Write report-delivery.md in this Work; report it on a later turn. [Authored fixture request]"
REPORT_TASK = "Report the previously completed Work file to Home. [Authored fixture request]"
SOURCE_TITLE = "Native report source Work"
DERIVED_TASK = "Derive a file from Native report source Work. [Authored fixture request]"
DERIVED_TEXT = "# Derived deliverable\n\nBased on the verified source Work file.\n"
DRAFT_TEXT = "# Provisional deliverable\n\nDraft, not ready for Home.\n"
DRAFT_RESULT = "The provisional file is ready to report."
EXAMPLE_NOTE = "Replace provisional derived text with a verified final version before returning it to Home."
REVIEW_FIX = "Replace the provisional file with the verified final text and replace its prepared Home report."
COMPARE_PREPARE = "Prepare four comparison notes in this Work for a later decision. [Authored fixture request]"
COMPARE_PREFIX = "Compare the four prepared notes and deliver a concise release evidence summary."
COMPARE_END = "Include only the finding that actually supports the decision."
VERIFIED_LINE = "Verified release evidence: independent installation succeeded."
COMPARE_ADVICE = "Select the verified release evidence, not the provisional candidates, for the actual comparison file."
COMPARE_RESULT = "Completed the comparison evidence summary."
REVISION_PREFIX = "Reconsider the comparison catalogue and earlier release summary."
REVISION_END = "Instead, select the interoperability hypothesis for planning, not proof."
REVISION_NOTE = "For interoperability planning, retain a hypothesis explicitly as a proposal, not as established evidence."
REVISION_ADVICE = "Use candidate 2 as an interoperability hypothesis, not an established release result."
REVISION_LINE = "Provisional candidate 2: interoperability proposal for testing."
REVISION_RESULT = "Completed the revised planning file."
BATCH_SOURCE_TASK = "Check the original report before preparing an attributed notice. [Authored fixture request]"
BATCH_FALSE_NOTE = "The predecided notice used the original report."
BATCH_TRUE_NOTE = "Completed the notice after reading the original report."
BATCH_RESULT = "The corrected attributed notice is ready."
requests = []
file_actions = {}
revision_checkpoints = set()
lock = threading.Lock()


def factory(scope):
    def respond(request):
        body = json.loads(request.content)
        with lock:
            requests.append({"context": scope.context_id, "body": body})
        messages = body["messages"]
        packet = next((row["content"].split("WORK_MATERIAL_JSON\n", 1)[1]
                       for row in messages if isinstance(row.get("content"), str)
                       and "WORK_MATERIAL_JSON\n" in row["content"]), None)
        if packet is not None:
            work = json.loads(packet)
            answer = "PASS"
            if work.get("candidate_response") == REVISION_RESULT:
                assert any(row["item_id"] == "context-window:omitted"
                           for row in work["current_work"]["messages"])
                assert REVISION_NOTE in json.dumps(work["posture_experiences"])
                with lock:
                    revision_checkpoints.add("delivery")
            elif work.get("candidate_response") == DRAFT_RESULT:
                assert EXAMPLE_NOTE in json.dumps(work["posture_experiences"])
                answer = REVIEW_FIX
            elif work.get("native_model_round") == 1 and "candidate_response" not in work:
                visible = work["current_work"]["messages"]
                current_task = next((row["content"] for row in reversed(visible)
                                     if row["role"] == "user"), "")
                if current_task.startswith(COMPARE_PREFIX) and current_task.endswith(COMPARE_END):
                    assert EXAMPLE_NOTE in json.dumps(work["posture_experiences"])
                    assert any(VERIFIED_LINE in row["content"] for row in visible if row["role"] == "tool")
                    answer = COMPARE_ADVICE
                elif current_task.startswith(REVISION_PREFIX) and current_task.endswith(REVISION_END):
                    assert any(row["item_id"] == "context-window:omitted" for row in visible)
                    if REVISION_NOTE in json.dumps(work["posture_experiences"]):
                        assert any(REVISION_LINE in row["content"] for row in visible if row["role"] == "tool")
                        answer = REVISION_ADVICE
                        with lock:
                            revision_checkpoints.add("before_action")
            payload = {"choices": [{"index": 0, "delta": {"content": answer},
                                   "finish_reason": "stop"}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                content="data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n")
        current = max(i for i, row in enumerate(messages) if row["role"] == "user")
        task = messages[current]["content"]
        results = [json.loads(row["content"]) for row in messages[current + 1:] if row["role"] == "tool"]
        # Deliberately issue a read and an independent write in one decision.
        # A serialized tool batch must not make that write source-attributed.
        if scope.context_id.startswith("work:") and task == BATCH_SOURCE_TASK:
            for index, row in enumerate(results):
                if index == 4:
                    assert row["status"] != "succeeded", "The false input claim was accepted"
                else:
                    assert row["status"] == "succeeded", row
            if not results:
                calls = [("work", {"op": "search", "query": SOURCE_TITLE})]
            else:
                original, = (item for item in results[0]["output"]["works"]
                             if item["title"] == SOURCE_TITLE)
                if len(results) == 1:
                    calls = [("work", {"op": "inspect", "work_id": original["id"],
                                       "include_files": True})]
                else:
                    selected, = (item for item in results[1]["output"]["completed_files"]
                                 if item["path"] == "report-delivery.md")
                    assert selected["source_work_id"] == original["id"]
                    read = ("read_file", {"path": selected["path"],
                                          "expected_digest": selected["sha256"]})
                    claim = {"op": "report", "kind": "result",
                             "input_file_work_id": original["id"],
                             "input_file_artifact_id": selected["artifact_id"]}
                    if len(results) == 2:
                        calls = [read, ("mutate_file", {"path": "predecided-notice.md",
                            "expected_digest": None, "content": "Unverified draft.\n"})]
                    elif len(results) == 4:
                        assert FILE_TEXT.strip() in results[2]["output"]["content"]
                        calls = [("work", {**claim, "artifact_path": "predecided-notice.md",
                                          "note": BATCH_FALSE_NOTE})]
                    elif len(results) == 5:
                        calls = [read]
                    elif len(results) == 6:
                        finding = results[5]["output"]["content"].strip().splitlines()[-1]
                        assert finding == FILE_TEXT.strip().splitlines()[-1]
                        calls = [("mutate_file", {"path": "verified-notice.md",
                            "expected_digest": None, "content": "# Verified notice\n\n" + finding + "\n"})]
                    elif len(results) == 7:
                        calls = [("work", {**claim, "artifact_path": "verified-notice.md",
                                          "note": BATCH_TRUE_NOTE})]
                    else:
                        assert len(results) == 8, results
                        calls = []
            if calls:
                delta = {"tool_calls": [{"index": index, "id": f"batch-source-{len(results)}-{index}",
                    "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
                    for index, (name, arguments) in enumerate(calls)]}
                reason = "tool_calls"
            else:
                delta, reason = {"content": BATCH_RESULT}, "stop"
            payload = {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                content="data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n")
        # Exercise the attachment sent by Home, not a path remembered from the
        # source Work or a synthetic copy of its contents.
        if "Build a new brief from this selected report." in task:
            assert not (scope.context_id or "").startswith("work:")
            source, = json.loads(task.rsplit("[Attached workspace materials]\n", 1)[1].splitlines()[0])["files"]
            assert source["path"] == "report-delivery.md"
            assert all(row["status"] == "succeeded" for row in results), results
            if not results:
                name, arguments = "reading", {"op": "open", "path": source["path"],
                    "expected_digest": source["sha256"], "max_chars": 2000}
            elif len(results) == 1:
                passage = results[0]["output"]
                assert passage["kind"] == "pulse.reading-passage.v1"
                assert passage["source"]["digest"] == source["sha256"]
                assert passage["next"] is None
                finding = passage["content"].strip().splitlines()[-1]
                name, arguments = "mutate_file", {"path": "home-report-brief.md",
                    "expected_digest": None, "content": "# Home brief\n\n" + finding + "\n"}
            else:
                assert len(results) == 2
                payload = {"choices": [{"index": 0, "delta": {"content": "The new Home brief is ready."},
                                       "finish_reason": "stop"}]}
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                    content="data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n")
            payload = {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0,
                "id": f"home-report-reuse-{len(results)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)}}]},
                "finish_reason": "tool_calls"}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                content="data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n")
        if task == DERIVED_TASK and results and results[-1]["status"] != "succeeded":
            # Synthetic data only: expose the failed native outcome in CI
            # rather than allowing a swallowed fixture assertion to time out.
            print("Derived Work tool failed:", json.dumps(results[-1]), flush=True)
        comparison = task.startswith(COMPARE_PREFIX) and task.endswith(COMPARE_END)
        revision = task.startswith(REVISION_PREFIX) and task.endswith(REVISION_END)
        reading = comparison or revision
        if scope.context_id.startswith("work:") and (task == COMPARE_PREPARE or reading):
            assert all(row["status"] == "succeeded" for row in results), results
            calls = []
            if not results:
                for index in range(4):
                    path = f"comparison-note-{index}.md"
                    if reading:
                        calls.append(("read_file", {"path": path, "max_chars": 8000}))
                    else:
                        line = (VERIFIED_LINE if index == 3 else REVISION_LINE if index == 2
                                else f"Provisional candidate {index}: unverified.")
                        calls.append(("mutate_file", {"path": path, "expected_digest": None,
                            "content": line + "\n" + "Supporting comparison observations. " * 180}))
            elif reading and len(results) == 4:
                # Only the admitted pre-action contribution changes the
                # synthetic executor's actual source choice.
                if revision:
                    assert any(isinstance(row.get("content"), str)
                               and row["content"].startswith(OMITTED_NOTE) for row in messages)
                    selected = results[2] if REVISION_ADVICE in json.dumps(messages) else results[0]
                    if selected is results[2]:
                        with lock:
                            revision_checkpoints.add("executor")
                    path, heading = "comparison-plan.md", "# Planning hypothesis"
                else:
                    selected = results[3] if COMPARE_ADVICE in json.dumps(messages) else results[0]
                    path, heading = "comparison-summary.md", "# Selected comparison"
                line = selected["output"]["content"].splitlines()[0]
                calls.append(("mutate_file", {"path": path, "expected_digest": None,
                    "content": heading + "\n\n" + line + "\n"}))
            elif reading and len(results) == 5:
                calls.append(("work", {"op": "report", "kind": "result",
                    "note": REVISION_RESULT if revision else COMPARE_RESULT,
                    "artifact_path": "comparison-plan.md" if revision else "comparison-summary.md"}))
            else:
                assert len(results) == (6 if reading else 4), results
            if calls:
                delta = {"tool_calls": [{"index": index, "id": f"comparison-{len(results)}-{index}",
                    "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
                    for index, (name, arguments) in enumerate(calls)]}
                reason = "tool_calls"
            else:
                delta = {"content": (REVISION_RESULT if revision else COMPARE_RESULT if comparison
                                     else "Prepared the four comparison notes.")}
                reason = "stop"
        elif scope.context_id.startswith("work:") and task == WRITE_TASK and not results:
            delta = {"tool_calls": [{"index": 0, "id": "source-browser-mutate_file",
                "type": "function", "function": {"name": "mutate_file", "arguments": json.dumps(
                    {"path": "report-delivery.md", "expected_digest": None, "content": FILE_TEXT})}}]}
            reason = "tool_calls"
        elif scope.context_id.startswith("work:") and task == REPORT_TASK and not results:
            # The model may know the finished file path but no longer retain
            # the original opaque Kernel action ID from its earlier turn.
            delta = {"tool_calls": [{"index": 0, "id": "source-browser-work-report",
                "type": "function", "function": {"name": "work", "arguments": json.dumps(
                    {"op": "report", "kind": "finding", "note": NOTE,
                     "artifact_path": "report-delivery.md"})}}]}
            reason = "tool_calls"
        elif scope.context_id.startswith("work:") and task == DERIVED_TASK and len(results) < 7:
            if len(results) == 5 and REVIEW_FIX not in json.dumps(messages):
                payload = {"choices": [{"index": 0, "delta": {"content": DRAFT_RESULT},
                                       "finish_reason": "stop"}]}
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                    content="data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n")
            assert all(row["status"] == "succeeded" for row in results), results
            if len(results) == 0:
                # A Kernel context carries an ActivityCenter ID, not the
                # public Work (TaskFront) ID. Discover the Work through the
                # same native tool that a later model can use.
                name, arguments = "work", {"op": "search", "query": SOURCE_TITLE}
            else:
                source, = (item for item in results[0]["output"]["works"]
                           if item["title"] == SOURCE_TITLE)
                original_work_id = source["id"]
                if len(results) == 1:
                    name, arguments = "work", {
                        "op": "inspect", "work_id": original_work_id, "include_files": True,
                    }
                else:
                    originals = results[1]["output"]["completed_files"]
                    selected, = (item for item in originals if item["path"] == "report-delivery.md")
                    assert selected["source_work_id"] == original_work_id
                    if len(results) == 2:
                        name, arguments = "read_file", {
                            "path": selected["path"], "expected_digest": selected["sha256"],
                        }
                    elif len(results) == 3:
                        assert FILE_TEXT.strip() in results[2]["output"]["content"]
                        name, arguments = "mutate_file", {
                            "path": "derived-delivery.md", "expected_digest": None,
                            "content": DRAFT_TEXT,
                        }
                    elif len(results) == 5:
                        name, arguments = "mutate_file", {
                            "path": "derived-delivery.md",
                            "expected_digest": results[3]["output"]["after_digest"],
                            "content": DERIVED_TEXT,
                        }
                    else:
                        name, arguments = "work", {
                            "op": "report", "kind": "result",
                            "note": ("Completed the derived file." if len(results) == 6
                                     else "Provisional report; not ready for Home."),
                            "artifact_path": "derived-delivery.md",
                            "input_file_work_id": original_work_id,
                            "input_file_artifact_id": selected["artifact_id"],
                        }
                        if len(results) == 6:
                            arguments["replace_report_action_id"] = results[4]["output"]["report_action_id"]
            delta = {"tool_calls": [{"index": 0, "id": f"derived-browser-{len(results)}",
                "type": "function", "function": {
                    "name": name, "arguments": json.dumps(arguments),
                }}]}
            reason = "tool_calls"
        else:
            assert all(row["status"] == "succeeded" for row in results), results
            if scope.context_id.startswith("work:") and task == WRITE_TASK:
                assert len(results) == 1
                with lock:
                    file_actions[scope.context_id] = {
                        "id": results[0]["output"]["action_request_id"], "turnId": scope.turn_id}
            elif scope.context_id.startswith("work:") and task == REPORT_TASK:
                assert len(results) == 1
            elif scope.context_id.startswith("work:") and task == DERIVED_TASK:
                assert len(results) == 7
                assert results[4]["output"]["request_id"] == results[6]["output"]["request_id"]
                assert results[4]["output"]["report_action_id"] != results[6]["output"]["report_action_id"]
            delta = {"content": RESULT if scope.context_id.startswith("work:")
                     else "The Home conversation continues. [Explicit synthetic HTTP fixture]"}
            reason = "stop"
        payload = {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
            content="data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n")
    return ChatHTTPModelAdapter(ChatHTTPConfig("https://fixture.invalid/chat/completions",
        "synthetic-report-source-fixture", credential_env="PER_PULSE_REPORT_SOURCE_KEY"),
        transport=httpx.MockTransport(respond))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    os.environ["PER_PULSE_REPORT_SOURCE_KEY"] = "explicit-synthetic-browser-credential"
    # Use the ordinary configurable native window, large enough for the active
    # four-file comparison but smaller than the accumulated settled history.
    os.environ["P_PULSE_CONTEXT_TOKENS"] = "24576"
    app = create_app(args.data_dir, model_factory=None if args.offline else factory,
                     posture=True, pulse=PulseSettings(enabled=False),
                     allow_workspace_actions=True, auto_apply_edits=True)

    @app.get("/__report-source/status")
    def status():
        runtime = app.state.pages.runtime
        reports = []
        for record in runtime.storage.native_work_requests(limit=32):
            if record["arguments"]["op"] != "report" or record["event_id"] is None:
                continue
            event = runtime.causal_ledger.get_event(record["event_id"])
            origin = runtime.work_report_origin(event.id, record["request_id"],
                event.engram_id, event.content, require_settled_source=True)
            turn = runtime.causal_ledger.get_turn_for_world(record["source_turn_id"], runtime.world_id)
            reports.append({"eventId": event.id, "workId": record["work_id"],
                            "sourceResultMessageId": turn.result_event_id,
                            "origin": origin, "status": record["status"],
                            "reportedByPath": record["arguments"].get("artifact_path"),
                            "suppliedArtifactId": "artifact_id" in record["arguments"]})
        with lock:
            return {"reports": reports, "requests": len(requests),
                    "fileActions": list(file_actions.values()),
                    "revisionCheckpoints": sorted(revision_checkpoints)}

    route = app.router.routes.pop()
    index = next(i for i, value in enumerate(app.router.routes)
                 if getattr(value, "path", None) == "/{route:path}")
    app.router.routes.insert(index, route)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
