"""Explicit user file imports reuse the native workspace without running AI.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
All file contents and HTTP model choices used here are synthetic fixtures.
"""
from __future__ import annotations

import hashlib
import json
import os
import time

from fastapi.testclient import TestClient
import pytest
import httpx

from per_pulse.app import create_app
from pulse_system.product.files import MAX_FILE_BYTES
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.core.contracts import ActionStatus


def _client(path, **kwargs):
    kwargs.setdefault("model_factory", None)
    return TestClient(create_app(path, **kwargs), base_url="http://localhost")


def _identity(client):
    bootstrap = client.get("/api/bootstrap").json()
    return {"X-Per-Pulse-World": bootstrap["workspaceId"],
            "X-Per-Pulse-Service-Instance": bootstrap["serviceInstanceId"]}


def _upload(client, data=b"An observed source.\n", name="source.md", headers=None):
    return client.post("/api/workspace/files", params={"name": name}, content=data,
                       headers={"Content-Type": "application/octet-stream", **(headers or _identity(client))})


def test_materials_are_native_create_only_files_and_survive_restart(tmp_path):
    with _client(tmp_path) as client:
        identity = _identity(client)
        runtime = client.app.state.pages.runtime
        sessions_before = runtime.kernel_service.store.sessions_for_world(runtime.world_id)
        data = "# Field notes\nAn encounter belongs in later work.\n".encode()
        result = _upload(client, data).json()
        assert result["source"] == "user_upload"
        assert result["sha256"] == hashlib.sha256(data).hexdigest()
        assert result["workspaceId"] == identity["X-Per-Pulse-World"]
        path = result["path"]
        assert (tmp_path / "workspace" / path).read_bytes() == data
        assert _upload(client, b"A separate revision.\n").json()["path"] != path
        assert (tmp_path / "workspace" / path).read_bytes() == data
        listing = client.get("/api/workspace/files", params={"path": "uploads"}, headers=identity).json()
        assert len(listing["entries"]) == 2
        assert listing["scope"] == "shared_native_workspace"
        preview = client.get("/api/workspace/files/content", params={"path": path}, headers=identity).json()
        assert preview["content"] == data.decode()
        assert preview["sha256"] == result["sha256"]
        assert runtime.kernel_service.store.sessions_for_world(runtime.world_id) == sessions_before
        assert not runtime.kernel_service._runtimes
        assert runtime.tick_count == 0
        assert client.get("/api/pages/home").json()["messages"] == []
        # Uploading is not a grant for model write tools.
        assert client.get("/api/bootstrap").json()["provider"]["workspaceActions"] is False

    with _client(tmp_path) as client:
        assert _identity(client)["X-Per-Pulse-World"] == identity["X-Per-Pulse-World"]
        # A page opened before the restart keeps working with the same World.
        assert client.get("/api/workspace/files/content", params={"path": path}, headers=identity).json()["content"] == data.decode()
        other_world = {**identity, "X-Per-Pulse-World": "another-world"}
        assert client.get("/api/workspace/files/content", params={"path": path}, headers=other_world).status_code == 409
        assert _upload(client, headers=other_world).status_code == 409
        refreshed = client.get("/api/workspace/files/content", params={"path": path}, headers=_identity(client))
        assert refreshed.json()["content"] == data.decode()
        assert len(list((tmp_path / "workspace" / "uploads").iterdir())) == 2


@pytest.mark.parametrize("headers", [{}, {"X-Per-Pulse-World": "different"},
    {"X-Per-Pulse-World": "different", "X-Per-Pulse-Service-Instance": "different"}])
def test_file_access_requires_observed_workspace_identity(tmp_path, headers):
    with _client(tmp_path) as client:
        assert client.get("/api/workspace/files", headers=headers).status_code == 409
        response = client.post("/api/workspace/files?name=source.txt", content=b"A source.",
                               headers={"Content-Type": "application/octet-stream", **headers})
        assert response.status_code == 409
        assert not (tmp_path / "workspace" / "uploads").exists()


