"""Real local artifacts and bounded asynchronous external actions."""
import asyncio
import hashlib
from pathlib import Path
import socket

import httpx
import pytest

from intentide.actions import ActionExecutor, MAX_FETCH_BYTES


def run(coroutine):
    return asyncio.run(coroutine)


@pytest.fixture(autouse=True)
def isolated_proxy_environment(monkeypatch):
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                "http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(key, raising=False)


def test_files_return_real_receipts_and_character_offsets(tmp_path):
    executor = ActionExecutor(tmp_path / "alice")
    content = "A\N{SNOWMAN}B\r\nC"
    receipt = run(executor.execute("write_file", {"path": "notes/story.txt", "content": content}))
    target = executor.root / "notes/story.txt"
    assert receipt == {"path": str(target), "bytes": len(content.encode()),
                       "sha256": hashlib.sha256(content.encode()).hexdigest()}
    assert target.read_bytes() == content.encode()
    first = run(executor.execute("read_file", {"path": "notes/story.txt", "offset": 1, "limit": 2}))
    assert first["text"] == "\N{SNOWMAN}B"
    assert first["truncated"] and first["next_offset"] == 3
    rest = run(executor.execute("read_file", {"path": "notes/story.txt", "offset": first["next_offset"]}))
    assert rest["text"] == "\r\nC" and not rest["truncated"]
    assert run(executor.execute("list_files", {}))["entries"] == [
        {"name": "notes", "path": "notes", "kind": "directory", "bytes": None}]
    run(executor.execute("write_file", {"path": "notes/story.txt", "content": "Updated"}))
    assert target.read_text() == "Updated"
    assert [item.name for item in target.parent.iterdir()] == ["story.txt"]


