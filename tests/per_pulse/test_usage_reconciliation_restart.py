"""Recover provider usage without replaying a completed Work."""
from __future__ import annotations

import json
import os
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from per_pulse.app import create_app
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.adapters import openrouter_usage
from pulse_system.product.launcher import reconcile_usage


def test_bounded_usage_recovery_skips_permanent_gaps_after_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("P_PULSE_API_KEY", "synthetic-credential")
    identities = iter([None, "gen-recover-one", "gen-recover-two"])
    model_calls = []
    lookups = []

    def chat(request):
        model_calls.append(request.url.path)
        identity = next(identities)
        events = [
            {"choices": [{"index": 0, "delta": {"content": "Completed the work."}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]
        if identity is not None:
            for event in events:
                event["id"] = identity
        body = "".join("data: " + json.dumps(event) + "\n\n" for event in events) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    def factory(_scope):
        return ChatHTTPModelAdapter(
            ChatHTTPConfig("https://openrouter.ai/api/v1/chat/completions", "fixture",
                           credential_env="P_PULSE_API_KEY", provider_namespace="openrouter"),
            transport=httpx.MockTransport(chat),
        )

    def client():
        return TestClient(create_app(tmp_path, model_factory=factory), base_url="http://localhost")

    def usage(c, page_id):
        return c.get(f"/api/pages/{page_id}/execution").json()["usage"]

    with client() as c:
        pages = []
        for i in range(3):
            page = c.post("/api/pages", json={"title": f"Work {i}", "instruction": "Complete the work."}).json()["page"]["id"]
            pages.append(page)
            deadline = time.monotonic() + 15
            while True:
                view = c.get(f"/api/pages/{page}").json()
                if any(m["role"] == "assistant" for m in view["messages"]) and view["page"]["status"] != "working":
                    break
                assert time.monotonic() < deadline
                time.sleep(0.05)
            assert usage(c, page)["unreportedRounds"] == 1
    assert len(model_calls) == 3

    def generation(request):
        assert request.method == "GET"
        assert request.url.host == "openrouter.ai"
        assert request.url.path == "/api/v1/generation"
        identity = request.url.params["id"]
        lookups.append(identity)
        return httpx.Response(200, json={"data": {"id": identity,
            "tokens_prompt": 8000, "tokens_completion": 100,
            "native_tokens_prompt": 16000, "native_tokens_completion": 240,
            "native_tokens_cached": 12000}})

    original = openrouter_usage.OpenRouterUsageReconciler
    monkeypatch.setattr(openrouter_usage, "OpenRouterUsageReconciler",
                        lambda: original(transport=httpx.MockTransport(generation)))
    config = {"endpoint": "https://openrouter.ai/api/v1/chat/completions", "model": "fixture",
              "provider_namespace": "openrouter", "allow_local_http": False, "reasoning_field": None}
    first = reconcile_usage(tmp_path, config, "synthetic-credential", limit=1)
    assert lookups == ["gen-recover-one"]
    assert first["remaining_unaccounted_rounds"] == 2
    assert len(first["reconciled_round_ids"]) == 1
    assert [b["reason_code"] for b in first["blockers"]] == ["provider_response_identity_missing"]
    second = reconcile_usage(tmp_path, config, "synthetic-credential", limit=1)
    assert lookups == ["gen-recover-one", "gen-recover-two"]
    assert second["remaining_unaccounted_rounds"] == 1
    third = reconcile_usage(tmp_path, config, "synthetic-credential", limit=1)
    assert third["remaining_unaccounted_rounds"] == 1
    assert not third["reconciled_round_ids"]
    assert not third["complete"]
    assert lookups == ["gen-recover-one", "gen-recover-two"]

    with client() as c:
        assert usage(c, pages[0])["unreportedRounds"] == 1
        for page in pages[1:]:
            result = usage(c, page)
            assert (result["inputTokens"], result["outputTokens"], result["cachedTokens"], result["unreportedRounds"]) == (16000, 240, 12000, 0)
            assert result["lastTurn"]["cachedTokens"] == 12000
        assert usage(c, "home")["inputTokens"] == 0
    assert len(model_calls) == 3


def test_reconciliation_can_continue_past_provider_failure(tmp_path, monkeypatch, capsys):
    """A failed older lookup must not strand a later completed Work."""
    monkeypatch.setenv("P_PULSE_API_KEY", "synthetic-credential")
    identities = iter(["gen-old-unavailable", "gen-next", "gen-last"])
    calls, lookups = [], []

    def chat(request):
        identity = next(identities)
        calls.append(identity)
        events = [
            {"id": identity, "choices": [{"index": 0, "delta": {"content": "Work complete."}, "finish_reason": None}]},
            {"id": identity, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
            content="".join("data: " + json.dumps(e) + "\n\n" for e in events) + "data: [DONE]\n\n")

    def factory(_scope):
        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://openrouter.ai/api/v1/chat/completions", "fixture", provider_namespace="openrouter"),
            transport=httpx.MockTransport(chat))

    def client():
        return TestClient(create_app(tmp_path, model_factory=factory), base_url="http://localhost")

    with client() as c:
        pages = []
        for i in range(3):
            response = c.post("/api/pages", json={"title": f"Work {i}", "instruction": "Complete the work."})
            assert response.status_code == 201
            page = response.json()["page"]["id"]
            pages.append(page)
            deadline = time.monotonic() + 15
            while True:
                view = c.get(f"/api/pages/{page}").json()
                if view["page"]["status"] != "working" and any(m["role"] == "assistant" for m in view["messages"]):
                    break
                assert time.monotonic() < deadline
                time.sleep(.03)

    def generation(request):
        identity = request.url.params["id"]
        lookups.append(identity)
        if identity == "gen-old-unavailable":
            return httpx.Response(404)
        return httpx.Response(200, json={"data": {"id": identity,
            "native_tokens_prompt": 100, "native_tokens_completion": 5, "native_tokens_cached": 80}})

    original = openrouter_usage.OpenRouterUsageReconciler
    monkeypatch.setattr(openrouter_usage, "OpenRouterUsageReconciler",
                        lambda: original(transport=httpx.MockTransport(generation)))
    config = {"endpoint": "https://openrouter.ai/api/v1/chat/completions", "model": "fixture",
              "provider_namespace": "openrouter", "allow_local_http": False, "reasoning_field": None}
    first = reconcile_usage(tmp_path, config, "synthetic-credential", limit=1)
    assert first["remaining_unaccounted_rounds"] == 3
    assert first["blockers"][0]["reason_code"] == "provider_usage_lookup_http_404"
    repeated = reconcile_usage(tmp_path, config, "synthetic-credential", limit=1)
    assert repeated["remaining_unaccounted_rounds"] == 3
    assert lookups == ["gen-old-unavailable", "gen-old-unavailable"]
    cursor = first["next_after_round_id"]
    assert cursor == first["blockers"][0]["round_id"]
    # Use the same CLI as a user of the installed Per Pulse package, with
    # a named credential variable instead of the default key.
    from per_pulse.cli import main
    monkeypatch.setenv("P_PULSE_CHAT_ENDPOINT", config["endpoint"])
    monkeypatch.setenv("P_PULSE_CHAT_MODEL", config["model"])
    monkeypatch.setenv("P_PULSE_PROVIDER_NAMESPACE", "openrouter")
    monkeypatch.setenv("P_PULSE_CREDENTIAL_ENV", "OR_TEST_KEY")
    monkeypatch.setenv("OR_TEST_KEY", "synthetic-credential")
    monkeypatch.delenv("P_PULSE_API_KEY", raising=False)
    capsys.readouterr()
    command = ["reconcile-usage", "--data-dir", str(tmp_path), "--limit", "1", "--after-round"]
    with pytest.raises(SystemExit) as exit_info:
        main(command + [cursor])
    assert exit_info.value.code == 3
    second = json.loads(capsys.readouterr().out)
    assert second["remaining_unaccounted_rounds"] == 2
    assert second["next_after_round_id"] == second["reconciled_round_ids"][0]
    # The cursor still resolves after its anchor has been accounted for.
    with pytest.raises(SystemExit) as exit_info:
        main(command + [second["next_after_round_id"]])
    assert exit_info.value.code == 3
    third = json.loads(capsys.readouterr().out)
    assert third["remaining_unaccounted_rounds"] == 1
    assert third["next_after_round_id"] is None
    assert not third["complete"]
    assert lookups == ["gen-old-unavailable", "gen-old-unavailable", "gen-next", "gen-last"]
    with pytest.raises(SystemExit) as exit_info:
        main(command + ["not-a-round"])
    assert exit_info.value.code == 2
    assert "usage_reconciliation_cursor_invalid" in capsys.readouterr().err
    assert lookups == ["gen-old-unavailable", "gen-old-unavailable", "gen-next", "gen-last"]
    assert "P_PULSE_API_KEY" not in os.environ
    monkeypatch.setenv("P_PULSE_API_KEY", "synthetic-credential")
    with client() as c:
        assert c.get(f"/api/pages/{pages[0]}/execution").json()["usage"]["unreportedRounds"] == 1
        for page in pages[1:]:
            usage = c.get(f"/api/pages/{page}/execution").json()["usage"]
            assert (usage["inputTokens"], usage["outputTokens"], usage["cachedTokens"], usage["unreportedRounds"]) == (100, 5, 80, 0)
    assert len(calls) == 3
