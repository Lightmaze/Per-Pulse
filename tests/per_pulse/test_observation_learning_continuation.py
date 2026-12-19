"""Exercise a new source-backed observation through a held SELF activity.

Only provider decisions are synthetic; the actual source, Kernel actions,
World, allowance, journal, file effects and downloads are native.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import hashlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from material_fixture import MaterialFixture
from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.core.provider import ProviderEvidence
from pulse_harness.core.scope import HarnessScope
from test_native_activity_policy import local_plan, rest, work
from test_pulse_integration import eventually
from test_web_examples import prepare_web

PLAN = "SET_OBSERVATION_PLAN"
ACTIVITY = "ACTIVITY_OBSERVE_CALIBRATION"
LATER = "Prepare the calibration summary from the appropriate input."
PASSAGE = "Calibration summaries must use the measured input, not the draft."
NOTE = "For calibration summaries select measured-input.txt."
ADVICE = "Read measured-input.txt for this calibration summary."
SOURCE = "Calibration handbook\n" + PASSAGE + "\nOther handbook content.\n"
WEB_URL = "https://research.example/calibration-handbook"
MEASURED = "Observed calibration: 42 units.\n"
DRAFT = "Draft estimate: 80 units.\n"
RESULT = "# Calibration summary\n" + MEASURED


def test_provider_evidence_preserves_legacy_envelope_and_optional_model():
    legacy = ProviderEvidence("fixture", "1", "test", verified=True, test_only=True).as_dict()
    assert "configured_model" not in legacy
    assert ProviderEvidence.from_dict(legacy).as_dict() == legacy
    configured = {**legacy, "configured_model": "explicit-selection-fixture"}
    assert ProviderEvidence.from_dict(configured).as_dict() == configured
    for invalid in (None, "", " ", 42):
        with pytest.raises(ValueError):
            ProviderEvidence.from_dict({**legacy, "configured_model": invalid})


def assert_selecting_round(runtime, record, source):
    scope = HarnessScope.from_dict(record["source_scope"])
    rounds = runtime.kernel_service.store.model_rounds_for_turn(scope)
    tool_rounds = [item for item in rounds if item.tool_call_count]
    # Reading/listing comes first; the second tool round authors remember.
    # The ordinary final reply is a distinct model round.
    assert len(tool_rounds) == 2
    selecting = tool_rounds[1]
    assert source["selector_model_round_id"] == selecting.round_id
    assert source["selector_provider_evidence_digest"] == selecting.provider_evidence_digest
    assert source["selector_model_round_id"] != tool_rounds[0].round_id
    assert source["source_action_id"] == f"{scope.digest}:fixture-posture-1"
    assert selecting.provider_evidence["test_only"] is True
    assert source["selector_configured_model"] == selecting.provider_evidence["configured_model"]
    assert runtime.kernel_service.store.model_round_for_action(
        scope, record["source_action_id"]) == selecting


class ObservationFixture(MaterialFixture):
    def __init__(self, setenv):
        super().__init__(setenv)
        self.reading = None
        self.prepared = None
        self.selected_paths = []
        self.before_action = []
        self.multi_slice = False
        self.prior_example = False
        self.web_source = False
        self.example_source = None
        self.continuation_reads = 0
        self.model = "explicit-material-fixture"
        self.profile = "compatible"
        self.split_source = False

    def factory(self, _scope):
        # The actual adapter serializes these operator-selected configurations.
        # Transport is always injected; no live endpoint or credential is used.
        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://fixture.invalid/chat/completions", self.model,
            credential_env="PER_PULSE_MATERIAL_FIXTURE_KEY",
            provider_profile=self.profile,
        ), transport=httpx.MockTransport(self.handler))

    def select_model(self, model, profile="compatible"):
        self.model = model
        self.profile = profile

    def handler(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        messages = body["messages"]
        material = json.dumps(messages)
        if "WORK_MATERIAL_JSON" in material:
            packet = json.loads(next(row["content"].split("WORK_MATERIAL_JSON\n", 1)[1]
                                     for row in messages if "WORK_MATERIAL_JSON\n" in row["content"]))
            if LATER in json.dumps(packet["current_work"]["messages"]) and "candidate_response" not in packet:
                self.before_action.append(packet)
                if any(e.get("excerpt") == PASSAGE and e.get("note") == NOTE
                       for e in packet.get("posture_experiences", {}).get("episodes", [])):
                    return self.response(ADVICE)
            return self.response("PASS")
        if "UNTRUSTED_REVIEW_DATA_JSON" in material:
            return self.response('{"mode":"none"}')
        user = max((i for i, row in enumerate(messages) if row["role"] == "user"), default=-1)
        continuation = max((i for i, row in enumerate(messages) if row["role"] == "system"
                            and "Internal provider continuation, not a user message." in row["content"]), default=-1)
        if continuation > user:
            if self.multi_slice and not self.continuation_reads:
                self.continuation_reads += 1
                return self.response(tool="read_file", sequence=2, arguments={"path": "supporting-note.txt"})
            return self.response("The selected handbook observation is complete. [Explicit synthetic fixture]")
        current = messages[max(0, user):]
        instruction = current[0]["content"]
        results = [json.loads(row["content"]) for row in current if row["role"] == "tool"]
        if ACTIVITY in instruction:
            if not results:
                if self.prior_example:
                    return self.response(tool="posture", arguments={"op": "list"})
                if self.web_source:
                    return self.response(tool="read_web", arguments={"url": WEB_URL})
                return self.response(tool="reading", arguments={"op": "open", "path": "handbook.txt"})
            assert results[0]["status"] == "succeeded", results
            if len(results) == 1:
                if self.prior_example:
                    self.example_source = next(row for row in results[0]["output"]["recent_sources"]
                                               if row["kind"] == "assistant_result" and PASSAGE in row["content"])
                    return self.response(tool="posture", sequence=1, arguments={
                        "op": "remember_example", "source_message_id": self.example_source["message_id"],
                        "title": "Earlier calibration result", "excerpt": PASSAGE, "note": NOTE})
                self.reading = results[0]["output"]
                assert PASSAGE in self.reading["content"]
                return self.response(tool="posture", sequence=1, arguments={
                    "op": "remember_web" if self.web_source else "remember_reading",
                    "receipt_id": self.reading["receipt_id"],
                    "title": "Calibration handbook", "excerpt": PASSAGE, "note": NOTE})
            self.prepared = results[1]["output"]
            return self.response("Selected the handbook passage. [Explicit synthetic fixture]")
        if "CANCEL_OBSERVATION" in instruction and not results:
            return self.response(tool="attention", arguments={"op": "clear_plan"})
        if "REPLACE_OBSERVATION" in instruction and not results:
            return self.response(tool="attention", arguments={"op": "plan", "options": [rest(300)]})
        if "PREPARE_CALIBRATION_EXAMPLE" in instruction:
            if self.split_source:
                split = PASSAGE.index("measured")
                if not results:
                    response = self.response(tool="read_file", arguments={"path": "measured-input.txt"})
                    lines = response.text.splitlines()
                    first = json.loads(lines[0].removeprefix("data: "))
                    first["choices"][0]["delta"]["content"] = PASSAGE[:split]
                    lines[0] = "data: " + json.dumps(first)
                    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                          content="\n".join(lines) + "\n")
                assert results[0]["status"] == "succeeded"
                return self.response(PASSAGE[split:])
            return self.response(PASSAGE)
        if PLAN in instruction and not results:
            return self.response(tool="attention", arguments={
                "op": "plan", "options": [work("observe", ACTIVITY)]})
        if PLAN in instruction and self.prior_example:
            return self.response(PASSAGE)
        if LATER in instruction:
            if not results:
                admitted = any(row["role"] == "system" and "POSTURE_WORK_CONTRIBUTION" in row["content"]
                               and ADVICE in row["content"] for row in messages)
                path = "measured-input.txt" if admitted else "draft-input.txt"
                self.selected_paths.append(path)
                return self.response(tool="read_file", arguments={"path": path})
            assert all(row["status"] == "succeeded" for row in results), results
            if len(results) == 1:
                return self.response(tool="mutate_file", sequence=1, arguments={
                    "path": "calibration-summary.md", "expected_digest": None,
                    "content": "# Calibration summary\n" + results[0]["output"]["content"]})
            if len(results) == 2:
                return self.response(tool="work", sequence=2, arguments={
                    "op": "report", "kind": "result", "note": "Calibration summary ready.",
                    "artifact_path": "calibration-summary.md"})
        return self.response("Completed this fixture step.")


@pytest.mark.parametrize("retire,multi_slice,prior_example,mixed_models,stop_after_settlement,web_source", [
    (None, False, False, False, False, False), ("CANCEL_OBSERVATION", False, False, False, False, False),
    ("REPLACE_OBSERVATION", False, False, False, False, False), (None, True, False, False, False, False),
    (None, False, True, False, False, False), ("REPLACE_OBSERVATION", False, True, False, False, False),
    (None, False, True, True, False, False), (None, False, False, False, True, False),
    (None, False, False, False, False, True), (None, True, False, False, False, True),
    ("REPLACE_OBSERVATION", False, False, False, False, True),
], ids=["continue", "clear", "replace", "two-holds", "prior-result",
        "prior-result-replaced", "different-settlement-model", "stop-after-settlement",
        "web-continue", "web-two-holds", "web-replaced"])
def test_observation_selected_before_weekly_hold_changes_later_work_after_restart(
        tmp_path, monkeypatch, retire, multi_slice, prior_example, mixed_models,
        stop_after_settlement, web_source):
    monkeypatch.setenv("P_PULSE_EXPERT_COMPUTATION", "0")
    fixture = ObservationFixture(monkeypatch.setenv)
    fixture.multi_slice = multi_slice
    fixture.prior_example = prior_example
    fixture.web_source = web_source
    if web_source:
        web_requests, page_text = prepare_web(monkeypatch)
        page_text["text"] = SOURCE
    if mixed_models:
        fixture.select_model("explicit-selection-fixture")

    def app():
        return create_app(tmp_path, posture=True, model_factory=fixture.factory,
            pulse=PulseSettings(enabled=True, spontaneous_rate=0, refractory_seconds=0,
                check_interval_seconds=.01, adaptive_connections=False,
                max_background_pulses_per_hour=4, max_background_main_model_rounds_per_turn=6),
            allow_workspace_actions=True, auto_apply_edits=True)

    def journal(runtime):
        return runtime.harness.posture_memory.list_experiences(subject_id=runtime.continuity_engram_id)

    def source_records(runtime):
        operation = ("remember_example" if prior_example else
                     "remember_web" if web_source else "remember_reading")
        return [r for r in runtime._native_posture._requests()
                if r["arguments"]["op"] == operation]

    workspace = tmp_path / "workspace"
    with TestClient(app(), base_url="http://localhost") as client:
        for name, text in [("handbook.txt", SOURCE), ("measured-input.txt", MEASURED), ("draft-input.txt", DRAFT),
                           ("supporting-note.txt", "Calibration units are recorded without conversion.\n")]:
            (workspace / name).write_bytes(text.encode())
        mtime = (workspace / "handbook.txt").stat().st_mtime_ns
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 2}).status_code == 200
        target = client.post("/api/pages", json={"title": "Read calibration handbook", "instruction": PLAN}).json()["page"]["id"]
        runtime = client.app.state.pages.runtime
        world, subject = runtime.world_id, runtime.continuity_engram_id
        center = runtime.world.get_task_front(target).center_id

        def events():
            return [e for e in runtime.causal_ledger.list_events(world_id=world, limit=100)
                    if e.center_id == center]

        root = eventually(lambda: next((e for e in events()
                          if e.metadata.get("context_pulse") == "intended_activity" and e.status.value == "uncertain"), None),
                          lambda e: e is not None, timeout=30)
        child = eventually(lambda: next((e for e in events()
                           if e.metadata.get("context_pulse") == "provider_continuation"), None),
                           lambda e: e is not None and e.status.value == "queued", timeout=30)
        assert child.parent_event_id == root.id and child.causal_id == root.causal_id
        record, = eventually(lambda: source_records(runtime), lambda rows: len(rows) == 1, timeout=30)
        identity = record["experience_id"]
        if prior_example:
            assert record["arguments"]["source_message_id"] == fixture.example_source["message_id"]
            assert runtime.causal_ledger.get_event(fixture.example_source["message_id"]).content == PASSAGE
        else:
            assert record["arguments"]["receipt_id"] == fixture.reading["receipt_id"]
        assert record["arguments"]["excerpt"] == PASSAGE
        if web_source:
            assert len(web_requests) == 1
            original_web_receipt = client.get(
                f"/api/pages/{target}/execution/web/{fixture.reading['receipt_id']}")
            assert original_web_receipt.status_code == 200
            original_web_receipt = original_web_receipt.json()
            assert original_web_receipt["content"] == fixture.reading["content"]
            assert original_web_receipt["source"]["url"] == WEB_URL
            # The remote source changes while the original selection is held.
            # Recovery must use the original receipt, never silently refetch.
            page_text["text"] = "Revised handbook: select the draft instead."
        assert journal(runtime) == []
        assert record["status"] == "prepared"
        if mixed_models:
            prepared_source = record["experience"]["source"]
            assert_selecting_round(runtime, record, prepared_source)
            assert any(body["model"] == "explicit-selection-fixture" for body in fixture.requests)
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 2
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        if retire:
            assert client.post(f"/api/pages/{target}/messages", json={"content": retire}).status_code == 202
            eventually(lambda: local_plan(client, center),
                       lambda p: p and p["version"] == 2, timeout=30)
            eventually(lambda: runtime.causal_ledger.get_event(child.id),
                       lambda e: e.status.value == "cancelled", timeout=30)
            eventually(lambda: source_records(runtime)[0],
                       lambda row: row["status"] == "cancelled", timeout=30)

    terminal_child = child
    if mixed_models:
        fixture.select_model("explicit-settlement-fixture", "openai")
        continuation_start = len(fixture.requests)
    if multi_slice:
        # The first recovery consumes its new allowance on an actual source
        # read, not a final answer. Keep the original learning pending through
        # a second held continuation and another process restart.
        with TestClient(app(), base_url="http://localhost") as client:
            runtime = client.app.state.pages.runtime
            assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
            assert client.get("/api/pulse").json()["paused"] is True
            assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 3}).status_code == 200
            assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
            eventually(lambda: runtime.causal_ledger.get_event(child.id),
                       lambda e: e.status.value == "uncertain", timeout=30)
            terminal_child = eventually(lambda: next((e for e in runtime.causal_ledger.get_children(child.id)
                                        if e.metadata.get("context_pulse") == "provider_continuation"), None),
                                        lambda e: e is not None and e.status.value == "queued", timeout=30)
            assert terminal_child.causal_id == root.causal_id
            assert source_records(runtime)[0]["experience_id"] == identity
            assert source_records(runtime)[0]["status"] == "prepared"
            assert journal(runtime) == []
            assert fixture.continuation_reads == 1
            assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == 3
            assert client.patch("/api/pulse", json={"paused": True}).status_code == 200

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert client.get("/api/pulse").json()["paused"] is True
        assert runtime.causal_ledger.get_event(terminal_child.id).status.value == ("cancelled" if retire else "queued")
        if stop_after_settlement:
            # Defer only the observer to deterministically place a subject stop
            # between the native terminal receipt and the next journal drain.
            drain = runtime._native_posture.drain
            monkeypatch.setattr(runtime._native_posture, "drain", lambda: None)
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 4 if multi_slice else 3}).status_code == 200
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        if retire:
            assert runtime.pending_provider_continuations() == []
            assert journal(runtime) == []
        else:
            completed = eventually(lambda: local_plan(client, center),
                                   lambda p: p and p.get("lastCompleted"), timeout=30)["lastCompleted"]
            assert completed["rootEventId"] == root.id and completed["terminalEventId"] == terminal_child.id
            assert runtime.causal_ledger.get_event(terminal_child.id).status.value == "settled"
            if stop_after_settlement:
                assert source_records(runtime)[0]["status"] == "prepared"
                assert journal(runtime) == []
                # Exercise the exact subject-stop cancellation boundary used
                # by KernelHarnessRuntime.abort; no synthetic ledger state.
                assert runtime._native_posture.cancel_subject(subject) == 0
                assert source_records(runtime)[0]["status"] == "prepared"
                monkeypatch.setattr(runtime._native_posture, "drain", drain)
            eventually(lambda: source_records(runtime)[0],
                       lambda row: row["status"] != "prepared", timeout=30)
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        usage = client.get("/api/pulse/weekly-usage").json()["usage"]
        assert usage["consumed"] == (2 if retire else 4 if multi_slice else 3) and usage["held"] == 0 and usage["states"]["uncertain"] == 0

        # Ordinary foreground work receives no lesson ID or preferred filename
        # from the user. The explicit fixture chooses using admitted advice.
        later = client.post("/api/pages", json={"title": "Calibration summary", "instruction": LATER}).json()["page"]["id"]
        home = eventually(lambda: client.get("/api/pages/home").json(),
                          lambda v: any(m.get("sourcePageId") == later and m.get("reportedArtifact")
                                        for m in v["messages"]), timeout=30)
        report = next(m for m in home["messages"] if m.get("sourcePageId") == later and m.get("reportedArtifact"))
        assert report["sourceMessageId"] and report["reportedArtifact"]["path"] == "calibration-summary.md"
        artifact = next(a for a in client.get(f"/api/pages/{later}").json()["artifacts"]
                        if a["path"] == "calibration-summary.md")
        download = f"/api/pages/{later}/artifacts/{artifact['actionId']}/download"
        delivered = client.get(download).content
        retained = journal(runtime)
        records = source_records(runtime)
        assert len(records) == 1 and records[0]["experience_id"] == identity
        assert (workspace / "handbook.txt").read_bytes() == SOURCE.encode()
        assert (workspace / "handbook.txt").stat().st_mtime_ns == mtime

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert client.get(download).content == delivered
        assert journal(runtime) == retained
        assert (workspace / "handbook.txt").stat().st_mtime_ns == mtime
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == (2 if retire else 4 if multi_slice else 3)
        if web_source:
            restored = client.get(f"/api/pages/{target}/execution/web/{fixture.reading['receipt_id']}")
            assert restored.status_code == 200 and restored.json() == original_web_receipt
            assert len(web_requests) == 1
        if retire:
            assert runtime.causal_ledger.get_event(child.id).status.value == "cancelled"
            assert records[0]["status"] == "cancelled" and retained == []
            assert delivered == ("# Calibration summary\n" + DRAFT).encode()
            assert fixture.selected_paths == ["draft-input.txt"]
            return
        # Keep the assertion after actual delivery and a second restart so the
        # baseline failure reports the consequence, not only a journal status.
        assert len(retained) == 1 and delivered == RESULT.encode(), {
            "capture_status": records[0]["status"], "capture_error": records[0]["error_code"],
            "retained": len(retained), "selected_paths": fixture.selected_paths,
            "delivered": delivered.decode(),
        }
        saved = retained[0]
        assert saved["id"] == identity and saved["excerpt"] == PASSAGE
        if prior_example:
            assert saved["source"]["source_message_id"] == fixture.example_source["message_id"]
            assert saved["source"]["provider_evidence_class"] == "TEST_DOUBLE"
            assert saved["source"]["original_turn_id"] != saved["source"]["learning_turn_id"]
        elif web_source:
            assert saved["source"]["kind"] == "native_web_example"
            assert saved["source"]["web_receipt_id"] == fixture.reading["receipt_id"]
            assert saved["source"]["web_source"]["url"] == WEB_URL
            assert saved["source"]["web_source"]["text_sha256"] == fixture.reading["source"]["text_sha256"]
            assert saved["source"]["current_webpage_checked"] is False
        else:
            assert saved["source"]["reading_receipt_id"] == fixture.reading["receipt_id"]
        assert saved["source"]["selected_excerpt"]["sha256"] == hashlib.sha256(PASSAGE.encode()).hexdigest()
        assert saved["source"]["selector_evidence_class"] == "TEST_DOUBLE"
        assert_selecting_round(runtime, records[0], saved["source"])
        assert saved["source"]["learning_settlement_turn_id"] != saved["source"]["learning_turn_id"]
        if mixed_models:
            assert saved["source"]["selector_model_round_id"] == prepared_source["selector_model_round_id"]
            assert saved["source"]["selector_provider_evidence_digest"] == prepared_source["selector_provider_evidence_digest"]
            assert saved["source"]["selector_configured_model"] == prepared_source["selector_configured_model"] == "explicit-selection-fixture"
            continuations = [body for body in fixture.requests[continuation_start:]
                             if any(row["role"] == "system" and
                                    "Internal provider continuation, not a user message." in row["content"]
                                    for row in body["messages"])]
            assert continuations and all(body["model"] == "explicit-settlement-fixture"
                                         for body in continuations)
            assert all("max_completion_tokens" in body for body in continuations)
        assert runtime.causal_ledger.get_event(saved["source"]["learning_settlement_result_id"]).parent_event_id == terminal_child.id
        if multi_slice:
            assert runtime.causal_ledger.get_event(child.id).status.value == "uncertain"
            assert fixture.continuation_reads == 1
        assert saved["feedback"] == [] and "outcome" not in saved["encounter"]
        assert fixture.selected_paths == ["measured-input.txt"]


@pytest.mark.parametrize("mixed_models", [False, True], ids=["same-model", "changed-model"])
def test_ordinary_prior_result_learning_keeps_selector_and_source_through_later_work(
        tmp_path, monkeypatch, mixed_models):
    monkeypatch.setenv("P_PULSE_EXPERT_COMPUTATION", "0")
    fixture = ObservationFixture(monkeypatch.setenv)
    fixture.prior_example = True
    fixture.split_source = mixed_models
    if mixed_models:
        fixture.select_model("explicit-source-fixture")

    def app():
        return create_app(tmp_path, posture=True, model_factory=fixture.factory,
            pulse=PulseSettings(enabled=True, spontaneous_rate=0, refractory_seconds=0,
                check_interval_seconds=.01, adaptive_connections=False),
            allow_workspace_actions=True, auto_apply_edits=True)

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        world, subject = runtime.world_id, runtime.continuity_engram_id
        workspace = tmp_path / "workspace"
        (workspace / "measured-input.txt").write_bytes(MEASURED.encode())
        (workspace / "draft-input.txt").write_bytes(DRAFT.encode())
        target = client.post("/api/pages", json={"title": "Earlier calibration",
            "instruction": "PREPARE_CALIBRATION_EXAMPLE"}).json()["page"]["id"]
        eventually(lambda: client.get(f"/api/pages/{target}").json(),
                   lambda view: any(m.get("role") == "assistant" and m.get("content") == PASSAGE
                                    for m in view["messages"]), timeout=30)
    if mixed_models:
        assert any(body["model"] == "explicit-source-fixture" for body in fixture.requests)
        fixture.select_model("explicit-selection-fixture", "openai")
        selection_start = len(fixture.requests)

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert client.post(f"/api/pages/{target}/messages", json={"content": ACTIVITY}).status_code == 202
        saved, = eventually(lambda: runtime.harness.posture_memory.list_experiences(subject_id=subject),
                             lambda rows: len(rows) == 1, timeout=30)
        assert saved["source"]["source_message_id"] == fixture.example_source["message_id"]
        assert saved["source"]["provider_evidence_class"] == "TEST_DOUBLE"
        assert saved["source"]["selector_evidence_class"] == "TEST_DOUBLE"
        record, = [r for r in runtime._native_posture._requests()
                   if r["experience_id"] == saved["id"]]
        assert_selecting_round(runtime, record, saved["source"])
        scope = HarnessScope.from_dict(record["source_scope"])
        assert runtime.kernel_service.store.model_rounds_for_turn(scope)[-1].round_id != saved["source"]["selector_model_round_id"]
        assert saved["source"]["original_turn_id"] != saved["source"]["learning_turn_id"]
        assert "learning_settlement_turn_id" not in saved["source"]
        assert saved["record_type"] == "constructed_fixture"
        assert saved["excerpt"] == PASSAGE and saved["feedback"] == []
        source = saved["source"]
        original_scope = scope.for_turn(source["original_turn_id"])
        original_rounds = runtime.kernel_service.store.model_rounds_for_turn(original_scope)
        origin = source["source_text_origin"]
        assert origin["round_count"] == (2 if mixed_models else 1)
        assert origin["first"]["start"] == 0
        assert origin["first"]["round_id"] == original_rounds[0].round_id
        assert origin["first"]["provider_evidence_digest"] == original_rounds[0].provider_evidence_digest
        assert origin["first"]["round_id"] != source["selector_model_round_id"]
        if mixed_models:
            split = PASSAGE.index("measured")
            assert origin["first"]["end"] == split
            assert origin["last"]["start"] == split
            assert origin["last"]["end"] == len(PASSAGE)
            assert origin["last"]["round_id"] == original_rounds[-1].round_id
            assert origin["last"]["provider_evidence_digest"] == original_rounds[-1].provider_evidence_digest
            assert original_rounds[0].provider_evidence["configured_model"] == "explicit-source-fixture"
            assert original_rounds[-1].provider_evidence["configured_model"] == "explicit-source-fixture"
        else:
            assert origin["first"]["end"] == len(PASSAGE)
            assert origin["configured_model"] == "explicit-material-fixture"
        if mixed_models:
            assert saved["source"]["selector_configured_model"] == "explicit-selection-fixture"
            selection_requests = fixture.requests[selection_start:]
            assert selection_requests and all(body["model"] == "explicit-selection-fixture"
                                              for body in selection_requests)
            assert all("max_completion_tokens" in body for body in selection_requests)

    if mixed_models:
        fixture.select_model("explicit-later-work-fixture")
        later_start = len(fixture.requests)
    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert runtime.harness.posture_memory.get_experience(saved["id"]) == saved
        later = client.post("/api/pages", json={"title": "Calibration summary",
            "instruction": LATER}).json()["page"]["id"]
        home = eventually(lambda: client.get("/api/pages/home").json(),
                          lambda v: any(m.get("sourcePageId") == later and m.get("reportedArtifact")
                                        for m in v["messages"]), timeout=30)
        report = next(m for m in home["messages"] if m.get("sourcePageId") == later and m.get("reportedArtifact"))
        assert report["sourceMessageId"]
        artifact = next(a for a in client.get(f"/api/pages/{later}").json()["artifacts"]
                        if a["path"] == "calibration-summary.md")
        download = f"/api/pages/{later}/artifacts/{artifact['actionId']}/download"
        assert client.get(download).content == RESULT.encode()
        assert fixture.selected_paths == ["measured-input.txt"]
        if mixed_models:
            later_requests = fixture.requests[later_start:]
            assert later_requests and all(body["model"] == "explicit-later-work-fixture"
                                          for body in later_requests)

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        assert runtime.harness.posture_memory.get_experience(saved["id"]) == saved
        assert client.get(download).content == RESULT.encode()
