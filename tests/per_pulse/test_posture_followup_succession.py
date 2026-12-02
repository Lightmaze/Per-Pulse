"""Ordinary Work can use an older shared correction after subject succession.

The HTTP model is an explicit scripted fixture; the World, Kernel, SQLite,
file effect, experience eligibility and Home report are native.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import json

import httpx

from per_pulse.service import PageService
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from test_native_report_sources import activate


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
            active = stage["value"] in {"current", "withdrawn"} and scope.context_id == work_context
            if "WORK_MATERIAL_JSON" in view:
                if active:
                    fork_requests.append(view)
                delta = {"content": contribution if active and lesson in view
                         and '"candidate_response"' not in view else "PASS"}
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
            credential_env="INHERITED_TASK_FIXTURE_KEY"), transport=httpx.MockTransport(respond))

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
        for state, expected in (("current", "Playable amber preview.\n"),
                                ("withdrawn", "Intake form.\n")):
            if state == "withdrawn":
                pages.learning.revise(source_page, record["id"], record["revision"], {"active": False})
            stage["value"] = state
            start = len(fork_requests)
            result = activate(pages, work_id, pages.send(work_id, "Finish it.")["messageId"])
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
        assert len(main_requests) == 2
    finally:
        pages.runtime.close()
