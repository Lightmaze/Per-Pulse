"""An endogenous Work pulse can use an older lesson after context compaction.

The HTTP transport is explicitly synthetic. World admission, persisted
history, experience eligibility, file effects and Home return are native.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from material_fixture import MaterialFixture
from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from test_pulse_integration import client_for, eventually, page, view


@pytest.mark.parametrize("mode", ["quiet-pulse", "ordinary-followup", "oversized-current"])
def test_quiet_pulse_recovers_compacted_current_work_task(tmp_path, monkeypatch, mode):
    background = mode == "quiet-pulse"
    oversized = mode == "oversized-current"
    monkeypatch.setenv("QUIET_POSTURE_FIXTURE_KEY", "explicit-synthetic")
    monkeypatch.setenv("P_PULSE_CONTEXT_TOKENS", "1024")
    lesson = "For interactive onboarding, offer the playable amber preview before intake."
    correction = "PRIVATE_ORIGINAL_CORRECTION: visitors should try the preview first."
    private_reply = "PRIVATE_ORIGINAL_REPLY: the first view is an intake form."
    task = "Prepare the interactive onboarding prototype for delivery."
    advice = "CURRENT_EXPERIENCE_ADVICE: " + lesson
    stage = "source"
    work_context = None
    packets, decisions = [], []

    def factory(scope):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            text = json.dumps(messages)
            active = stage == "quiet" and scope.context_id == work_context
            if "WORK_MATERIAL_JSON" in text:
                packet = next(row["content"] for row in messages
                              if "WORK_MATERIAL_JSON" in row["content"])
                if active:
                    packets.append(packet)
                return MaterialFixture.response(
                    advice if active and lesson in packet
                    and '"candidate_response"' not in packet else "PASS")
            if active:
                results = [json.loads(row["content"]) for row in messages
                           if row["role"] == "tool"]
                if not results:
                    decisions.append(text)
                    return MaterialFixture.response(tool="mutate_file", arguments={
                        "path": "quiet-preview.txt", "expected_digest": None,
                        "content": "Playable amber preview.\n" if advice in text else "Intake form.\n",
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
                return MaterialFixture.response(private_reply)
            if stage == "opening" and any(
                    row["role"] == "user" and task in row["content"] for row in messages):
                # A real long prior reply pushes the latest user input out of
                # the next provider window; the saved input remains intact.
                return MaterialFixture.response("LONG_PRIOR_REPLY " + "x" * 8000)
            return MaterialFixture.response("Ready.")

        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", "quiet-posture-fixture",
            credential_env="QUIET_POSTURE_FIXTURE_KEY", max_retries=0),
            transport=httpx.MockTransport(respond))

    settings = PulseSettings(enabled=True, spontaneous_rate=1,
        check_interval_seconds=0.02, refractory_seconds=0.05,
        max_background_pulses_per_hour=1, max_propagation_depth=0)
    options = dict(pulse=settings, model_factory=factory, posture=True,
                   allow_workspace_actions=True, auto_apply_edits=True)

    def pause(client, paused):
        response = client.patch("/api/pulse", json={"paused": paused})
        assert response.status_code == 200, response.text

    def hold(client, work):
        response = client.patch(f"/api/pulse/contexts/{work}", json={"paused": True})
        assert response.status_code == 200, response.text

    def reply(client, work, marker, count):
        return eventually(lambda: view(client, work), lambda state:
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
        original_id = next(row["id"] for row in original["messages"]
                           if row["role"] == "assistant")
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
        packet = runtime.harness.expert.posture_materials(scope)
        assert saved["id"] not in {item["id"] for item in packet["episodes"]}
        assert not runtime.causal_ledger.list_events(kind="spontaneous", limit=20)
        assert client.get("/api/pulse").json()["paused"]

    stage = "quiet"
    with TestClient(create_app(tmp_path, **options), base_url="http://localhost") as client:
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
        settled = reply(client, work, "QUIET_DELIVERY_DONE", 1)
        if background:
            impulse, = eventually(
                lambda: runtime.causal_ledger.list_events(kind="spontaneous", limit=20),
                lambda rows: len(rows) == 1 and rows[0].status.value == "settled", timeout=20)
            assert impulse.content is None
            assert impulse.center_id == pages._front(work).center_id
            assert client.get("/api/pulse").json()["budget"]["remaining"] == 0
        else:
            assert client.get("/api/pulse").json()["paused"]
            assert not runtime.causal_ledger.list_events(kind="spontaneous", limit=20)
            assert client.get("/api/pulse").json()["budget"]["remaining"] == 1
        assert len(decisions) == 1
        first_packet = json.loads(packets[0].split("WORK_MATERIAL_JSON\n", 1)[1])
        rows = first_packet["current_work"]["messages"]
        if not oversized:
            assert any(row.get("item_id") == "context-window:omitted" for row in rows)
        assert all(task not in row["content"] for row in rows if row["role"] == "user")
        if oversized:
            assert any("This is only a preview." in row["content"]
                       for row in rows if row["role"] == "user")
            assert all(current not in row["content"] for row in rows)
        assert lesson in packets[0] and saved["id"] in packets[0]
        assert advice in decisions[0]
        assert all(private_reply not in p and correction not in p for p in packets + decisions)
        artifact = next(row for row in pages.artifacts.snapshot(work)["artifacts"]
                        if row["path"] == "quiet-preview.txt")
        assert pages.artifacts.read(work, artifact["id"])["content"] == "Playable amber preview.\n"
        report = eventually(lambda: view(client, "home"), lambda state: any(
            (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"]
            for row in state["messages"]), timeout=20)
        returned = next(row for row in report["messages"]
                        if (row.get("reportedArtifact") or {}).get("artifactId") == artifact["id"])
        result_id = next(row["id"] for row in settled["messages"]
                         if row["role"] == "assistant" and "QUIET_DELIVERY_DONE" in row["content"])
        assert (returned["sourcePageId"], returned["sourceMessageId"]) == (work, result_id)
        pause(client, True)

    with TestClient(create_app(tmp_path, **options), base_url="http://localhost") as client:
        pages = client.app.state.pages
        runtime = pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert client.get("/api/pulse").json()["paused"]
        assert client.get("/api/pulse").json()["budget"]["remaining"] == (0 if background else 1)
        assert pages.artifacts.read(work, artifact["id"])["content"] == "Playable amber preview.\n"
        if background:
            assert runtime.causal_ledger.get_event(impulse.id).status.value == "settled"
            pause(client, False)
            time.sleep(0.15)
        assert len(decisions) == 1
        assert len(runtime.causal_ledger.list_events(kind="spontaneous", limit=20)) == int(background)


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
