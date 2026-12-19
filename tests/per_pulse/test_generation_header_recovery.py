"""Recover completed native file work from OpenRouter's generation header.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters import openrouter_usage
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.core import HarnessScope
from pulse_harness.core.provider import ModelRequest
from pulse_system.product.launcher import reconcile_usage

ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"


def _response(delta, finish, headers, identity=None):
    events = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
              {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}]
    if identity is not None:
        for event in events:
            event["id"] = identity
    return httpx.Response(200, headers={"content-type": "text/event-stream", **headers},
        content="".join("data: " + json.dumps(event) + "\n\n" for event in events) + "data: [DONE]\n\n")


def test_header_only_usage_recovery_preserves_completed_work(tmp_path, monkeypatch):
    monkeypatch.setenv("P_PULSE_API_KEY", "synthetic-credential")
    requests, lookups = [], []

    def chat(request):
        assert str(request.url) == ENDPOINT
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            delta = {"tool_calls": [{"index": 0, "id": "fixture-create", "type": "function", "function": {
                "name": "mutate_file", "arguments": json.dumps({"path": "original.md", "expected_digest": None,
                    "content": "# Completed original\n"})}}]}
            return _response(delta, "tool_calls", {"X-Generation-Id": "gen-header-write"})
        if len(requests) == 2:
            return _response({"content": "Original work complete."}, "stop", {"X-Generation-Id": "gen-header-answer"})
        assert len(requests) == 3
        return _response({"content": "Continued without writing again."}, "stop", {"X-Generation-Id": "gen-header-resume"})

    def factory(_scope):
        return ChatHTTPModelAdapter(ChatHTTPConfig(ENDPOINT, "fixture", provider_namespace="openrouter", max_retries=0),
                                    transport=httpx.MockTransport(chat))

    def client():
        return TestClient(create_app(tmp_path, model_factory=factory, pulse=PulseSettings(enabled=False),
            posture=False, allow_workspace_actions=True, auto_apply_edits=True), base_url="http://localhost")

    def settled(c, page, answer):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            view = c.get(f"/api/pages/{page}").json()
            if view["page"]["status"] != "working" and any(m["role"] == "assistant" and answer in m.get("content", "") for m in view["messages"]):
                return
            time.sleep(.03)
        raise AssertionError(view)

    def usage(c, page):
        return c.get(f"/api/pages/{page}/execution").json()["usage"]

    with client() as c:
        response = c.post("/api/pages", json={"title": "Original work", "instruction": "Create the original file."})
        assert response.status_code == 201, response.text
        page = response.json()["page"]["id"]
        settled(c, page, "Original work complete.")
        file = tmp_path / "workspace" / "original.md"
        assert file.read_bytes() == b"# Completed original\n"
        mtime = file.stat().st_mtime_ns
        assert usage(c, page)["unreportedRounds"] == 2
    with client() as c:
        assert len(requests) == 2
        assert c.post(f"/api/pages/{page}/messages", json={"content": "Continue without rewriting the file."}).status_code == 202
        settled(c, page, "Continued without writing again.")
        assert usage(c, page)["unreportedRounds"] == 3
    assert len(requests) == 3
    assert file.stat().st_mtime_ns == mtime

    def generation(request):
        assert request.method == "GET" and request.url.host == "openrouter.ai" and request.url.path == "/api/v1/generation"
        identity = request.url.params["id"]
        lookups.append(identity)
        return httpx.Response(200, json={"data": {"id": identity, "native_tokens_prompt": 120,
            "native_tokens_completion": 8, "native_tokens_cached": 80}})

    original = openrouter_usage.OpenRouterUsageReconciler
    monkeypatch.setattr(openrouter_usage, "OpenRouterUsageReconciler",
                        lambda: original(transport=httpx.MockTransport(generation)))
    config = {"endpoint": ENDPOINT, "model": "fixture", "provider_namespace": "openrouter",
              "allow_local_http": False, "reasoning_field": None}
    report = reconcile_usage(tmp_path, config, "synthetic-credential", limit=10)
    assert report["complete"], report
    assert sorted(lookups) == ["gen-header-answer", "gen-header-resume", "gen-header-write"]
    assert reconcile_usage(tmp_path, config, "synthetic-credential", limit=10)["complete"]
    assert len(lookups) == 3
    with client() as c:
        result = usage(c, page)
        assert (result["inputTokens"], result["outputTokens"], result["cachedTokens"], result["unreportedRounds"]) == (360, 24, 240, 0)
        assert usage(c, "home")["inputTokens"] == 0
    assert len(requests) == 3
    assert file.read_bytes() == b"# Completed original\n" and file.stat().st_mtime_ns == mtime


@pytest.mark.parametrize("namespace,endpoint,header,body_id,expected", [
    ("openrouter", ENDPOINT, "gen-header", None, "gen-header"),
    ("openrouter", ENDPOINT, "gen-header", "gen-body", "gen-body"),
    ("openrouter", ENDPOINT, "invalid identity", None, None),
    ("openrouter", ENDPOINT, "", None, None),
    (None, "https://fixture.invalid/v1/chat/completions", "gen-header", None, None),
])
def test_header_is_only_a_validated_openrouter_fallback(monkeypatch, namespace, endpoint, header, body_id, expected):
    monkeypatch.setenv("P_PULSE_API_KEY", "synthetic-credential")
    adapter = ChatHTTPModelAdapter(ChatHTTPConfig(endpoint, "fixture", provider_namespace=namespace),
        transport=httpx.MockTransport(lambda request: _response({"content": "Reply."}, "stop", {"X-Generation-Id": header}, body_id)))
    request = ModelRequest(scope=HarnessScope("world", "subject", "session", 0, "owner", turn_id="turn"),
                           messages=({"role": "user", "content": "Reply."},), tools=(), cursor=0)
    try:
        assert list(adapter.stream(request))[-1].provider_response_id == expected
    finally:
        adapter.close()
