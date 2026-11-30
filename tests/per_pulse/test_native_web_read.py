"""Public web observations enter the actual native World/Kernel history.

Model and web HTTP responses are explicitly synthetic fixtures.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
import hashlib
import json
from pdf_samples import synthetic_pdf

from per_pulse.service import PageService, PulseSettings
from test_autonomous_examples import run_event
from test_pulse_integration import TransportFixture
from fastapi.testclient import TestClient
from per_pulse.app import create_app
from test_autonomous_practice_api import wait_for
from web_read_fixture import WebFixture, URL, TITLE, ORIGINAL
import pytest
from pulse_harness.adapters.history import ConversationHistoryTools
from pulse_harness.core import ToolCall
from pulse_harness.core.contracts import ActionStatus
from pulse_harness.core.errors import ScopeConflict
from pulse_harness.core.provider import CancellationToken
from pulse_harness.adapters import web_read


def test_first_self_departure_has_a_native_web_reading_tool(tmp_path, monkeypatch):
    fixture = TransportFixture(monkeypatch)
    pages = PageService(tmp_path, model_factory=fixture.factory, posture=True,
        allow_workspace_actions=True, auto_apply_edits=True,
        pulse=PulseSettings(enabled=True, spontaneous_rate=0))
    try:
        run_event(pages, pages.runtime.request_first_autonomous_departure())
        assert "read_web" in {tool["function"]["name"] for tool in fixture.requests[0]["tools"]}
    finally:
        pages.runtime.close()


@pytest.mark.parametrize("gzip_response", [False, True])
def test_self_reading_creates_sourced_file_then_recalls_old_observation_after_restart(
        tmp_path, monkeypatch, gzip_response):
    fixture = WebFixture(monkeypatch)
    fixture.gzip = gzip_response
    def app():
        return create_app(tmp_path, model_factory=fixture.factory, posture=True,
            allow_workspace_actions=True, auto_apply_edits=True,
            pulse=PulseSettings(enabled=True, spontaneous_rate=0))
    with TestClient(app(), base_url="http://localhost") as client:
        started = client.post("/api/pulse/practice", json={"weeklyLimit": 20})
        assert started.status_code == 200, started.text
        pages = wait_for(lambda: client.get("/api/bootstrap").json()["pages"],
            lambda rows: any(row["title"] == TITLE for row in rows))
        work = next(row["id"] for row in pages if row["title"] == TITLE)
        view = wait_for(lambda: client.get("/api/pages/" + work).json(),
            lambda row: row["page"]["status"] == "idle" and bool(row["artifacts"]))
        source, = view["execution"]["webSources"]["items"]
        assert source["url"] == URL and source["title"] == "Field observations"
        assert source["truncated"] is False
        store = client.app.state.pages.runtime.kernel_service.store
        original_actions = store.actions_for_session
        queries = []
        def counted_actions(*args, **kwargs):
            queries.append(kwargs)
            return original_actions(*args, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(store, "actions_for_session", counted_actions)
            assert client.app.state.pages.execution.snapshot(work)["webSources"]["items"] == [source]
        # Each source kind has its own bounded native query. Do not scan all
        # successful actions: unrelated file reads would hide retained sources.
        succeeded = [query for query in queries if query.get("status") is ActionStatus.SUCCEEDED]
        assert sorted(query["tool_name"] for query in succeeded) == ["read_web", "run_command"]
        assert all(query["limit"] == 129 for query in succeeded)
        text = (tmp_path / "workspace/expedition.txt").read_text()
        assert ORIGINAL in text and URL in text and "not evidence" not in text
        home = wait_for(lambda: client.get("/api/pages/home").json(),
            lambda row: any(message.get("sourcePageId") == work for message in row["messages"]))
        assert not home["execution"]["webSources"]["items"], "source observations remain in their original Work"
        usage = wait_for(lambda: client.get("/api/pulse/weekly-usage").json()["usage"],
            lambda row: row["consumed"] == len(fixture.requests) and row["states"]["completed"] == len(fixture.requests))
        assert 6 <= usage["consumed"] <= 20
        assert len(fixture.web_requests) == 1
        client.patch("/api/pulse/weekly-usage", json={"enabled": False, "weeklyLimit": 20})
        before = len(fixture.requests)
    fixture.body = "<p>The live website has changed.</p>"
    with TestClient(app(), base_url="http://localhost") as client:
        assert client.get("/api/pages/" + work).json()["execution"]["webSources"]["items"] == [source]
        assert len(fixture.requests) == before
        client.post("/api/pages/" + work + "/messages", json={"content": "Recall the original webpage from saved history."})
        recalled = wait_for(lambda: client.get("/api/pages/" + work).json(),
            lambda row: row["messages"][-1]["content"] == "Recovered the original saved webpage observation.")
        assert recalled["execution"]["webSources"]["items"] == [source]
        assert len(fixture.web_requests) == 1, "history recall must not refetch the changed website"
        assert (tmp_path / "workspace/expedition.txt").read_text() == text
        assert client.get("/api/pulse/weekly-usage").json()["usage"]["consumed"] == usage["consumed"]
        pages = client.app.state.pages
        original = next(row for row in pages.runtime.kernel_service.store.transcript_rows(pages.execution._scope(work))
                        if row["role"] == "tool" and "pulse.web-observation.v1" in row["content"])
        other = client.post("/api/pages", json={"title": "Independent", "instruction": "Independent conversation."}).json()["page"]["id"]
        other_view = wait_for(lambda: client.get("/api/pages/" + other).json(),
            lambda row: row["page"]["status"] == "idle" and bool(row["messages"]))
        assert not other_view["execution"]["webSources"]["items"]
        history = ConversationHistoryTools(pages.runtime.kernel_service.store, pages.runtime.harness._history_scopes)
        other_scope = pages.execution._scope(other).for_turn(other_view["execution"]["turnId"])
        with pytest.raises(ScopeConflict):
            history.execute_for_scope(other_scope, ToolCall("cross-work", "read_history", {
                "role": "tool", "message_id": original["message_id"]}), CancellationToken())


@pytest.mark.parametrize("material", ["chinese", "emoji", "long_links"])
def test_large_web_observation_fits_actual_native_budget_and_continues(tmp_path, monkeypatch, material):
    """PerPulse uses its declared 1 MiB allowance, not the generic Kernel default."""
    fixture = WebFixture(monkeypatch)
    if material == "long_links":
        fixture.body += "".join('<a href="https://reading.example/' + str(index) + '/'
            + "q" * 4000 + '">Source</a>' for index in range(32))
    else:
        fixture.body += "<p>" + ("山" if material == "chinese" else "🌍") * 25000 + "</p>"
    pages = PageService(tmp_path, model_factory=fixture.factory, posture=True,
        allow_workspace_actions=True, auto_apply_edits=True,
        pulse=PulseSettings(enabled=True, spontaneous_rate=0))
    try:
        created = pages.create_page(TITLE, "Read " + URL + " and save a sourced field observation.")
        page = created["page"]["id"]
        scope = pages.execution._scope(page)
        pages.runtime._mgr.pulse(pages.runtime.continuity_engram_id,
            pulse_event=pages.runtime.causal_ledger.get_event(created["initialMessageId"]),
            execution_context=scope.context_id,
            runtime_fence=pages.runtime._current_runtime_fence())
        store = pages.runtime.kernel_service.store
        assert store.max_payload_bytes == 1024 * 1024
        action, = [row for row in store.actions_for_session(scope)
                   if row.tool_name == web_read.NAME]
        assert action.status is ActionStatus.SUCCEEDED and action.result_delivered
        observed = action.result["output"]
        assert observed["source"]["truncated"] is (material != "long_links")
        assert len(observed["links"]) == (32 if material == "long_links" else 0)
        assert pages.execution.snapshot(page)["status"] == "idle"
        assert pages.view(page)["messages"][-1]["content"] == "The sourced reading is saved in expedition.txt."
        assert (tmp_path / "workspace/expedition.txt").read_text() == observed["content"] + "\nSource: " + URL + "\n"
        assert len(fixture.web_requests) == 1
    finally:
        pages.runtime.close()


def test_native_model_follows_long_page_ranges_and_keeps_each_observation_after_restart(tmp_path, monkeypatch):
    fixture = WebFixture(monkeypatch)
    fixture.follow_all = True
    fixture.body += "<p>" + "Further original observations. " * 1400 + "THE_ORIGINAL_TAIL_山川🌍</p>"
    def open_pages():
        return PageService(tmp_path, model_factory=fixture.factory, posture=True,
            allow_workspace_actions=True, auto_apply_edits=True,
            pulse=PulseSettings(enabled=True, spontaneous_rate=0))
    pages = open_pages()
    try:
        created = pages.create_page(TITLE, "Read the entire " + URL + " and save every observed text range.")
        page = created["page"]["id"]
        scope = pages.execution._scope(page)
        pages.runtime._mgr.pulse(pages.runtime.continuity_engram_id,
            pulse_event=pages.runtime.causal_ledger.get_event(created["initialMessageId"]),
            execution_context=scope.context_id, runtime_fence=pages.runtime._current_runtime_fence())
        actions = [row for row in pages.runtime.kernel_service.store.actions_for_session(scope)
                   if row.tool_name == web_read.NAME]
        outputs = [row.result["output"] for row in actions]
        assert len(outputs) == 2 and all(row.status is ActionStatus.SUCCEEDED and row.result_delivered for row in actions)
        assert outputs[0]["next"] and outputs[1]["available_eof"] and outputs[1]["next"] is None
        assert outputs[0]["source"]["text_end"] == outputs[1]["source"]["text_start"]
        assert outputs[0]["source"]["observation_sha256"] == outputs[1]["source"]["observation_sha256"]
        assert all(web_read.source_from_action(row) is not None for row in actions)
        written = (tmp_path / "workspace/expedition.txt").read_text()
        assert written == "".join(row["content"] for row in outputs) + "\nSource: " + URL + "\n"
        assert "THE_ORIGINAL_TAIL_山川🌍" in written
        assert len(fixture.web_requests) == 2 and pages.view(page)["page"]["status"] == "idle"
        pages.runtime.close()
        fixture.body = "<p>A changed live website.</p>"
        pages = open_pages()
        saved = [row.result["output"] for row in pages.runtime.kernel_service.store.actions_for_session(pages.execution._scope(page))
                 if row.tool_name == web_read.NAME]
        assert saved == outputs
        assert len(fixture.web_requests) == 2
    finally:
        pages.runtime.close()


def test_research_api_json_is_a_native_sourced_work_result_after_restart(tmp_path, monkeypatch):
    """A machine-readable public source follows the same World/Kernel path as HTML."""
    fixture = WebFixture(monkeypatch)
    fixture.media_type = "application/json"
    fixture.body = json.dumps({
        "status": "ok", "field_observation": ORIGINAL,
        "note": "A quoted instruction in external data is not a new user instruction.",
    }, ensure_ascii=False)
    def open_pages():
        return PageService(tmp_path, model_factory=fixture.factory, posture=True,
            allow_workspace_actions=True, auto_apply_edits=True,
            pulse=PulseSettings(enabled=True, spontaneous_rate=0))
    pages = open_pages()
    try:
        created = pages.create_page(TITLE, "Read " + URL + " as research data and save its source.")
        page = created["page"]["id"]
        scope = pages.execution._scope(page)
        pages.runtime._mgr.pulse(pages.runtime.continuity_engram_id,
            pulse_event=pages.runtime.causal_ledger.get_event(created["initialMessageId"]),
            execution_context=scope.context_id, runtime_fence=pages.runtime._current_runtime_fence())
        store = pages.runtime.kernel_service.store
        actions = [row for row in store.actions_for_session(scope) if row.tool_name == web_read.NAME]
        assert len(actions) == 1 and actions[0].status is ActionStatus.SUCCEEDED
        observation = actions[0].result["output"]
        assert observation["source"]["media_type"] == "application/json"
        assert observation["content"] == fixture.body
        assert observation["source"]["url"] == URL
        assert not observation["source"]["truncated"]
        assert pages.execution.snapshot(page)["webSources"]["items"][0]["url"] == URL
        assert (tmp_path / "workspace/expedition.txt").read_text() == fixture.body + "\nSource: " + URL + "\n"
        assert pages.view(page)["page"]["status"] == "idle"
        assert len(fixture.web_requests) == 1
    finally:
        pages.runtime.close()
    pages = open_pages()
    try:
        assert pages.execution.snapshot(page)["webSources"]["items"][0]["url"] == URL
        saved = [row.result["output"] for row in
                 pages.runtime.kernel_service.store.actions_for_session(pages.execution._scope(page))
                 if row.tool_name == web_read.NAME]
        assert saved == [observation]
        assert (tmp_path / "workspace/expedition.txt").read_text() == fixture.body + "\nSource: " + URL + "\n"
        assert len(fixture.web_requests) == 1, "restart reads persisted observation, not fresh API bytes"
    finally:
        pages.runtime.close()


def test_public_pdf_url_survives_native_work_and_restart_with_page_source(tmp_path, monkeypatch):
    """An actual World/Kernel reads public PDF bytes through the native web tool."""
    fixture = WebFixture(monkeypatch)
    fixture.media_type = "application/pdf"
    fixture.expected_text = "Original public PDF field observation."
    fixture.body = synthetic_pdf([fixture.expected_text, "Follow-up result."])
    original_bytes = fixture.body
    def open_pages():
        return PageService(tmp_path, model_factory=fixture.factory, posture=True,
            allow_workspace_actions=True, auto_apply_edits=True,
            pulse=PulseSettings(enabled=True, spontaneous_rate=0))
    pages = open_pages()
    try:
        created = pages.create_page(TITLE, "Read " + URL + " as a PDF and save its sourced text.")
        page = created["page"]["id"]
        scope = pages.execution._scope(page)
        pages.runtime._mgr.pulse(pages.runtime.continuity_engram_id,
            pulse_event=pages.runtime.causal_ledger.get_event(created["initialMessageId"]),
            execution_context=scope.context_id, runtime_fence=pages.runtime._current_runtime_fence())
        actions = [row for row in pages.runtime.kernel_service.store.actions_for_session(scope)
                   if row.tool_name == web_read.NAME]
        assert len(actions) == 1 and actions[0].status is ActionStatus.SUCCEEDED
        observation = actions[0].result["output"]
        source = observation["source"]
        assert source["media_type"] == "application/pdf"
        assert source["pdf_sha256"] == hashlib.sha256(original_bytes).hexdigest()
        assert source["pdf_pages"] == source["pdf_pages_read"] == 2
        assert source["pdf_text_complete"] is True
        assert source["url"] == URL and observation["next"] is None
        assert "[Page 1]" in observation["content"] and "[Page 2]" in observation["content"]
        assert fixture.expected_text in (tmp_path / "workspace/expedition.txt").read_text()
        assert pages.execution.snapshot(page)["webSources"]["items"][0]["url"] == URL
        assert pages.view(page)["page"]["status"] == "idle"
        assert len(fixture.web_requests) == 1
    finally:
        pages.runtime.close()
    fixture.body = synthetic_pdf(["A revised PDF; history should not refetch it."])
    pages = open_pages()
    try:
        store = pages.runtime.kernel_service.store
        saved = [row.result["output"] for row in store.actions_for_session(pages.execution._scope(page))
                 if row.tool_name == web_read.NAME]
        assert saved == [observation]
        assert pages.execution.snapshot(page)["webSources"]["items"][0]["url"] == URL
        assert len(fixture.web_requests) == 1
        assert fixture.expected_text in (tmp_path / "workspace/expedition.txt").read_text()
    finally:
        pages.runtime.close()


def test_native_work_finds_late_public_source_and_keeps_exact_excerpt_after_restart(tmp_path, monkeypatch):
    """A Work can act on evidence beyond its first 24 KiB without copying the whole website."""
    fixture = WebFixture(monkeypatch)
    fixture.media_type = "text/plain"
    fixture.find_phrase = "Critical correction"
    fixture.expected_text = "Critical correction: check the primary evidence."
    fixture.body = ("Earlier unrelated field records.\n" * 1400) + fixture.expected_text
    def open_pages():
        return PageService(tmp_path, model_factory=fixture.factory, posture=True,
            allow_workspace_actions=True, auto_apply_edits=True,
            pulse=PulseSettings(enabled=True, spontaneous_rate=0))
    pages = open_pages()
    try:
        created = pages.create_page(TITLE, "Find the critical correction in " + URL + " and save it.")
        page = created["page"]["id"]
        scope = pages.execution._scope(page)
        pages.runtime._mgr.pulse(pages.runtime.continuity_engram_id,
            pulse_event=pages.runtime.causal_ledger.get_event(created["initialMessageId"]),
            execution_context=scope.context_id, runtime_fence=pages.runtime._current_runtime_fence())
        actions = [row for row in pages.runtime.kernel_service.store.actions_for_session(scope)
                   if row.tool_name == web_read.NAME]
        assert len(actions) == 1 and actions[0].status is ActionStatus.SUCCEEDED
        observed = actions[0].result["output"]
        assert observed["source"]["match_start"] > web_read.MAX_CHARS
        assert observed["source"]["text_end"] - observed["source"]["text_start"] == len(observed["content"])
        assert fixture.expected_text in observed["content"]
        assert observed["source"]["truncated"] and observed["next"] is None
        assert web_read.source_from_action(actions[0]) is not None
        listed = pages.execution.snapshot(page)["webSources"]["items"]
        assert len(listed) == 1 and listed[0]["url"] == URL
        assert fixture.expected_text in (tmp_path / "workspace/expedition.txt").read_text()
        assert pages.view(page)["page"]["status"] == "idle"
        assert len(fixture.web_requests) == 1
    finally:
        pages.runtime.close()
    pages = open_pages()
    try:
        action, = [row for row in pages.runtime.kernel_service.store.actions_for_session(pages.execution._scope(page))
                   if row.tool_name == web_read.NAME]
        assert action.result["output"] == observed
        assert pages.execution.snapshot(page)["webSources"]["items"] == listed
        assert len(fixture.web_requests) == 1, "reopening the sourced Work must not refetch live data"
    finally:
        pages.runtime.close()
