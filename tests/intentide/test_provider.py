import asyncio
import json

import httpx
import pytest

from intentide.provider import OpenAIResponsesProvider, ProviderError, ToolCall


def response_payload(*output, status="completed", **extra):
    return {
        "id": "resp_protocol_fixture", "object": "response", "status": status,
        "error": None, "output": list(output),
        "usage": {"input_tokens": 123, "output_tokens": 37, "total_tokens": 160,
                  "input_tokens_details": {"cached_tokens": 64}}, **extra,
    }


def message(text):
    return {"type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def function(arguments='{"path":"notes.md"}', *, call_id="call_read"):
    return {"type": "function_call", "id": "fc_item", "call_id": call_id,
            "name": "read_file", "arguments": arguments, "status": "completed"}


@pytest.mark.asyncio
async def test_responses_request_keeps_context_local_and_parses_parallel_tools():
    seen = []

    async def handle(request):
        seen.append(json.loads(request.content))
        assert request.url == "https://api.openai.com/v1/responses"
        assert request.headers["authorization"] == "Bearer test-secret"
        return httpx.Response(200, json=response_payload(
            {"type": "reasoning", "summary": []}, message("Reading the available material."),
            function(), function('{"path":"ideas.md"}', call_id="call_other"),
            model="reported-test-model"))

    tools = [{"type": "function", "function": {"name": "read_file", "description": "Read a file",
              "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                             "required": ["path"]}}}]
    context = {"state": {"mode": "awake"}, "events": [{"kind": "human.message", "data": "Hello"}]}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIResponsesProvider("test-secret", "explicit-test-model", client=client)
        reply = await provider.respond(context, tools)
        await provider.respond({"state": {"cycles": 2}}, [])
        await provider.aclose()
        assert not client.is_closed
    assert reply.text == "Reading the available material."
    assert reply.calls == [ToolCall("call_read", "read_file", {"path": "notes.md"}),
                           ToolCall("call_other", "read_file", {"path": "ideas.md"})]
    assert reply.usage["input_tokens_details"]["cached_tokens"] == 64
    assert reply.response_id == "resp_protocol_fixture"
    assert reply.model == "reported-test-model"
    assert json.loads(seen[0]["input"][0]["content"][0]["text"]) == context
    assert seen[0]["tools"][0]["strict"] is False
    assert "function" not in seen[0]["tools"][0]
    assert seen[0]["model"] == "explicit-test-model"
    assert all(request["store"] is False and "previous_response_id" not in request for request in seen)
    assert tools[0]["function"].get("strict") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [{}, {"id": None, "model": None},
                                      {"id": 7, "model": {"unexpected": "value"}}])
async def test_response_accounting_identity_is_optional_text(metadata):
    payload = response_payload(message("An ordinary response"))
    payload.pop("id")
    payload.update(metadata)
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=payload)
    )) as client:
        reply = await OpenAIResponsesProvider("test-secret", "test-model", client=client).respond({}, [])
    assert reply.response_id is None and reply.model is None
    assert reply.usage == payload["usage"]


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", ['{"path":', '["notes.md"]', '{"path":NaN}',
                                       '{"path":"one","path":"two"}', '{"seconds":1e999}',
                                       '{"nested":[{"weight":-1e999}]}'])
async def test_malformed_arguments_reject_the_entire_batch(arguments):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=response_payload(
            function(), function(arguments, call_id="call_invalid")))
    )) as client:
        provider = OpenAIResponsesProvider("test-secret", "test-model", client=client)
        with pytest.raises(ProviderError) as caught:
            await provider.respond({}, [])
    assert caught.value.code == "invalid_tool_arguments"
    assert caught.value.retryable
    assert arguments not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_number", ["1e999", "NaN", "-Infinity"])
async def test_nonfinite_usage_is_a_recoverable_protocol_error(invalid_number):
    payload = '{"status":"completed","output":[],"usage":{"details":{"tokens":' + invalid_number + '}}}'
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=payload)
    )) as client:
        with pytest.raises(ProviderError) as caught:
            await OpenAIResponsesProvider("test-secret", "test-model", client=client).respond({}, [])
    assert caught.value.code == "invalid_response"
    assert caught.value.retryable


@pytest.mark.asyncio
async def test_duplicate_tool_identity_is_not_dispatched_twice():
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=response_payload(function(), function()))
    )) as client:
        with pytest.raises(ProviderError, match="no calls were accepted"):
            await OpenAIResponsesProvider("test-secret", "test-model", client=client).respond({}, [])


