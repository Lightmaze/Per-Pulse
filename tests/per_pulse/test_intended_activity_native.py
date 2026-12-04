"""Selected activities use the original World, budgets, Work and action path.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
Model decisions are explicit HTTP fixtures; no external provider is contacted.
"""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_system.core.pulse.context import TickError
from test_pulse_integration import eventually
from test_weekly_host import _settled


def test_intended_activity_uses_native_work_across_budget_hold_and_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("PER_PULSE_ACTIVITY_TEST_KEY", "synthetic-credential")
    calls = []

    def factory(scope):
        def handler(request):
            messages = json.loads(request.content)["messages"]
            calls.append((scope, messages))
            # The fixture chooses from visible messages, not the World store.
            current = messages[max((i for i, m in enumerate(messages) if m["role"] == "user"), default=0):]
            current_text = json.dumps(current)
            full_text = json.dumps(messages)
            activity = next((name for name in ("ACTIVITY_SECOND", "ACTIVITY_FIRST")
                             if name in current_text), None)
            results = [json.loads(m["content"]) for m in current if m["role"] == "tool"]
            action = None
            if activity == "ACTIVITY_FIRST" and not results:
                action = ("mutate_file", {"path": "activity-notes.md", "expected_digest": None,
                                           "content": "Verified measurement: 42.\n"})
            elif activity == "ACTIVITY_SECOND":
                assert "Use verified measurements rather than assumptions" in full_text
                if not results:
                    action = ("read_file", {"path": "activity-notes.md"})
                elif len(results) == 1:
                    assert "Verified measurement: 42." in json.dumps(results[-1])
                    action = ("mutate_file", {"path": "verified-brief.md", "expected_digest": None,
                                               "content": "Verified measurements only: 42.\n"})
                elif len(results) == 2:
                    action = ("work", {"op": "report", "kind": "result", "note": "The verified brief is ready.",
                                       "artifact_path": "verified-brief.md"})
            if action:
                name, arguments = action
                delta = {"tool_calls": [{"index": 0, "id": f"fixture-{activity}-{len(results)}",
                    "type": "function", "function": {"name": name,
                    "arguments": json.dumps(arguments)}}]}
                finish = "tool_calls"
            else:
                delta, finish = {"content": "Completed this fixture step."}, "stop"
            frames = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                      {"choices": [], "usage": {"prompt_tokens": 32, "completion_tokens": 8,
                                                "total_tokens": 40}}]
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                content="".join("data: " + json.dumps(f) + "\n\n" for f in frames) + "data: [DONE]\n\n")
        return ChatHTTPModelAdapter(ChatHTTPConfig("https://fixture.invalid/chat/completions",
            "activity-fixture", credential_env="PER_PULSE_ACTIVITY_TEST_KEY", max_retries=0),
            transport=httpx.MockTransport(handler))

    profile = PulseSettings(enabled=True, spontaneous_rate=0, refractory_seconds=0,
        check_interval_seconds=.01, max_background_provider_tokens_per_hour=240,
        background_provider_token_reservation=60)

    def app():
        return create_app(tmp_path, pulse=profile, posture=False, model_factory=factory,
                          allow_workspace_actions=True, auto_apply_edits=True)

    def selection(center, index):
        return dict(center_id=center, activation_id=f"activation-{index}",
                    activity_id="reading" if index == 1 else "synthesis", policy_version=index,
                    instruction="ACTIVITY_FIRST" if index == 1 else "ACTIVITY_SECOND")

    def usage(client):
        return client.get("/api/pulse/weekly-usage").json()["usage"]

    def budget(client):
        return client.get("/api/pulse").json()["providerTokenBudget"]

    with TestClient(app(), base_url="http://localhost") as client:
        work = client.post("/api/pages", json={"title": "Source practice", "instruction": "Review materials."}).json()["page"]["id"]
        _settled(client, work)
        runtime = client.app.state.pages.runtime
        center = runtime.world.get_task_front(work).center_id
        subject = runtime.continuity_engram_id
        world = runtime.world_id
        controller = runtime.context_pulse
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 2}).status_code == 200
        first = controller.request_intended_activity(**selection(center, 1))
        eventually(lambda: runtime.causal_ledger.get_event(first.id), lambda e: e.status.value == "settled", timeout=15)
        original = tmp_path / "workspace" / "activity-notes.md"
        assert original.read_text() == "Verified measurement: 42.\n"
        original_mtime = original.stat().st_mtime_ns
        assert usage(client)["consumed"] == 2
        assert budget(client)["accountedTokens"] == 80
        second = controller.request_intended_activity(**selection(center, 2))
        assert second.id != first.id and second.engram_id == subject
        assert budget(client)["unaccountedReservations"] == 60
        assert budget(client)["trackedAdmissions"] == 2
        assert budget(client)["charged"] == 140
        assert controller.request_intended_activity(**selection(center, 2)).id == second.id
        with pytest.raises(ValueError, match="different selection"):
            controller.request_intended_activity(**{**selection(center, 2), "instruction": "different"})
        assert client.patch("/api/pulse", json={"paused": True}).status_code == 200
        assert controller.request_intended_activity(**selection(center, 2)).id == second.id
        with pytest.raises(TickError, match="paused"):
            controller.request_intended_activity(**selection(center, 3))
        before = len(calls)
        assert client.post(f"/api/pages/{work}/messages", json={"content": "Use verified measurements rather than assumptions"}).status_code == 202
        eventually(lambda: len(calls), lambda n: n > before)
        _settled(client, work)
        assert usage(client)["consumed"] == 2
        assert runtime.causal_ledger.get_event(second.id).status.value == "queued"
        before = len(calls)

    with TestClient(app(), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert runtime.world_id == world and runtime.continuity_engram_id == subject
        controller = runtime.context_pulse
        assert controller.request_intended_activity(**selection(center, 2)).id == second.id
        assert len(calls) == before
        assert budget(client)["charged"] == 140
        assert client.get("/api/pulse").json()["paused"] is True
        assert client.patch("/api/pulse/weekly-usage", json={"enabled": True, "weeklyLimit": 7}).status_code == 200
        assert client.patch("/api/pulse", json={"paused": False}).status_code == 200
        eventually(lambda: runtime.causal_ledger.get_event(second.id), lambda e: e.status.value == "settled", timeout=15)
        assert original.stat().st_mtime_ns == original_mtime
        assert (tmp_path / "workspace" / "verified-brief.md").read_text() == "Verified measurements only: 42.\n"
        assert usage(client)["consumed"] >= 6
        assert budget(client)["accountedTokens"] == 240
        assert budget(client)["trackedAdmissions"] == 2
        assert client.get(f"/api/pages/{work}").json()["artifacts"]
        home = eventually(lambda: client.get("/api/pages/home").json(),
            lambda v: any(m.get("reportedArtifact") and m.get("sourcePageId") == work
                          for m in v["messages"]))
        report = next(m for m in home["messages"] if m.get("reportedArtifact"))
        assert report["reportedArtifact"]["path"] == "verified-brief.md"
        assert report["sourceMessageId"]
        artifact = next(a for a in client.get(f"/api/pages/{work}").json()["artifacts"]
                        if a["path"] == "verified-brief.md")
        assert client.get(f"/api/pages/{work}/artifacts/{artifact['actionId']}/download").content == b"Verified measurements only: 42.\n"
        assert usage(client)["consumed"] <= 7
        assert len(calls) >= before + 4
        assert runtime.causal_ledger.get_event(second.id).metadata["activity_selection"]["policy_version"] == 2
        assert all(scope.engram_id == subject for scope, _ in calls)
        assert client.patch("/api/pulse/contexts/" + work, json={"paused": True}).status_code == 200
        with pytest.raises(TickError, match="held"):
            controller.request_intended_activity(**selection(center, 3))
        assert client.patch("/api/pulse/contexts/" + work, json={"paused": False}).status_code == 200
        with pytest.raises(TickError, match="allowance"):
            controller.request_intended_activity(**selection(center, 3))
