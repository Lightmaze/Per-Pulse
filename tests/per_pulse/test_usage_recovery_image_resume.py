"""Resume an explicit usage recovery pass in a cold-migrated World."""
from __future__ import annotations

import hashlib
import json
import os
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from per_pulse.app import create_app
from per_pulse.cli import main
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.adapters import openrouter_usage
from pulse_system.product import image

pytestmark = pytest.mark.skipif(os.name != "posix", reason="cold Image requires POSIX")


@pytest.mark.parametrize("refusal, dangling", [(401, False), (402, True), (429, False), (429, True)])
def test_paused_usage_recovery_can_follow_cold_world(tmp_path, monkeypatch, capsys, refusal, dangling):
    """The cursor survives migration; a failed restore cannot spend or settle it."""
    source = tmp_path / "source"
    identities = iter(["gen-first", "gen-paused", "gen-last"])
    calls, lookups = [], []
    monkeypatch.setenv("P_PULSE_CHAT_ENDPOINT", "https://openrouter.ai/api/v1/chat/completions")
    monkeypatch.setenv("P_PULSE_CHAT_MODEL", "fixture")
    monkeypatch.setenv("P_PULSE_PROVIDER_NAMESPACE", "openrouter")
    monkeypatch.setenv("P_PULSE_CREDENTIAL_ENV", "OR_TEST_KEY")
    monkeypatch.setenv("OR_TEST_KEY", "synthetic-credential")
    monkeypatch.setenv("P_PULSE_API_KEY", "synthetic-credential")

    def chat(request):
        identity = next(identities)
        calls.append(identity)
        events = [
            {"id": identity, "choices": [{"index": 0, "delta": {"content": "Completed original work."}, "finish_reason": None}]},
            {"id": identity, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
            content="".join("data: " + json.dumps(e) + "\n\n" for e in events) + "data: [DONE]\n\n")

    def factory(_scope):
        return ChatHTTPModelAdapter(ChatHTTPConfig(
            "https://openrouter.ai/api/v1/chat/completions", "fixture", provider_namespace="openrouter"),
            transport=httpx.MockTransport(chat))

    def client(home):
        return TestClient(create_app(home, model_factory=factory), base_url="http://localhost")

    with client(source) as c:
        world = c.get("/api/bootstrap").json()["workspaceId"]
        pages = []
        for i in range(3):
            response = c.post("/api/pages", json={"title": f"Original Work {i}", "instruction": "Complete the work."})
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
            assert c.get(f"/api/pages/{page}/execution").json()["usage"]["unreportedRounds"] == 1

    available = False

    def generation(request):
        assert request.method == "GET"
        identity = request.url.params["id"]
        lookups.append(identity)
        if identity == "gen-paused" and not available:
            return httpx.Response(refusal)
        return httpx.Response(200, json={"data": {"id": identity,
            "native_tokens_prompt": 100, "native_tokens_completion": 5, "native_tokens_cached": 80}})

    original = openrouter_usage.OpenRouterUsageReconciler
    monkeypatch.setattr(openrouter_usage, "OpenRouterUsageReconciler",
                        lambda: original(transport=httpx.MockTransport(generation)))

    def recover(home, cursor=None, expected=3):
        command = ["reconcile-usage", "--data-dir", str(home), "--limit", "3"]
        if cursor is not None:
            command += ["--after-round", cursor]
        capsys.readouterr()
        if expected:
            with pytest.raises(SystemExit) as exc:
                main(command)
            assert exc.value.code == expected
        else:
            main(command)
        out = capsys.readouterr()
        return json.loads(out.out) if expected != 2 else out.err

    first = recover(source)
    assert lookups == ["gen-first", "gen-paused"]
    assert first["remaining_unaccounted_rounds"] == 2
    assert len(first["reconciled_round_ids"]) == 1
    assert first["blockers"][0]["reason_code"] == f"provider_usage_lookup_http_{refusal}"
    cursor = first["next_after_round_id"]
    assert cursor == first["reconciled_round_ids"][0]

    archive = tmp_path / "cold.zip"
    assert image.save(source, archive)["model_calls"] == 0
    original_digest = hashlib.sha256((source / "kernel.db").read_bytes()).hexdigest()
    partial = tmp_path / "partial"
    with monkeypatch.context() as patch:
        def stop_before_identity(*_):
            raise image.ImageError("fixture interrupts restore before identity acceptance")
        patch.setattr(image, "_identity", stop_before_identity)
        with pytest.raises(image.ImageError, match="fixture interrupts"):
            image.restore(archive, partial)
    marker = partial / image.INCOMPLETE
    assert marker.exists()
    if dangling:
        marker.unlink()
        marker.symlink_to(partial / "missing-marker-target")
    digest = hashlib.sha256((partial / "kernel.db").read_bytes()).hexdigest()
    available = True
    assert "incomplete image restore" in recover(partial, cursor, expected=2)
    assert lookups == ["gen-first", "gen-paused"]
    assert hashlib.sha256((partial / "kernel.db").read_bytes()).hexdigest() == digest
    assert marker.exists() or marker.is_symlink()

    restored = tmp_path / "restored"
    receipt = image.restore(archive, restored)
    assert receipt["world_id"] == world and receipt["model_calls"] == 0
    available = False
    repeated = recover(restored, cursor)
    assert repeated["next_after_round_id"] == cursor
    assert repeated["remaining_unaccounted_rounds"] == 2
    assert lookups == ["gen-first", "gen-paused", "gen-paused"]
    available = True
    final = recover(restored, cursor, expected=0)
    assert final["complete"] and final["remaining_unaccounted_rounds"] == 0
    assert lookups == ["gen-first", "gen-paused", "gen-paused", "gen-paused", "gen-last"]
    with client(restored) as c:
        assert c.get("/api/bootstrap").json()["workspaceId"] == world
        for i, page in enumerate(pages):
            view = c.get(f"/api/pages/{page}").json()
            assert view["page"]["title"] == f"Original Work {i}"
            assert any(m["role"] == "assistant" for m in view["messages"])
            usage = c.get(f"/api/pages/{page}/execution").json()["usage"]
            assert (usage["inputTokens"], usage["outputTokens"], usage["cachedTokens"], usage["unreportedRounds"]) == (100, 5, 80, 0)
    assert hashlib.sha256((source / "kernel.db").read_bytes()).hexdigest() == original_digest
    assert calls == ["gen-first", "gen-paused", "gen-last"]