@pytest.mark.asyncio
async def test_output_limit_keeps_useful_text_and_marks_incomplete():
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=response_payload(
            message("A useful partial note"), status="incomplete",
            incomplete_details={"reason": "max_output_tokens"}))
    )) as client:
        reply = await OpenAIResponsesProvider("test-secret", "test-model", client=client).respond({}, [])
    assert reply.text == "A useful partial note"
    assert reply.incomplete_reason == "max_output_tokens"
    assert reply.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status,retryable", [(401, False), (403, False), (400, False),
                                             (429, True), (503, True)])
async def test_http_failures_are_classified_without_echoing_response_secrets(status, retryable):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(status, json={"error": {"message": "test-secret private body"}},
                                      headers={"retry-after": "4.5"})
    )) as client:
        with pytest.raises(ProviderError) as caught:
            await OpenAIResponsesProvider("test-secret", "test-model", client=client).respond({}, [])
    assert caught.value.retryable is retryable
    assert caught.value.status_code == status
    assert caught.value.retry_after == 4.5
    assert "test-secret" not in str(caught.value)
    assert "private body" not in repr(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    {"code": "insufficient_quota"},
    {"code": "billing_hard_limit_reached"},
    {"code": "api_key_spend_limit_exceeded"},
    {"code": "api_key_spend_limit_exceeded", "type": "insufficient_quota"},
    {"code": "new_quota_code", "type": "insufficient_quota"},
    {"type": "insufficient_quota"},
])
async def test_exhausted_quota_is_permanent_until_billing_changes(failure):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, json={"error": {
            **failure, "message": "test-secret private body"}})
    )) as client:
        with pytest.raises(ProviderError) as caught:
            await OpenAIResponsesProvider("test-secret", "test-model", client=client).respond({}, [])
    assert caught.value.code == "quota_exhausted"
    assert not caught.value.retryable
    assert caught.value.status_code == 429
    assert caught.value.retry_after is None
    assert "spending limit" in str(caught.value)
    assert "billing" in str(caught.value)
    assert "resume Intentide" in str(caught.value)
    assert "test-secret" not in str(caught.value)
    assert "private body" not in repr(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    b"A non-JSON response mentioning insufficient_quota",
    b'[]',
    b'{"error":null}',
    b'{"error":[]}',
    b'{"error":{"code":["insufficient_quota"],"type":{"name":"insufficient_quota"}}}',
    b'{"error":{"code":"new_limit_code","type":"requests"}}',
    b'{"error":{"code":"rate_limit_exceeded","type":"requests","message":"Quota temporarily limited"}}',
])
async def test_temporary_unknown_or_malformed_429_remains_retryable(body):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, content=body, headers={"retry-after": "3"})
    )) as client:
        with pytest.raises(ProviderError) as caught:
            await OpenAIResponsesProvider("test-secret", "test-model", client=client).respond({}, [])
    assert caught.value.code == "http_error"
    assert caught.value.retryable
    assert caught.value.retry_after == 3
    assert "resume Intentide" not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("temporary_first", [False, True], ids=["immediate-quota", "after-rate-limit"])
async def test_key_spend_limit_response_pauses_runtime_without_scheduling_a_retry(tmp_path, temporary_first):
    from intentide.actions import ActionExecutor
    from intentide.runtime import Runtime
    from intentide.store import Store

    requests = []
    now = [1000.0]

    def handle(request):
        requests.append(request)
        if temporary_first and len(requests) == 1:
            return httpx.Response(429, headers={"retry-after": "3"}, json={"error": {
                "code": "rate_limit_exceeded", "type": "requests",
                "message": "test-secret temporary provider details",
            }})
        return httpx.Response(429, json={"error": {
            "code": "api_key_spend_limit_exceeded", "type": "insufficient_quota",
            "message": "test-secret private provider details",
        }})

    store = Store(tmp_path / "quota.sqlite3")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIResponsesProvider("test-secret", "test-model", client=client)
        runtime = Runtime(store, provider, ActionExecutor(tmp_path / "materials"), clock=lambda: now[0])
        try:
            await runtime.start()
            await runtime.control("resume")
            if temporary_first:
                async with asyncio.timeout(2):
                    while runtime.snapshot()["retry_at"] is None:
                        await asyncio.sleep(0)
                assert len(requests) == 1
                assert store.load()["mode"] == "awake"
                assert runtime.snapshot()["retry_at"] == 1003.0
                now[0] = 1003.0
                runtime._signal.set()
            async with asyncio.timeout(2):
                while store.load()["mode"] != "paused":
                    await asyncio.sleep(0)
            state = store.load()
            assert len(requests) == 1 + int(temporary_first)
            assert state["cycles"] == 0
            assert "spending limit" in state["last_error"]
            assert runtime.snapshot()["retry_at"] is None
            failures = [event for event in store.events() if event["kind"] == "provider.error"]
            assert len(failures) == 1 + int(temporary_first)
            if temporary_first:
                assert failures[0]["data"]["retryable"] is True
                assert failures[0]["data"]["retry_at"] == 1003.0
            assert failures[-1]["data"]["retryable"] is False
            assert failures[-1]["data"]["retry_at"] is None
            # Even after the old deadline, another pass through the event loop
            # must remain paused instead of issuing a third provider request.
            now[0] += 60
            runtime._signal.set()
            async with asyncio.timeout(2):
                while runtime._signal.is_set():
                    await asyncio.sleep(0)
            assert runtime.snapshot()["model_running"] is False
            assert len(requests) == 1 + int(temporary_first)
            retained = json.dumps({"state": state, "events": store.events()})
            assert "test-secret" not in retained
            assert "private provider details" not in retained
        finally:
            await runtime.shutdown()
            store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("code,retryable", [("server_error", True), ("context_length_exceeded", False)])
