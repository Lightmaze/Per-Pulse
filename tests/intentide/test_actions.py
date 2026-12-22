"""Real local artifacts and bounded asynchronous external actions."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import socket
import threading

import httpx
import pytest

from intentide.actions import ActionExecutor, DEFAULT_LIST_LIMIT, MAX_FETCH_BYTES, MAX_LIST_CHARS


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


def test_listing_empty_directory_and_exhausted_cursor_have_no_next_page(tmp_path):
    executor = ActionExecutor(tmp_path)
    assert run(executor.execute("list_files", {})) == {"path": ".", "entries": [], "next_after": None}
    (tmp_path / "only.txt").write_text("one")
    assert run(executor.execute("list_files", {"after": "only.txt"})) == {
        "path": ".", "entries": [], "next_after": None,
    }


def test_listing_traverses_every_complete_name_with_bounded_pages(tmp_path):
    executor = ActionExecutor(tmp_path / "materials")
    names = [f"{index:03d}-" + "chapter-" * 10 + '雪"\\\n.md' for index in range(105)]
    names += ["pulse-ideas.md", "runtime-guide.md"]
    for name in names:
        (executor.root / name).write_text("data")
    (executor.root / "nested").mkdir()
    (executor.root / "nested" / "inside.txt").write_text("inside")
    (executor.root / "link").symlink_to(tmp_path / "outside-private-file")
    expected = sorted([*names, "nested", "link"])
    cursor, collected, pages = None, [], 0
    while True:
        page = run(executor.execute("list_files", {"after": cursor}))
        pages += 1
        assert page["path"] == "."
        assert 1 <= len(page["entries"]) <= DEFAULT_LIST_LIMIT
        assert len(json.dumps(page, ensure_ascii=False)) <= MAX_LIST_CHARS
        assert all(entry["path"] == entry["name"] for entry in page["entries"])
        collected.extend(page["entries"])
        if page["next_after"] is None:
            break
        assert page["next_after"] == page["entries"][-1]["name"]
        assert cursor is None or page["next_after"] > cursor
        cursor = page["next_after"]
    assert pages > 5  # The character budget reduces pages below the count limit.
    assert [entry["name"] for entry in collected] == expected
    assert len({entry["name"] for entry in collected}) == len(expected)
    by_name = {entry["name"]: entry for entry in collected}
    assert by_name["link"]["kind"] == "symlink"
    assert by_name["link"]["bytes"] is None
    assert by_name["nested"]["kind"] == "directory"
    assert all(by_name[name]["bytes"] == 4 for name in names)
    nested = run(executor.execute("list_files", {"path": "./nested"}))
    assert nested["path"] == "nested"
    assert nested["entries"] == [{"name": "inside.txt", "path": "nested/inside.txt", "kind": "file", "bytes": 6}]


def test_listing_cursor_survives_deletions_and_interleaved_insertions(tmp_path, monkeypatch):
    executor = ActionExecutor(tmp_path)
    for name in ("a.md", "b.md", "d.md", "f.md"):
        (tmp_path / name).write_text(name)
    original_lstat = Path.lstat
    disappearing = tmp_path / "d.md"
    removed = False

    def lstat(path, *args, **kwargs):
        nonlocal removed
        if path == disappearing and not removed:
            removed = True
            path.unlink()
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lstat)
    first = run(executor.execute("list_files", {"limit": 2}))
    assert [entry["name"] for entry in first["entries"]] == ["a.md", "b.md"]
    assert removed and first["next_after"] == "b.md"
    (tmp_path / "b.md").unlink()  # The anchor need not keep existing.
    (tmp_path / "aa.md").write_text("Inserted before the cursor")
    (tmp_path / "c.md").write_text("Inserted after the cursor")
    second = run(executor.execute("list_files", {"after": first["next_after"], "limit": 2}))
    assert [entry["name"] for entry in second["entries"]] == ["c.md", "f.md"]
    assert second["next_after"] is None
    refreshed = run(executor.execute("list_files", {}))
    assert [entry["name"] for entry in refreshed["entries"]] == ["a.md", "aa.md", "c.md", "f.md"]


def test_single_oversized_path_is_complete_and_still_advances(tmp_path):
    executor = ActionExecutor(tmp_path)
    directory = tmp_path
    for index in range(22):
        directory = directory / (f"level-{index:02d}-" + "x" * 90)
        directory.mkdir()
    names = [prefix + "y" * 180 + ".txt" for prefix in ("a-", "b-")]
    for name in names:
        (directory / name).write_text("kept")
    path = directory.relative_to(tmp_path).as_posix()
    first = run(executor.execute("list_files", {"path": path}))
    assert first["oversized_entry"] is True
    assert "full name and path" in first["note"]
    assert len(json.dumps(first, ensure_ascii=False)) > MAX_LIST_CHARS
    assert first["entries"] == [{"name": names[0], "path": path + "/" + names[0], "kind": "file", "bytes": 4}]
    assert first["next_after"] == names[0]
    second = run(executor.execute("list_files", {"path": path, "after": first["next_after"]}))
    assert second["oversized_entry"] is True
    assert second["entries"][0]["path"] == path + "/" + names[1]
    assert second["next_after"] is None


def test_short_name_page_over_64_entries_reaches_model_context_intact(tmp_path):
    from intentide.runtime import Runtime
    from intentide.store import Store

    executor = ActionExecutor(tmp_path)
    for index in range(100):
        (tmp_path / f"{index:02d}").touch()
    page = run(executor.execute("list_files", {"limit": 200}))
    assert len(page["entries"]) > 64
    assert len(json.dumps(page, ensure_ascii=False)) <= MAX_LIST_CHARS
    store = Store(":memory:")
    try:
        store.commit(store.load(), actions=[{"id": "listing", "name": "list_files", "arguments": {"limit": 200}}])
        store.transition_action("listing", "running")
        store.transition_action("listing", "succeeded", page)
        observation = Runtime._context_event(store.recent_events(limit=1)[0])
        assert "json_excerpt" not in observation
        assert observation["data"]["result"] == page
        remaining = run(executor.execute("list_files", {"limit": 200, "after": page["next_after"]}))
        assert [entry["name"] for entry in page["entries"] + remaining["entries"]] == [f"{index:02d}" for index in range(100)]
    finally:
        store.close()


@pytest.mark.parametrize("arguments", [{"limit": 0}, {"limit": 201}, {"limit": True},
                                        {"after": True}, {"after": "nested/file"}, {"after": "bad\x00name"}])
def test_invalid_listing_cursor_and_limit_fail_explicitly(tmp_path, arguments):
    with pytest.raises(ValueError):
        run(ActionExecutor(tmp_path).execute("list_files", arguments))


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


@pytest.mark.asyncio
async def test_submitted_write_retains_its_lane_after_repeated_cancellation(tmp_path, monkeypatch):
    executor = ActionExecutor(tmp_path)
    (tmp_path / "notes").mkdir()
    (tmp_path / "alias").symlink_to(tmp_path / "notes", target_is_directory=True)
    at_replace, release = threading.Event(), threading.Event()
    replaced = []
    real_replace = os.replace

    def blocked_replace(source, destination):
        content = Path(source).read_text()
        if content == "Earlier write":
            at_replace.set()
            if not release.wait(5):
                raise TimeoutError("The test did not release the physical write")
        real_replace(source, destination)
        replaced.append(content)

    monkeypatch.setattr("intentide.actions.os.replace", blocked_replace)
    earlier = asyncio.create_task(executor.execute("write_file", {
        "path": "notes/./artifact.txt", "content": "Earlier write"}))
    later = None
    try:
        assert await asyncio.to_thread(at_replace.wait, 2)
        earlier.cancel()
        await asyncio.sleep(0)
        earlier.cancel()
        await asyncio.sleep(0)
        assert not earlier.done()
        later = asyncio.create_task(executor.execute("write_file", {
            "path": "alias/artifact.txt", "content": "Later write"}))
        # A different target remains usable while the first target is blocked.
        other = await asyncio.wait_for(executor.execute("write_file", {
            "path": "independent.txt", "content": "Independent write"}), 2)
        assert Path(other["path"]).read_text() == "Independent write"
        assert not later.done()
        assert replaced == ["Independent write"]
        release.set()
        first_receipt, last_receipt = await asyncio.wait_for(asyncio.gather(earlier, later), 2)
        assert first_receipt["sha256"] == hashlib.sha256(b"Earlier write").hexdigest()
        assert last_receipt["sha256"] == hashlib.sha256(b"Later write").hexdigest()
        assert Path(last_receipt["path"]).read_text() == "Later write"
        assert replaced == ["Independent write", "Earlier write", "Later write"]
        assert not executor._write_lanes
    finally:
        release.set()
        await asyncio.gather(earlier, *([later] if later else []), return_exceptions=True)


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
