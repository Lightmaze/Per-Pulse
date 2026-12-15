"""Generation recovery must not mix counters from different tokenizers."""
from __future__ import annotations

import httpx
import pytest

from pulse_harness.adapters.openrouter_usage import (
    OpenRouterUsageConfig,
    OpenRouterUsageReconciler,
)
from pulse_harness.core.errors import ProviderProtocolError


def _lookup(monkeypatch, counters):
    monkeypatch.setenv("PER_PULSE_GENERATION_TEST_KEY", "synthetic-credential")
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.url.host == "openrouter.ai"
        assert request.url.path == "/api/v1/generation"
        assert request.url.params["id"] == "gen-recovered"
        return httpx.Response(200, json={"data": {"id": "gen-recovered", **counters}})

    with OpenRouterUsageReconciler(
        OpenRouterUsageConfig(credential_env="PER_PULSE_GENERATION_TEST_KEY"),
        transport=httpx.MockTransport(handler),
    ) as reconciler:
        usage = reconciler.lookup("gen-recovered")
    assert len(requests) == 1
    return usage.as_dict()


@pytest.mark.parametrize("normalized_prompt, normalized_completion", [(8000, 100), (20000, 500)])
def test_generation_lookup_keeps_native_cache_and_total_in_the_same_units(
    monkeypatch, normalized_prompt, normalized_completion
):
    assert _lookup(monkeypatch, {
        "tokens_prompt": normalized_prompt,
        "tokens_completion": normalized_completion,
        "native_tokens_prompt": 16000,
        "native_tokens_completion": 240,
        "native_tokens_cached": 12000,
    }) == {
        "input_tokens": 16000, "output_tokens": 240,
        "cached_tokens": 12000, "cache_write_tokens": 0,
    }


@pytest.mark.parametrize("extra", [{}, {"native_tokens_prompt": None, "native_tokens_completion": None,
                                       "native_tokens_cached": None}])
def test_normalized_only_generation_without_native_cache_remains_supported(monkeypatch, extra):
    assert _lookup(monkeypatch, {"tokens_prompt": 20, "tokens_completion": 5, **extra}) == {
        "input_tokens": 20, "output_tokens": 5, "cached_tokens": 0, "cache_write_tokens": 0,
    }


def test_zero_native_counters_are_not_replaced_by_normalized_counts(monkeypatch):
    assert _lookup(monkeypatch, {
        "tokens_prompt": 20, "tokens_completion": 5,
        "native_tokens_prompt": 0, "native_tokens_completion": 0, "native_tokens_cached": 0,
    }) == {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "cache_write_tokens": 0}


@pytest.mark.parametrize("extra", [
    {"native_tokens_cached": 1},
    {"native_tokens_prompt": 50},
    {"native_tokens_completion": 5},
    {"native_tokens_prompt": 20, "native_tokens_completion": True},
    {"native_tokens_prompt": -1, "native_tokens_completion": 5},
    {"native_tokens_prompt": 10, "native_tokens_completion": 5, "native_tokens_cached": 11},
])
def test_incomplete_or_invalid_native_measurement_is_not_reconciled(monkeypatch, extra):
    with pytest.raises(ProviderProtocolError) as exc:
        _lookup(monkeypatch, {"tokens_prompt": 20, "tokens_completion": 5, **extra})
    assert exc.value.code == "provider_usage_lookup_invalid"
