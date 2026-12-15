"""Recover provider usage without replaying a completed Work."""
from __future__ import annotations

import json
import time

import httpx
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
