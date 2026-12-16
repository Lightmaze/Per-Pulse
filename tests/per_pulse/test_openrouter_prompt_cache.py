"""Opt-in OpenRouter Claude caching on the native Work continuation path.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
The transport and usage counters are explicit synthetic fixtures, never a live
provider or a measurement of cache savings.
"""
from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters import chat_http
from pulse_harness.core import HarnessScope
from pulse_harness.core.provider import ModelRequest


ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
MODEL = "anthropic/claude-sonnet-4.6"
FLAG = "P_PULSE_OPENROUTER_PROMPT_CACHE"


def _configure(monkeypatch, mode):
    monkeypatch.setenv("P_PULSE_CHAT_ENDPOINT", ENDPOINT)
    monkeypatch.setenv("P_PULSE_CHAT_MODEL", MODEL)
    monkeypatch.setenv("P_PULSE_CHAT_PROFILE", "auto")
    monkeypatch.setenv("P_PULSE_CREDENTIAL_ENV", "PER_PULSE_CACHE_FIXTURE_KEY")
    monkeypatch.setenv("PER_PULSE_CACHE_FIXTURE_KEY", "synthetic-credential")
    monkeypatch.setenv("P_PULSE_PROVIDER_NAMESPACE", "openrouter")
    monkeypatch.setenv("P_PULSE_CHAT_RETRIES", "0")
    monkeypatch.setenv(FLAG, mode)


def _settled(client, page_id, answer):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        view = client.get(f"/api/pages/{page_id}").json()
        if view["page"]["status"] != "working" and any(
                row["role"] == "assistant" and answer in row.get("content", "")
                for row in view["messages"]):
            return view
        time.sleep(.03)
    raise AssertionError(f"Native Work did not settle: {view}")


@pytest.mark.parametrize("mode", ["0", "1"])
def test_operator_cache_setting_survives_work_restart_without_replaying_effect(tmp_path, monkeypatch, mode):
    _configure(monkeypatch, mode)
    requests = []
    real_adapter = chat_http.ChatHTTPModelAdapter

    def handler(request):
        assert request.url == httpx.URL(ENDPOINT)
        body = json.loads(request.content)
        requests.append(body)
        messages = body["messages"]
        boundary = max(i for i, row in enumerate(messages) if row["role"] == "user")
        current = messages[boundary:]
        tool_results = [row for row in current if row["role"] == "tool"]
        if "CREATE_CACHE_ARTIFACT" in messages[boundary]["content"] and not tool_results:
            delta = {"tool_calls": [{"index": 0, "id": "fixture-cache-write", "type": "function",
                     "function": {"name": "mutate_file", "arguments": json.dumps({
                         "path": "retained.md", "expected_digest": None, "content": "# Original work\n"})}}]}
            finish = "tool_calls"
        else:
            delta = {"content": "Initial work complete." if tool_results else "Continued after restart."}
            finish = "stop"
        # These counters exercise storage and presentation, not cache economics.
        hit = 80 if mode == "1" and len(requests) > 1 else 0
        written = 100 if mode == "1" and len(requests) == 1 else 0
        usage = {"prompt_tokens": 120, "completion_tokens": 8, "total_tokens": 128,
                 "prompt_tokens_details": {"cached_tokens": hit, "cache_write_tokens": written}}
        frames = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                  {"choices": [], "usage": usage}]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
            content="".join("data: " + json.dumps(frame) + "\n\n" for frame in frames) + "data: [DONE]\n\n")

    monkeypatch.setattr(chat_http, "ChatHTTPModelAdapter", lambda config: real_adapter(
        config, transport=httpx.MockTransport(handler)))

    def app():
        return create_app(tmp_path, model_factory=chat_http.model_factory_from_env(),
                          pulse=PulseSettings(enabled=False), posture=False,
                          allow_workspace_actions=True, auto_apply_edits=True)

    with TestClient(app(), base_url="http://localhost") as client:
        response = client.post("/api/pages", json={"title": "Cache fixture Work", "instruction": "CREATE_CACHE_ARTIFACT"})
        assert response.status_code == 201, response.text
        work = response.json()["page"]["id"]
        _settled(client, work, "Initial work complete.")
        artifact = tmp_path / "workspace" / "retained.md"
        assert artifact.read_text() == "# Original work\n"
        mtime = artifact.stat().st_mtime_ns
        assert len(requests) == 2
    with TestClient(app(), base_url="http://localhost") as client:
        assert len(requests) == 2
        response = client.post(f"/api/pages/{work}/messages", json={"content": "Continue this Work without rewriting its original file."})
        assert response.status_code == 202, response.text
        _settled(client, work, "Continued after restart.")
        assert artifact.read_text() == "# Original work\n"
        assert artifact.stat().st_mtime_ns == mtime
        assert len(requests) == 3
        usage = client.get(f"/api/pages/{work}/execution").json()["usage"]
        assert (usage["inputTokens"], usage["outputTokens"], usage["cachedTokens"], usage["cacheWriteTokens"], usage["unreportedRounds"]) == (
            360, 24, 160 if mode == "1" else 0, 100 if mode == "1" else 0, 0)
        assert len({body["session_id"] for body in requests}) == 1
        if mode == "1":
            assert all(body.get("cache_control") == {"type": "ephemeral"} for body in requests)
        else:
            assert all("cache_control" not in body for body in requests)


@pytest.mark.parametrize("endpoint,model,profile", [
    ("https://api.anthropic.com/v1/chat/completions", MODEL, "auto"),
    ("https://proxy.invalid/v1/chat/completions", MODEL, "openrouter"),
    (ENDPOINT, "openai/gpt-5", "auto"),
    (ENDPOINT, "openrouter/auto", "auto"),
    (ENDPOINT, MODEL, "compatible"),
])
def test_cache_opt_in_refuses_unsupported_destinations_and_models(monkeypatch, endpoint, model, profile):
    _configure(monkeypatch, "1")
    monkeypatch.setenv("P_PULSE_PROVIDER_NAMESPACE", "")
    monkeypatch.setenv("P_PULSE_CHAT_ENDPOINT", endpoint)
    monkeypatch.setenv("P_PULSE_CHAT_MODEL", model)
    monkeypatch.setenv("P_PULSE_CHAT_PROFILE", profile)
    with pytest.raises(ValueError, match="OpenRouter Claude"):
        chat_http.model_factory_from_env()


def test_cache_setting_default_preserves_wire_and_invalid_value_is_visible(monkeypatch):
    _configure(monkeypatch, "0")
    monkeypatch.delenv(FLAG)
    scope = HarnessScope("world", "subject", "session", 0, "owner", turn_id="turn")
    adapter = chat_http.model_factory_from_env()(scope)
    try:
        request = ModelRequest(scope=scope, messages=({"role": "user", "content": "Continue."},), tools=(), cursor=0)
        assert "cache_control" not in adapter.request_body(request)
    finally:
        adapter.close()
    monkeypatch.setenv(FLAG, "true")
    with pytest.raises(ValueError, match=FLAG):
        chat_http.model_factory_from_env()