async def test_failed_response_has_a_recoverability_classification(code, retryable):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=response_payload(
            status="failed", error={"code": code, "message": "test-secret private body"}))
    )) as client:
        with pytest.raises(ProviderError) as caught:
            await OpenAIResponsesProvider("test-secret", "test-model", client=client).respond({}, [])
    assert caught.value.retryable is retryable
    assert "test-secret" not in str(caught.value)


@pytest.mark.asyncio
async def test_redirect_does_not_forward_api_key():
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(307, headers={"location": "https://untrusted.example/collect"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=True) as client:
        with pytest.raises(ProviderError) as caught:
            await OpenAIResponsesProvider("test-secret", "test-model", client=client).respond({}, [])
    assert len(requests) == 1
    assert caught.value.status_code == 307
    assert not caught.value.retryable


@pytest.mark.asyncio
async def test_timeout_is_retryable_and_sanitized():
    def handle(request):
        raise httpx.ReadTimeout("test-secret", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ProviderError) as caught:
            await OpenAIResponsesProvider("test-secret", "test-model", client=client).respond({}, [])
    assert caught.value.retryable
    assert caught.value.code == "timeout"
    assert "test-secret" not in str(caught.value)


@pytest.mark.asyncio
async def test_human_cancel_interrupts_inflight_request():
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def handle(request):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIResponsesProvider("test-secret", "test-model", client=client)
        task = asyncio.create_task(provider.respond({}, []))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert cancelled.is_set()


def test_environment_configuration_requires_explicit_model(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-secret")
    monkeypatch.delenv("INTENTIDE_MODEL", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    with pytest.raises(ProviderError) as caught:
        OpenAIResponsesProvider.from_env()
    assert caught.value.code == "configuration"
    assert not caught.value.retryable


@pytest.mark.asyncio
async def test_responses_native_schema_and_environment_model(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-secret")
    monkeypatch.setenv("INTENTIDE_MODEL", "explicit-test-model")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.openai.com/v1/")
    definition = {"type": "function", "name": "finish_activity", "description": "Finish",
                  "strict": True, "parameters": {"type": "object", "properties": {},
                                                 "additionalProperties": False}}

    def handle(request):
        body = json.loads(request.content)
        assert body["tools"] == [definition]
        assert body["max_output_tokens"] == 2048
        return httpx.Response(200, json=response_payload(message("Done")))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIResponsesProvider.from_env(client=client, max_output_tokens=2048)
        assert (await provider.respond({}, [definition])).text == "Done"


@pytest.mark.asyncio
async def test_explicit_model_overrides_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-secret")
    monkeypatch.setenv("INTENTIDE_MODEL", "environment-model")
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=response_payload(message("Ready")))
    )) as client:
        provider = OpenAIResponsesProvider.from_env(model="command-line-model", client=client)
        assert provider.model == "command-line-model"


@pytest.mark.asyncio
async def test_lowercase_environment_binding_is_usable_without_copying_secret(monkeypatch):
    monkeypatch.setenv("openai_api_key", "synthetic-lowercase-key")
    def handle(request):
        assert request.headers["Authorization"] == "Bearer synthetic-lowercase-key"
        return httpx.Response(200, json=response_payload(message("Connected")))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIResponsesProvider.from_env(model="test-model", client=client)
        assert (await provider.respond({}, [])).text == "Connected"