@pytest.mark.parametrize("name,data,code,status", [
    ("empty.txt", b"", "empty_file", 400),
    ("binary.txt", b"a\x00b", "text_files_only", 415),
    ("latin.txt", b"\xff\xfe", "text_files_only", 415),
    ("huge.txt", b"x" * (MAX_FILE_BYTES + 1), "file_too_large", 413),
    ("../outside.txt", b"outside", "protected_or_invalid_path", 400),
    ("folder/file.txt", b"nested", "filename_only", 400),
    ("world.db", b"protected", "protected_or_invalid_path", 400),
])
def test_invalid_uploads_have_specific_errors_and_no_file_effect(tmp_path, name, data, code, status):
    with _client(tmp_path) as client:
        response = _upload(client, data, name)
        assert response.status_code == status
        assert response.json()["error"]["code"] == code
        assert not (tmp_path / "workspace" / "uploads").exists()


def test_streamed_upload_limit_counts_bytes_and_accepts_exact_limit(tmp_path):
    with _client(tmp_path) as client:
        identity = _identity(client)
        response = _upload(client, (b"x" * 65536 for _ in range(17)))
        assert response.status_code == 413
        assert not (tmp_path / "workspace" / "uploads").exists()
        data = ("\u6e90" * (MAX_FILE_BYTES // 3)).encode() + b"x"
        assert len(data) == MAX_FILE_BYTES
        accepted = _upload(client, data)
        assert accepted.status_code == 201
        assert accepted.json()["bytes"] == MAX_FILE_BYTES
        read = client.get("/api/workspace/files/content", params={"path": accepted.json()["path"]}, headers=identity)
        assert read.json()["sha256"] == hashlib.sha256(data).hexdigest()


def test_file_routes_keep_loopback_origin_and_json_boundaries(tmp_path):
    with _client(tmp_path) as client:
        response = _upload(client, headers={**_identity(client), "Origin": "https://remote.invalid"})
        assert response.status_code == 403
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["Cache-Control"] == "no-store"
        assert client.post("/api/workspace/files?name=source.txt", json={"content": "text"}, headers=_identity(client)).status_code == 415
        assert client.post("/api/pages/home/messages", content=b"text", headers={"Content-Type": "application/octet-stream"}).status_code == 415
        assert not (tmp_path / "workspace" / "uploads").exists()


def test_long_multibyte_file_name_keeps_its_extension_and_original_label(tmp_path):
    with _client(tmp_path) as client:
        # This valid 243-byte original name used to exceed the filesystem's
        # 255-byte component limit once the unique upload prefix was added.
        name = "\u6e90" * 80 + ".md"
        response = _upload(client, name=name)
        assert response.status_code == 201, response.text
        result = response.json()
        assert result["name"] == name
        assert result["path"].endswith(".md")
        assert len(result["path"].split("/")[-1].encode("utf-8")) <= 173
        assert (tmp_path / "workspace" / result["path"]).read_bytes() == b"An observed source.\n"


def test_native_file_guards_apply_to_materials_browser(tmp_path):
    with _client(tmp_path) as client:
        identity = _identity(client)
        root = tmp_path / "workspace"
        outside = tmp_path / "private.txt"
        outside.write_text("This is outside the material workspace.", encoding="utf-8", newline="")
        (root / "linked.txt").symlink_to(outside)
        os.link(outside, root / "hardlinked.txt")
        (root / "secrets.env").write_text("Protected.", encoding="utf-8", newline="")
        (root / "nested").mkdir()
        (root / "nested" / "source.txt").write_text("A nested source.", encoding="utf-8", newline="")
        listing = client.get("/api/workspace/files", headers=identity).json()
        assert "linked.txt" not in {entry["name"] for entry in listing["entries"]}
        assert "secrets.env" not in {entry["name"] for entry in listing["entries"]}
        for path in ("linked.txt", "hardlinked.txt", "secrets.env", "../private.txt", "/etc/passwd"):
            assert client.get("/api/workspace/files/content", params={"path": path}, headers=identity).status_code >= 400
        nested = client.get("/api/workspace/files/content", params={"path": "nested/source.txt"}, headers=identity)
        assert nested.json()["content"] == "A nested source."


def test_materials_browser_keeps_ordinary_dotfiles_visible_and_internal_paths_closed(tmp_path):
    """The owner's .env/.gitignore are files, not forbidden hidden content."""
    root = tmp_path / "workspace"
    with _client(tmp_path) as client:
        identity = _identity(client)
        (root / ".env").write_text("API_KEY=synthetic-only\n", encoding="utf-8", newline="")
        (root / ".gitignore").write_text("build/\n", encoding="utf-8", newline="")
        (root / ".config").mkdir()
        (root / ".config" / "notes.txt").write_text("Nested source.\n", encoding="utf-8", newline="")
        (root / ".git").mkdir(exist_ok=True)
        (root / ".git" / "config").write_text("Internal metadata.\n", encoding="utf-8", newline="")
        (root / ".pulse").mkdir(exist_ok=True)
        (root / ".pulse-harness-transaction").write_text("Transient.\n", encoding="utf-8", newline="")

        listing = client.get("/api/workspace/files", headers=identity)
        assert listing.status_code == 200, listing.text
        names = {entry["name"] for entry in listing.json()["entries"]}
        assert {".env", ".gitignore", ".config"} <= names
        assert not {".git", ".pulse", ".pulse-harness-transaction"} & names

        for path, expected in ((".env", "API_KEY=synthetic-only\n"),
                               (".gitignore", "build/\n"),
                               (".config/notes.txt", "Nested source.\n")):
            result = client.get("/api/workspace/files/content", params={"path": path}, headers=identity)
            assert result.status_code == 200, result.text
            assert result.json()["content"] == expected
        nested = client.get("/api/workspace/files", params={"path": ".config"}, headers=identity)
        assert [row["name"] for row in nested.json()["entries"]] == ["notes.txt"]
        for path in (".pulse", ".PULSE", ".git/config", ".GIT/config",
                     ".pulse-harness-transaction", ".PULSE-HARNESS-transaction", "../outside.txt"):
            assert client.get("/api/workspace/files/content", params={"path": path}, headers=identity).status_code == 400

        uploaded = _upload(client, b"LOCAL=example\n", name=".env")
        assert uploaded.status_code == 201, uploaded.text
        assert uploaded.json()["name"] == ".env"
        assert client.get("/api/workspace/files/content",
                          params={"path": uploaded.json()["path"]}, headers=identity).json()["content"] == "LOCAL=example\n"

    # Reopening must not turn an existing dotfile or the imported copy invisible.
    with _client(tmp_path) as client:
        identity = _identity(client)
        listing = client.get("/api/workspace/files", headers=identity).json()
        assert ".env" in {entry["name"] for entry in listing["entries"]}
        assert client.get("/api/workspace/files/content", params={"path": ".env"},
                          headers=identity).json()["content"] == "API_KEY=synthetic-only\n"


def test_public_key_file_is_an_ordinary_user_selected_workspace_material(tmp_path):
    """A .key suffix alone is not evidence of a protected secret."""
    content = b"ssh-ed25519 SYNTHETIC_PUBLIC_KEY fixture@example.test\n"
    root = tmp_path / "workspace"
    with _client(tmp_path) as client:
        identity = _identity(client)
        (root / "public.key").write_bytes(content)
        listing = client.get("/api/workspace/files", headers=identity)
        assert listing.status_code == 200
        assert "public.key" in {row["name"] for row in listing.json()["entries"]}
        preview = client.get("/api/workspace/files/content",
                             params={"path": "public.key"}, headers=identity)
        assert preview.status_code == 200
        assert preview.json()["sha256"] == hashlib.sha256(content).hexdigest()
        assert preview.json()["content"].encode() == content
        imported = _upload(client, content, name="public.key", headers=identity)
        assert imported.status_code == 201, imported.text
        receipt = imported.json()
        assert (root / receipt["path"]).read_bytes() == content
        assert not client.get("/api/pages/home").json()["messages"]

    with _client(tmp_path) as client:
        identity = _identity(client)
        resumed = client.get("/api/workspace/files/content",
                             params={"path": receipt["path"]}, headers=identity)
        assert resumed.status_code == 200
        assert resumed.json()["sha256"] == hashlib.sha256(content).hexdigest()
        assert client.get("/api/workspace/files/content", params={"path": receipt["path"]},
                          headers={**identity, "X-Per-Pulse-World": "different"}).status_code == 409


@pytest.mark.parametrize("tool_name", ["read_file", "reading"])
def test_imported_source_is_read_by_existing_native_tools_in_separate_works(tmp_path, monkeypatch, tool_name):
    """Synthetic tool choices, real imported bytes and original action receipts."""
    monkeypatch.setenv("PER_PULSE_MATERIAL_TEST_KEY", "synthetic-test-credential")
    source_path = None
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        messages = body["messages"]
        last_user = max(i for i, message in enumerate(messages) if message.get("role") == "user")
        if not any(message.get("role") == "tool" for message in messages[last_user:]):
            args = {"path": source_path}
            if tool_name == "reading":
                args["op"] = "open"
            delta = {"tool_calls": [{"index": 0, "id": "synthetic-material-read", "type": "function",
                                    "function": {"name": tool_name, "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        else:
            delta = {"content": "Synthetic fixture: the native read completed."}
            finish = "stop"
        chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content="".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n")

    def factory(_scope):
        return ChatHTTPModelAdapter(ChatHTTPConfig("https://fixture.invalid/chat/completions", "material-fixture",
            credential_env="PER_PULSE_MATERIAL_TEST_KEY"), transport=httpx.MockTransport(handler))

    with _client(tmp_path, model_factory=factory) as client:
        source = b"The real source bytes reach the native read tool.\n"
        uploaded = _upload(client, source).json()
        source_path = uploaded["path"]
        service = client.app.state.pages
        scopes = []
        for title, private in [("First reading", "PRIVATE_FIRST_NOTE"), ("Second reading", "PRIVATE_SECOND_NOTE")]:
            created = client.post("/api/pages", json={"title": title,
                "instruction": f"{private}: read workspace file {source_path}."}).json()
            page_id = created["page"]["id"]
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                view = client.get(f"/api/pages/{page_id}").json()
                if any(message["role"] == "assistant" for message in view["messages"]):
                    break
                time.sleep(0.025)
            else:
                pytest.fail(f"Native read did not complete: {view}")
            scope = service.execution._scope(page_id)
            scopes.append(scope)
            actions = service.runtime.kernel_service.store.actions_for_session(scope)
            action, = [action for action in actions if action.tool_name == tool_name]
            assert action.status is ActionStatus.SUCCEEDED
            assert action.result_delivered
            assert uploaded["sha256"] in json.dumps(action.result)
            assert source.decode().strip() in json.dumps(action.result)
            assert view["artifacts"] == [], "A read must not masquerade as a generated file artifact"
        assert scopes[0].session_id != scopes[1].session_id
        for request in requests:
            payload = json.dumps(request["messages"])
            assert not ("PRIVATE_FIRST_NOTE" in payload and "PRIVATE_SECOND_NOTE" in payload)
        assert (tmp_path / "workspace" / source_path).read_bytes() == source


def test_a_file_with_a_key_in_it_uploads_and_reads_back_unchanged(tmp_path):
    data = b"api_key=sk-fictionalexampleabcdef\nNotes for the deploy.\n"
    with _client(tmp_path) as client:
        response = _upload(client, data, "deploy-notes.txt")
        assert response.status_code == 201, response.text
        read = client.get("/api/workspace/files/content", params={"path": response.json()["path"]},
                          headers=_identity(client))
        assert read.status_code == 200, read.text
        assert read.json()["content"] == data.decode("utf-8")


def test_directory_pages_reach_later_sources_and_survive_restart(tmp_path):
    """A long-lived workspace must not make file 201 permanently unreachable."""
    with _client(tmp_path) as client:
        identity = _identity(client)
        root = tmp_path / "workspace"
        for index in range(425):
            (root / f"note-{index:04d}.txt").write_text(f"Native note {index}", encoding="utf-8")
        # .pem remains protected; .key is ordinary user-owned source text.
        (root / "not-visible.pem").write_text("Protected name", encoding="utf-8")
        (root / ".pulse").mkdir(exist_ok=True)
        (root / "ordinary-folder").mkdir()

        first = client.get("/api/workspace/files", headers=identity)
        assert first.status_code == 200, first.text
        page = first.json()
        assert len(page["entries"]) == 200
        assert page["truncated"] is True
        assert page["nextCursor"]
        saved_cursor = page["nextCursor"]
        names = [entry["name"] for entry in page["entries"]]
        for _ in range(10):
            if not page["nextCursor"]:
                break
            response = client.get("/api/workspace/files",
                                  params={"cursor": page["nextCursor"]}, headers=identity)
            assert response.status_code == 200, response.text
            page = response.json()
            names.extend(entry["name"] for entry in page["entries"])
        else:
            pytest.fail("Directory continuation never finished")
        assert len(names) == len(set(names)) == 426
        assert {f"note-{index:04d}.txt" for index in range(425)} <= set(names)
        assert "ordinary-folder" in names
        assert "not-visible.pem" not in names
        assert ".pulse" not in names
        assert page["nextCursor"] is None and page["truncated"] is False
        # urlsafe_b64decode can raise binascii.Error for legal-looking but malformed strings.
        # An untrusted cursor must return a 400 rather than a server error.
        for malformed in ("bad!", "a", "aaaaa", "-"):
            invalid = client.get("/api/workspace/files",
                                 params={"cursor": malformed}, headers=identity)
            assert invalid.status_code == 400, (malformed, invalid.text)
            assert invalid.json()["error"]["code"] == "invalid_directory_cursor"
        assert client.get("/api/workspace/files", params={"path": "ordinary-folder",
            "cursor": saved_cursor}, headers=identity).status_code == 400

    # Directory state, unlike a process-local listing cache, survives restart.
    with _client(tmp_path) as client:
        result = client.get("/api/workspace/files", params={"cursor": saved_cursor},
                            headers=_identity(client))
        assert result.status_code == 200, result.text
        assert result.json()["entries"]
        (tmp_path / "workspace" / "late-note.txt").write_text("New note", encoding="utf-8")
        changed = client.get("/api/workspace/files", params={"cursor": saved_cursor},
                             headers=_identity(client))
        assert changed.status_code == 200, changed.text
        continuation = changed.json()
        assert continuation["directoryChanged"] is True
        assert continuation["continuedAfterChange"] is True
        assert continuation["restartedDueToChange"] is False
        assert continuation["entries"]
        assert not {row["name"] for row in continuation["entries"]} & set(
            row["name"] for row in first.json()["entries"])


def test_directory_cursor_continues_after_bounded_scan_of_protected_entries(tmp_path, monkeypatch):
    """A scan bound is a per-page bound, not an irreversible directory cutoff."""
    import base64
    import pulse_system.product.files as files_module

    monkeypatch.setattr(files_module, "MAX_SCAN_ENTRIES", 3)
    with _client(tmp_path) as client:
        identity = _identity(client)
        root = tmp_path / "workspace"
        # Still exercise a page filled with truly protected entries.
        for index in range(7):
            (root / f"hidden-{index}.pem").write_text("Do not list", encoding="utf-8")
        (root / "visible.txt").write_text("Can be reached", encoding="utf-8")
        page = client.get("/api/workspace/files", headers=identity).json()
        # Native directory enumeration has no creation-order guarantee.
        # Inspect every continuation, including at least one all-protected
        # page (seven protected entries, one visible entry, a scan bound of three).
        found = []
        protected_only_pages = 0
        seen_cursors = set()
        assert page["nextCursor"]
        for _ in range(8):
            names = [row["name"] for row in page["entries"]]
            found.extend(names)
            cursor = page["nextCursor"]
            if not cursor:
                break
            assert cursor not in seen_cursors
            seen_cursors.add(cursor)
            # Cursors are base64, not encryption. Neither kind of cursor
            # may expose any protected filename.
            decoded = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
            assert b"hidden-" not in decoded
            value = json.loads(decoded)
            if not names:
                protected_only_pages += 1
                assert value["v"] == 1
                assert "after" not in value
            else:
                assert value["v"] == 2
                assert value["after"] in names
            response = client.get("/api/workspace/files",
                                  params={"cursor": cursor}, headers=identity)
            assert response.status_code == 200, response.text
            page = response.json()
        assert protected_only_pages >= 1
        assert found == ["visible.txt"]
        assert page["nextCursor"] is None
        assert page["truncated"] is False
        preview = client.get("/api/workspace/files/content",
                             params={"path": "visible.txt"}, headers=identity)
        assert preview.status_code == 200, preview.text
        assert preview.json()["content"] == "Can be reached"


@pytest.mark.skipif(os.name == "nt", reason="Deep fixture uses POSIX path lengths")
def test_long_unicode_directory_cursor_survives_world_restart(tmp_path):
    path = "/".join(["資料" * 35] * 11)
    with _client(tmp_path) as client:
        identity = _identity(client)
        root = tmp_path / "workspace" / path
        root.mkdir(parents=True)
        for index in range(205):
            (root / f"source-{index:03d}.txt").write_text(f"Original {index}", encoding="utf-8")
        response = client.get("/api/workspace/files", params={"path": path}, headers=identity)
        assert response.status_code == 200, response.text
        first = response.json()
        assert len(first["entries"]) == 200
        cursor = first["nextCursor"]
        assert cursor and len(cursor) <= 4096

    with _client(tmp_path) as client:
        identity = _identity(client)
        response = client.get("/api/workspace/files", params={"path": path, "cursor": cursor},
                              headers=identity)
        assert response.status_code == 200, response.text
        last = response.json()
        assert not last["nextCursor"]
        names = [row["name"] for row in first["entries"] + last["entries"]]
        assert len(names) == len(set(names)) == 205
        assert set(names) == {f"source-{index:03d}.txt" for index in range(205)}
        row = last["entries"][0]
        preview = client.get("/api/workspace/files/content", params={"path": row["path"]},
                             headers=identity)
        assert preview.status_code == 200, preview.text
        data = (tmp_path / "workspace" / row["path"]).read_bytes()
        assert preview.json()["sha256"] == hashlib.sha256(data).hexdigest()
        assert preview.json()["content"] == data.decode("utf-8")
        other = client.get("/api/workspace/files", params={"path": "", "cursor": cursor},
                           headers=identity)
        assert other.status_code == 400
        assert other.json()["error"]["code"] == "invalid_directory_cursor"


def test_long_cursor_preserves_anchor_and_legacy_format():
    from pulse_system.product.files import FileAccessError, _page_cursor, _page_start

    path = "/".join(["資料" * 35] * 11)
    revision = [1, 2, 3, 4]
    cursor = _page_cursor(path, 32, revision, "source.txt")
    assert len(cursor) <= 4096
    assert _page_start(cursor, path, revision) == (32, None, False)
    assert _page_start(cursor, path, [1, 2, 3, 5]) == (0, "source.txt", True)
    with pytest.raises(FileAccessError, match="invalid_directory_cursor"):
        _page_start(cursor, path + "/other", revision)
    hidden_page = _page_cursor(path, 32, revision, None)
    assert _page_start(hidden_page, path, [1, 2, 3, 5]) == (0, None, True)
    legacy = _page_cursor("short", 32, revision, "source.txt")
    assert _page_start(legacy, "short", revision) == (32, None, False)
