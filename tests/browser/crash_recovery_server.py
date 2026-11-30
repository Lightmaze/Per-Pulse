"""Native service fixture stopped after a real file write, before its receipt.

Only the model decisions and the post-effect barrier are synthetic. Approval,
workspace mutation, World/Kernel persistence and process death are real.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import threading

import httpx
import uvicorn

from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.adapters.workspace import StructuredWorkspaceToolProvider
from pulse_system.core.engram.manager import _SUCCESSION_PROMPT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--mode", choices=("effect", "reply"), required=True)
    args = parser.parse_args()
    args.evidence_dir.mkdir(parents=True, exist_ok=True)
    journal = args.evidence_dir / "events.jsonl"
    journal_lock = threading.Lock()
    summary_allowed = threading.Event()
    os.environ["PER_PULSE_CRASH_FIXTURE_KEY"] = "synthetic-local-only"

    def record(event):
        with journal_lock, journal.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def respond(request):
        payload = json.loads(request.content)
        last_user = next((m for m in reversed(payload["messages"])
                          if m.get("role") == "user"), {})
        is_summary = summary_allowed.is_set() and _SUCCESSION_PROMPT in json.dumps(last_user, ensure_ascii=False)
        messages = payload["messages"]
        is_home = args.mode == "reply" and not is_summary and "Completed the recovered report." in json.dumps(last_user)
        record({"kind": "summary_request" if is_summary else "home_request" if is_home else "request", "mode": args.mode})
        if is_summary:
            delta = {"content": "Retain the original Work and its unconfirmed file effect. [Synthetic summary fixture]"}
            finish = "stop"
        elif args.mode == "effect":
            calls = [
                ("fixture-crash-read", "read_file", {"path": "original-observation.txt"}),
                ("fixture-crash-write", "mutate_file", {
                    "path": "interrupted.txt", "expected_digest": None,
                    "content": "Written once before the process died.\n",
                }),
                ("fixture-crash-unstarted", "mutate_file", {
                    "path": "not-started.txt", "expected_digest": None,
                    "content": "This effect must never be replayed.\n",
                }),
            ]
            delta = {"tool_calls": [
                {"index": index, "id": identity, "type": "function",
                 "function": {"name": name, "arguments": json.dumps(arguments)}}
                for index, (identity, name, arguments) in enumerate(calls)
            ]}
            finish = "tool_calls"
        elif is_home:
            delta = {"content": "Received the recovered report. [Synthetic crash fixture]"}
            finish = "stop"
        else:
            # Check the actual provider wire, not merely the observer UI.
            # Every assistant call must be followed by a corresponding result
            # before a new user message or assistant round can start.
            pending = set()
            for row in messages:
                if row["role"] == "tool":
                    assert row["tool_call_id"] in pending, row
                    pending.remove(row["tool_call_id"])
                else:
                    assert not pending, ("Unpaired historical tool calls", pending)
                    pending = {call["id"] for call in row.get("tool_calls", [])}
            assert not pending, pending
            assert "CONTINUE_AFTER_REVIEW" in json.dumps(last_user), "Old work was replayed"
            assert any(row["role"] == "user" and "recovered-report.md" in row["content"]
                       for row in messages), "Original task is missing"
            old = [(row["tool_call_id"], json.loads(row["content"])) for row in messages
                   if row["role"] == "tool" and row["tool_call_id"].startswith("fixture-crash-")]
            assert [identity for identity, _ in old] == [
                "fixture-crash-read", "fixture-crash-write", "fixture-crash-unstarted",
            ], old
            observed_before_crash, uncertain, unstarted = [result for _, result in old]
            assert observed_before_crash["status"] == "succeeded", old
            assert observed_before_crash["output"]["content"] == "Original project observation.\n", old
            assert uncertain["status"] == "uncertain", old
            assert uncertain["error_code"] == "recovery_unknown_effect", old
            assert unstarted["status"] == "cancelled", old
            assert unstarted["error_code"] == "not_admitted_before_turn_end", old
            index = max(i for i, row in enumerate(messages) if row["role"] == "user")
            results = [json.loads(row["content"]) for row in messages[index + 1:] if row["role"] == "tool"]
            assert all(row["status"] == "succeeded" for row in results), results
            if not results:
                name, arguments = "read_file", {"path": "interrupted.txt"}
            elif len(results) == 1:
                observed = results[0]["output"]["content"]
                assert observed == "Written once before the process died.\n", results
                name, arguments = "mutate_file", {"path": "recovered-report.md",
                    "expected_digest": None, "content": "# Recovered report\n\n"
                    + observed_before_crash["output"]["content"] + observed}
            elif len(results) == 2:
                name, arguments = "work", {"op": "report", "kind": "result",
                    "note": "Completed the recovered report.", "artifact_path": "recovered-report.md"}
            else:
                assert len(results) == 3, results
                name = None
            if name:
                delta = {"tool_calls": [{"index": 0, "id": f"fixture-continue-{len(results)}",
                    "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}
                finish = "tool_calls"
            else:
                delta = {"content": "Continued the same Work after review. [Synthetic crash fixture]"}
                finish = "stop"
        chunks = [
            {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
             "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}},
        ]
        wire = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks)
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=wire + "data: [DONE]\n\n")

    def factory(scope):
        return ChatHTTPModelAdapter(
            ChatHTTPConfig("https://fixture.invalid/chat/completions", "crash-fixture",
                           credential_env="PER_PULSE_CRASH_FIXTURE_KEY"),
            transport=httpx.MockTransport(respond),
        )

    original_replace = StructuredWorkspaceToolProvider._replace

    def replace_then_block(self, plan):
        original_replace(self, plan)
        if args.mode == "effect":
            record({"kind": "effect", "path": plan.relative_path})
            # The native atomic file replacement already happened. Stop before
            # terminal_operation persists a receipt (which also settles the
            # action), not after execute_for_scope returns. The parent kills this
            # OS process while the action's durable status remains RUNNING.
            threading.Event().wait()

    StructuredWorkspaceToolProvider._replace = replace_then_block
    app = create_app(
        args.data_dir, model_factory=factory, allow_workspace_actions=True,
        pulse=PulseSettings(enabled=True, spontaneous_rate=0, max_background_pulses_per_hour=0),
    )

    @app.post("/api/__crash/succession/{page_id}")
    def commit_native_succession(page_id: str):
        # A test-only trigger for the existing native summary/commit path.
        # It is never mounted by the product application. Only the explicitly
        # requested native summary may bypass the new-human-input fixture check.
        assert args.mode == "reply"
        pages = app.state.pages
        runtime = pages.runtime
        source = next(message["id"] for message in reversed(pages.view(page_id)["messages"])
                      if message["role"] == "assistant" and message["status"] == "settled")
        previous = runtime.continuity_engram_id
        summary_allowed.set()
        try:
            prepared = runtime._mgr.prepare_succession(
                previous, parent_event_id=source, runtime_fence=runtime._current_runtime_fence(),
            )
            successor = runtime._mgr.commit_succession(prepared, runtime_fence=runtime._current_runtime_fence())
        finally:
            summary_allowed.clear()
        return {"previous": previous, "successor": successor.new_id, "pageId": page_id,
                "lineage": runtime.causal_ledger.committed_history_lineage(runtime.world_id, successor.new_id)}

    app.router.routes.insert(0, app.router.routes.pop())
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="error")


if __name__ == "__main__":
    main()