@pytest.mark.parametrize("action,arguments", [
    ("read_file", {"path": "../bob/secret.txt"}),
    ("write_file", {"path": "../bob/secret.txt", "content": "changed"}),
    ("list_files", {"path": ".."}),
    ("read_file", {"path": "escape/secret.txt"}),
    ("write_file", {"path": "escape/new.txt", "content": "changed"}),
    ("list_files", {"path": "escape"}),
])
def test_other_user_paths_and_symlinks_are_rejected(tmp_path, action, arguments):
    outside = tmp_path / "bob"
    outside.mkdir()
    (outside / "secret.txt").write_text("Private")
    executor = ActionExecutor(tmp_path / "alice")
    (executor.root / "escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="workspace"):
        run(executor.execute(action, arguments))
    assert (outside / "secret.txt").read_text() == "Private"
    assert not (outside / "new.txt").exists()
    assert run(executor.execute("list_files", {}))["entries"][0]["kind"] == "symlink"


def test_absolute_paths_are_rejected_even_when_the_file_exists(tmp_path):
    target = tmp_path / "secret.txt"
    target.write_text("Private")
    with pytest.raises(ValueError, match="workspace"):
        run(ActionExecutor(tmp_path / "alice").execute("read_file", {"path": str(target)}))


def test_failed_atomic_replace_preserves_existing_file_and_cleans_temporary(tmp_path, monkeypatch):
    executor = ActionExecutor(tmp_path)
    (tmp_path / "artifact.txt").write_text("Original")

    def fail_replace(source, destination):
        assert Path(source).read_text() == "Replacement"
        assert Path(destination).read_text() == "Original"
        raise OSError("Disk replacement failed")

    monkeypatch.setattr("intentide.actions.os.replace", fail_replace)
    with pytest.raises(OSError, match="replacement"):
        run(executor.execute("write_file", {"path": "artifact.txt", "content": "Replacement"}))
    assert (tmp_path / "artifact.txt").read_text() == "Original"
    assert sorted(item.name for item in tmp_path.iterdir()) == ["artifact.txt"]


def test_pending_alarm_does_not_block_other_actions_and_can_be_cancelled(tmp_path):
    async def scenario():
        executor = ActionExecutor(tmp_path)
        slow = asyncio.create_task(executor.execute("alarm", {"seconds": 60, "label": "Later"}))
        fast = asyncio.create_task(executor.execute("alarm", {"seconds": 0, "label": "Now"}))
        try:
            receipt = await asyncio.wait_for(executor.execute("write_file", {
                "path": "while-waiting.txt", "content": "Still active"}), 2)
            assert Path(receipt["path"]).read_text() == "Still active"
            assert (await asyncio.wait_for(fast, 2))["label"] == "Now"
            assert not slow.done()
        finally:
            slow.cancel()
            with pytest.raises(asyncio.CancelledError):
                await slow
    run(scenario())


@pytest.mark.parametrize("seconds", [-1, float("nan"), float("inf"), True, "1"])
def test_invalid_alarm_delays_are_rejected(tmp_path, seconds):
    with pytest.raises(ValueError, match="finite nonnegative"):
        run(ActionExecutor(tmp_path).execute("alarm", {"seconds": seconds, "label": "Invalid"}))


def mock_network(monkeypatch, handler, *, routes=None):
    client_type = httpx.AsyncClient
    requests = []

    async def capture(request):
        requests.append(request)
        return handler(request)

    def client(**kwargs):
        assert kwargs["trust_env"] is True
        assert kwargs["follow_redirects"] is False
        assert isinstance(kwargs["timeout"], httpx.Timeout)
        return client_type(**kwargs)

    def transport(**kwargs):
        assert kwargs["trust_env"] is True
        if routes is not None:
            routes.append(kwargs["proxy"])
        return httpx.MockTransport(capture)

    monkeypatch.setattr("intentide.actions.httpx.AsyncClient", client)
    monkeypatch.setattr("intentide.actions.httpx.AsyncHTTPTransport", transport)
    return requests


async def public_dns(host, port, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def test_fetch_pins_validated_address_and_preserves_host_tls_and_status(tmp_path, monkeypatch):
    requests = mock_network(monkeypatch, lambda request: httpx.Response(
        404, text="Actual missing-page response", headers={"content-type": "text/plain"}))

    async def scenario():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", public_dns)
        return await ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://example.test/page#part"})

    result = run(scenario())
    assert result["url"] == "https://example.test/page"
    assert result["status"] == 404 and result["text"] == "Actual missing-page response"
    assert not result["truncated"]
    assert requests[0].url.host == "93.184.216.34"
    assert requests[0].headers["host"] == "example.test"
    assert requests[0].extensions["sni_hostname"] == "example.test"


@pytest.mark.parametrize("scheme,variables,expected_proxy", [
    ("http", {"HTTP_PROXY": "http://http-proxy.test:8080"}, "http://http-proxy.test:8080"),
    ("https", {"HTTPS_PROXY": "http://https-proxy.test:8080"}, "http://https-proxy.test:8080"),
    ("https", {"ALL_PROXY": "http://all-proxy.test:8080"}, "http://all-proxy.test:8080"),
    ("https", {"HTTPS_PROXY": "http://upper.test:8080", "https_proxy": "http://lower.test:8080"},
     "http://lower.test:8080"),
    ("https", {"HTTPS_PROXY": "http://specific.test:8080", "ALL_PROXY": "http://fallback.test:8080"},
     "http://specific.test:8080"),
])
def test_environment_proxy_receives_original_url(tmp_path, monkeypatch, scheme, variables, expected_proxy):
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    routes = []
    requests = mock_network(monkeypatch, lambda request: httpx.Response(200, text="Proxied"), routes=routes)

    async def scenario():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", public_dns)
        return await ActionExecutor(tmp_path).execute("fetch_url", {"url": f"{scheme}://example.test/page"})

    assert run(scenario())["text"] == "Proxied"
    assert routes == [expected_proxy]
    assert str(requests[0].url) == f"{scheme}://example.test/page"


@pytest.mark.parametrize("exclusions", ["example.test", ".example.test", "*", "other.test,*"])
def test_no_proxy_uses_pinned_direct_connection(tmp_path, monkeypatch, exclusions):
    monkeypatch.setenv("HTTPS_PROXY", "http://configured-proxy.test:8080")
    monkeypatch.setenv("NO_PROXY", exclusions)
    routes = []
    requests = mock_network(monkeypatch, lambda request: httpx.Response(200, text="Direct"), routes=routes)

    async def scenario():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", public_dns)
        return await ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://sub.example.test/page"})

    assert run(scenario())["text"] == "Direct"
    assert routes == [None]
    assert requests[0].url.host == "93.184.216.34"
    assert requests[0].headers["host"] == "sub.example.test"


def test_redirect_reselects_proxy_route_for_new_hostname(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://configured-proxy.test:8080")
    monkeypatch.setenv("NO_PROXY", "direct.test")
    routes = []

    def handler(request):
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://direct.test/final"})
        return httpx.Response(200, text="Final")

    requests = mock_network(monkeypatch, handler, routes=routes)

    async def scenario():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", public_dns)
        return await ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://example.test/start"})

    assert run(scenario())["url"] == "https://direct.test/final"
    assert routes == ["http://configured-proxy.test:8080", None]
    assert [request.url.host for request in requests] == ["example.test", "93.184.216.34"]
    assert requests[1].headers["host"] == "direct.test"


def test_managed_proxy_can_resolve_when_local_dns_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://configured-proxy.test:8080")
    requests = mock_network(monkeypatch, lambda request: httpx.Response(200, text="Proxy resolved it"))

    async def unavailable_dns(host, port, **kwargs):
        raise socket.gaierror("Local resolution is unavailable")

    async def scenario():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", unavailable_dns)
        return await ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://example.test/"})

    assert run(scenario())["text"] == "Proxy resolved it"
    assert requests[0].url.host == "example.test"


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://169.254.169.254/", "http://localhost/",
                                  "http://metadata.google.internal/"])
def test_configured_proxy_never_permits_private_url_targets(tmp_path, monkeypatch, url):
    monkeypatch.setenv("ALL_PROXY", "http://configured-proxy.test:8080")
    requests = mock_network(monkeypatch, lambda request: httpx.Response(200))
    with pytest.raises(ValueError, match="public Internet"):
        run(ActionExecutor(tmp_path).execute("fetch_url", {"url": url}))
    assert requests == []


def test_proxy_failure_does_not_retry_directly(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://configured-proxy.test:8080")
    routes = []

    def denied(request):
        raise httpx.ProxyError("The configured proxy rejected the request")

    requests = mock_network(monkeypatch, denied, routes=routes)
    with pytest.raises(httpx.ProxyError):
        run(ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://93.184.216.34/"}))
    assert len(requests) == 1 and routes == ["http://configured-proxy.test:8080"]


def test_fetch_follows_validated_relative_redirect(tmp_path, monkeypatch):
    def handler(request):
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/final"})
        return httpx.Response(200, text="Final")

    requests = mock_network(monkeypatch, handler)

    async def scenario():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", public_dns)
        return await ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://example.test/start"})

    assert run(scenario())["url"] == "https://example.test/final"
    assert len(requests) == 2


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://10.0.0.1/",
    "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://[fe80::1]/",
    "http://[::ffff:127.0.0.1]/", "http://100.64.0.1/", "http://224.0.0.1/",
    "file:///etc/passwd", "ftp://example.test/file", "https://user:password@example.test/"])
def test_fetch_rejects_non_public_destinations_before_request(tmp_path, monkeypatch, url):
    requests = mock_network(monkeypatch, lambda request: httpx.Response(200))
    with pytest.raises(ValueError):
        run(ActionExecutor(tmp_path).execute("fetch_url", {"url": url}))
    assert requests == []


def test_dns_answer_containing_private_address_is_rejected(tmp_path, monkeypatch):
    requests = mock_network(monkeypatch, lambda request: httpx.Response(200))

    async def mixed_dns(host, port, **kwargs):
        return await public_dns(host, port) + [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    async def scenario():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", mixed_dns)
        with pytest.raises(ValueError, match="public Internet"):
            await ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://example.test/"})

    run(scenario())
    assert requests == []


@pytest.mark.parametrize("location", ["http://169.254.169.254/", "//127.0.0.1/", "file:///etc/passwd"])
def test_redirect_destination_is_checked_before_following(tmp_path, monkeypatch, location):
    requests = mock_network(monkeypatch, lambda request: httpx.Response(302, headers={"location": location}))
    with pytest.raises(ValueError):
        run(ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://93.184.216.34/"}))
    assert len(requests) == 1


def test_fetch_enforces_body_limit(tmp_path, monkeypatch):
    mock_network(monkeypatch, lambda request: httpx.Response(200, content=b"x" * (MAX_FETCH_BYTES + 1)))
    result = run(ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://93.184.216.34/"}))
    assert result["bytes"] == MAX_FETCH_BYTES and result["truncated"]
    assert len(result["text"]) == MAX_FETCH_BYTES


def test_fetch_enforces_redirect_limit(tmp_path, monkeypatch):
    requests = mock_network(monkeypatch, lambda request: httpx.Response(302, headers={"location": "/again"}))
    with pytest.raises(ValueError, match="five redirects"):
        run(ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://93.184.216.34/"}))
    assert len(requests) == 6


def test_http_timeout_is_a_failed_action(tmp_path, monkeypatch):
    def timeout(request):
        raise httpx.ReadTimeout("The server did not respond", request=request)

    mock_network(monkeypatch, timeout)
    with pytest.raises(httpx.ReadTimeout):
        run(ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://93.184.216.34/"}))


def test_total_timeout_also_covers_dns_resolution(tmp_path, monkeypatch):
    requests = mock_network(monkeypatch, lambda request: httpx.Response(200))
    monkeypatch.setattr("intentide.actions.FETCH_TIMEOUT_SECONDS", 0.01)

    async def stalled_dns(host, port, **kwargs):
        await asyncio.sleep(60)

    async def scenario():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", stalled_dns)
        with pytest.raises(TimeoutError):
            await ActionExecutor(tmp_path).execute("fetch_url", {"url": "https://example.test/"})

    run(scenario())
    assert requests == []


def test_function_schemas_are_independent_and_unknown_actions_fail(tmp_path):
    executor = ActionExecutor(tmp_path)
    tools = executor.tool_definitions()
    assert {item["function"]["name"] for item in tools} == {
        "list_files", "read_file", "write_file", "fetch_url", "alarm"}
    assert all(item["type"] == "function" and not item["function"].get("strict") for item in tools)
    tools[0]["function"]["parameters"]["properties"].clear()
    assert executor.tool_definitions()[0]["function"]["parameters"]["properties"]
    with pytest.raises(ValueError, match="Unknown action"):
        run(executor.execute("shell", {}))
