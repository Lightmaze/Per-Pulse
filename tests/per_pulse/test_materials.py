"""Source uploads use actual workspace bytes and native page inputs.

Provider decisions are explicit fixtures, never a substitute for a live model.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest

from per_pulse.materials import material_footer
from pulse_system.product.files import MAX_FILE_BYTES
from test_pages import client_for, new_page, wait_for
from material_fixture import MaterialFixture


def upload(client, page_id, name, content, *, identity=None, world=None, **headers):
    return client.post(f"/api/pages/{page_id}/materials", params={"name": name}, content=content,
        headers={"Content-Type": "application/octet-stream", "X-Per-Pulse-Upload-Id": identity or uuid4().hex,
                 "X-Per-Pulse-World": world or client.app.state.pages.runtime.world_id,
                 "X-Per-Pulse-File-SHA256": hashlib.sha256(content).hexdigest(), **headers})


def test_upload_keeps_exact_bytes_and_does_not_submit_a_message_or_start_a_session(tmp_path):
    content = "\ufeffname,value\r\nCafé,2\r\n文本,3\r\n".encode()
    with client_for(tmp_path, model_factory=None) as client:
        world_id = client.app.state.pages.runtime.world_id
        reply = upload(client, "home", "Café 文本.csv", content)
        assert reply.status_code == 201, reply.text
        material = reply.json()["material"]
        assert material["source"] == "user_upload" and material["pageId"] == "home"
        assert (tmp_path / "workspace" / material["path"]).read_bytes() == content
        assert material["sha256"] == hashlib.sha256(content).hexdigest()
        assert not client.get("/api/pages/home").json()["messages"]
        assert client.app.state.pages.runtime.kernel_service.store.sessions_for_world(world_id) == ()
        preview = client.get(f"/api/pages/home/materials/{material['id']}").json()
        assert preview["content"].encode() == content
        assert not preview["truncated"] and not preview["redacted"]
        assert client.get("/api/pages/home/materials").json()["materials"] == [material]

    with client_for(tmp_path, model_factory=None) as client:
        assert client.app.state.pages.runtime.world_id == world_id
        assert client.get("/api/pages/home/materials").json()["materials"] == [material]
        assert client.get(f"/api/pages/home/materials/{material['id']}").json()["content"].encode() == content
        assert not client.app.state.pages.runtime.kernel_service._runtimes


def test_upload_identity_is_repeated_only_for_the_same_page_and_original_bytes(tmp_path):
    with client_for(tmp_path, model_factory=None) as client:
        work = new_page(client)["page"]["id"]
        identity = uuid4().hex
        first = upload(client, work, "source.txt", b"original\n", identity=identity)
        assert first.status_code == 201
        record = first.json()["material"]
        repeated = upload(client, work, "source.txt", b"original\n", identity=identity)
        assert repeated.json() == {**first.json(), "repeated": True}
        for page, name, content in (("home", "source.txt", b"original\n"),
                                    (work, "renamed.txt", b"original\n"),
                                    (work, "source.txt", b"replacement\n")):
            assert upload(client, page, name, content, identity=identity).status_code == 409
        assert len(list((tmp_path / "workspace" / "uploads").iterdir())) == 1
        assert client.get(f"/api/pages/home/materials/{identity}").status_code == 404
        before = len(client.get("/api/pages/home").json()["messages"])
        denied = client.post("/api/pages/home/messages", json={"content": "Read another page's file.", "materials": [identity]})
        assert denied.status_code == 404
        assert len(client.get("/api/pages/home").json()["messages"]) == before


def test_attached_message_retains_native_references_and_unicode_body_without_copying_content(tmp_path):
    with client_for(tmp_path, model_factory=None) as client:
        work = new_page(client)["page"]["id"]
        record = upload(client, work, "Original notes.md", b"PRIVATE_FILE_CONTENT\n").json()["material"]
        text = "Inspect this material. 🌍"
        response = client.post(f"/api/pages/{work}/messages", json={"content": text, "materials": [record["id"]]})
        assert response.status_code == 202
        message = response.json()["view"]["messages"][-1]
        assert message["materials"] == [record]
        assert message["content"] == text + material_footer([record])
        assert message["content"][:-message["materialSuffixLength"]] == text
        assert "PRIVATE_FILE_CONTENT" not in message["content"]
        native = client.app.state.pages.runtime.causal_ledger.get_event(message["id"])
        assert native.content == message["content"]
        assert record["sha256"] in native.content and record["path"] in native.content
        only_file = client.post(f"/api/pages/{work}/messages", json={"content": "", "materials": [record["id"]]})
        assert only_file.status_code == 202
        assert only_file.json()["view"]["messages"][-1]["materials"] == [record]
        assert client.post(f"/api/pages/{work}/messages", json={"content": "", "materials": []}).status_code == 422
        assert client.post(f"/api/pages/{work}/messages", json={"content": "No duplicates", "materials": [record["id"], record["id"]]}).status_code == 422
        brought = client.post(f"/api/pages/{work}/return", json={"messageId": message["id"], "content": text, "includeMaterials": True}).json()
        transferred = next(item for item in brought["view"]["messages"] if item["id"] == brought["messageId"])
        assert transferred["materials"] == [record]
        assert transferred["content"][:-transferred["materialSuffixLength"]] == text
        text_only = client.post(f"/api/pages/{work}/return", json={"messageId": message["id"], "content": "Just this explanation."}).json()
        assert text_only["view"]["messages"][-1]["materials"] == []
        files_only = client.post(f"/api/pages/{work}/return", json={"messageId": message["id"], "content": "", "includeMaterials": True})
        assert files_only.status_code == 201
        assert files_only.json()["view"]["messages"][-1]["materials"] == [record]
        assert client.post("/api/pages/home/messages", json={"content": "No implicit ownership transfer", "materials": [record["id"]]}).status_code == 404
    with client_for(tmp_path, model_factory=None) as client:
        restored = client.get(f"/api/pages/{work}").json()["messages"]
        assert next(item for item in restored if item["id"] == message["id"]) == message


def test_changed_source_is_not_exposed_attached_or_overwritten_by_a_repeated_upload(tmp_path):
    with client_for(tmp_path, model_factory=None) as client:
        record = upload(client, "home", "notes.txt", b"original\n").json()["material"]
        path = tmp_path / "workspace" / record["path"]
        path.write_text("REPLACEMENT_MUST_NOT_LEAK")
        preview = client.get(f"/api/pages/home/materials/{record['id']}")
        assert preview.status_code == 409 and preview.json()["error"]["code"] == "material_changed"
        assert "REPLACEMENT_MUST_NOT_LEAK" not in preview.text
        assert upload(client, "home", "notes.txt", b"original\n", identity=record["id"]).status_code == 409
        sent = client.post("/api/pages/home/messages", json={"content": "Use this version.", "materials": [record["id"]]})
        assert sent.status_code == 409
        assert not client.get("/api/pages/home").json()["messages"]
        assert path.read_text() == "REPLACEMENT_MUST_NOT_LEAK"
        path.unlink()
        assert client.get(f"/api/pages/home/materials/{record['id']}").json()["error"]["code"] == "material_unavailable"


def test_dotfile_upload_is_a_native_material_without_starting_a_turn(tmp_path):
    """An ordinary .env is source material; its original bytes and ownership stay intact."""
    content = b"LOCAL_FLAG=synthetic-only\n"
    with client_for(tmp_path, model_factory=None) as client:
        response = upload(client, "home", ".env", content)
        assert response.status_code == 201, response.text
        material = response.json()["material"]
        assert material["name"] == ".env" and material["source"] == "user_upload"
        assert (tmp_path / "workspace" / material["path"]).read_bytes() == content
        assert client.get(f"/api/pages/home/materials/{material['id']}").json()["content"].encode() == content
        assert client.get("/api/pages/home/materials").json()["materials"] == [material]
        assert not client.get("/api/pages/home").json()["messages"]


def test_key_extension_material_can_be_attached_without_auto_sending(tmp_path):
    """The operator's explicit source is accepted regardless of .key suffix."""
    content = b"ssh-ed25519 SYNTHETIC_PUBLIC_KEY fixture@example.test\n"
    with client_for(tmp_path, model_factory=None) as client:
        uploaded = upload(client, "home", "public.key", content)
        assert uploaded.status_code == 201, uploaded.text
        material = uploaded.json()["material"]
        assert (tmp_path / "workspace" / material["path"]).read_bytes() == content
        assert not client.get("/api/pages/home").json()["messages"]
        preview = client.get(f"/api/pages/home/materials/{material['id']}")
        assert preview.status_code == 200
        assert preview.json()["content"].encode() == content
        sent = client.post("/api/pages/home/messages", json={
            "content": "Verify this public key.", "materials": [material["id"]]})
        assert sent.status_code == 202, sent.text
        assert sent.json()["view"]["messages"][-1]["materials"] == [material]


@pytest.mark.parametrize("name,content,status", [
    ("../outside.txt", b"hello", 400), (".git", b"hello", 400),
    (".pulse", b"hello", 400),
    ("binary.txt", b"hello\x00", 415), ("binary.txt", b"\xff\xfe", 415),
    ("large.txt", b"x" * (MAX_FILE_BYTES + 1), 413),
])
def test_invalid_material_creates_no_file_record_or_message(tmp_path, name, content, status):
    with client_for(tmp_path, model_factory=None) as client:
        response = upload(client, "home", name, content)
        assert response.status_code == status, response.text
        assert client.get("/api/pages/home/materials").json()["materials"] == []
        assert not client.get("/api/pages/home").json()["messages"]
        assert not (tmp_path / "workspace" / "uploads").exists()


def test_raw_upload_retains_existing_browser_boundary_and_checks_world_and_digest(tmp_path):
    with client_for(tmp_path, model_factory=None) as client:
        assert upload(client, "home", "source.txt", b"hello", Origin="https://elsewhere.invalid").status_code == 403
        assert upload(client, "home", "source.txt", b"hello", world="a-different-world").status_code == 409
        assert upload(client, "home", "source.txt", b"hello", **{"X-Per-Pulse-File-SHA256": "0" * 64}).status_code == 422
        assert client.post("/api/pages/home/materials?name=file.txt", json={"content": "wrong encoding"}).status_code == 415
        assert client.post("/api/pages/home/messages", content=b"raw bytes", headers={"Content-Type": "application/octet-stream"}).status_code == 415
        assert upload(client, "missing", "source.txt", b"hello").status_code == 404
        assert not (tmp_path / "workspace" / "uploads").exists()


def test_large_multibyte_filename_and_full_size_file_remain_exact(tmp_path):
    with client_for(tmp_path, model_factory=None) as client:
        filename = "文" * 80 + ".txt"
        content = b"x" * (MAX_FILE_BYTES - 7) + "café\r\n".encode()
        record = upload(client, "home", filename, content).json()["material"]
        assert len(Path(record["path"]).name.encode()) <= 255
        assert record["name"] == filename
        assert (tmp_path / "workspace" / record["path"]).read_bytes() == content
        preview = client.get(f"/api/pages/home/materials/{record['id']}").json()
        assert preview["truncated"]
        assert len(preview["content"].encode()) <= preview["previewLimitBytes"]


def test_actual_native_reading_continues_passages_then_writes_a_downloadable_report(tmp_path, monkeypatch):
    fixture = MaterialFixture(monkeypatch.setenv)
    content = ("\ufeffname,quantity,unit_price\r\n" + "Café supplies,3,2.50\r\n" * 300).encode()
    with client_for(tmp_path, model_factory=fixture.factory, allow_workspace_actions=True) as client:
        record = upload(client, "home", "Inventory.csv", content).json()["material"]
        assert fixture.requests == []
        sent = client.post("/api/pages/home/messages", json={"content": "PROCESS_ATTACHED_CSV", "materials": [record["id"]]})
        assert sent.status_code == 202
        pending = wait_for(client, "home", lambda v: any(
            action["canResolve"] for action in v["execution"]["pendingActions"]))
        action = next(action for action in pending["execution"]["pendingActions"] if action["canResolve"])
        assert action["toolName"] == "mutate_file"
        assert fixture.reads[0]["passages"] > 1
        assert fixture.reads[0]["content"].encode() == content[3:]
        assert not (tmp_path / "workspace" / fixture.reads[0]["path"]).exists()
        approved = client.post(f"/api/pages/home/execution/actions/{action['actionId']}", json={"decision": "allow_once"})
        assert approved.status_code == 200, approved.text
        view = wait_for(client, "home", lambda v: v["messages"][-1]["role"] == "assistant")
        assert "2250.00" in view["messages"][-1]["content"]
        artifact, = view["artifacts"]
        downloaded = client.get(f"/api/pages/home/artifacts/{artifact['id']}/download")
        assert downloaded.status_code == 200
        assert downloaded.content == fixture.reads[0]["report"].encode()
        requests_before = len(fixture.requests)
        current = client.get("/api/bootstrap").json()
        original = client.get(f"/api/pages/home/materials/{record['id']}/download", headers={
            "X-Per-Pulse-World": current["workspaceId"],
            "X-Per-Pulse-Service-Instance": current["serviceInstanceId"],
        })
        assert original.status_code == 200 and original.content == content
        assert len(fixture.requests) == requests_before
        assert (tmp_path / "workspace" / record["path"]).read_bytes() == content


def test_native_reader_refuses_a_file_replaced_after_message_admission(tmp_path, monkeypatch):
    def replace(source):
        (tmp_path / "workspace" / source["path"]).write_text("WRONG_VERSION_PRIVATE")

    fixture = MaterialFixture(monkeypatch.setenv, before_read=replace)
    with client_for(tmp_path, model_factory=fixture.factory, allow_workspace_actions=True) as client:
        record = upload(client, "home", "Inventory.csv", b"name,quantity,unit_price\nPencils,2,1.25\n").json()["material"]
        sent = client.post("/api/pages/home/messages", json={"content": "PROCESS_ATTACHED_CSV", "materials": [record["id"]]})
        assert sent.status_code == 202
        view = wait_for(client, "home", lambda v: v["messages"][-1]["role"] == "assistant")
        assert "changed before it could be read" in view["messages"][-1]["content"]
        assert not view["artifacts"] and not view["execution"]["pendingActions"]
        assert not fixture.reads
        assert "WRONG_VERSION_PRIVATE" not in json.dumps(fixture.requests)


def test_symlinked_upload_directory_cannot_escape_the_native_workspace(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    with client_for(tmp_path / "world", model_factory=None) as client:
        (tmp_path / "world" / "workspace" / "uploads").symlink_to(outside, target_is_directory=True)
        reply = upload(client, "home", "file.txt", b"material")
        assert reply.status_code == 404
        assert list(outside.iterdir()) == []
        assert not client.get("/api/pages/home/materials").json()["materials"]


def test_failed_receipt_publication_does_not_invent_confirmation_or_retry_file_effect(tmp_path, monkeypatch):
    with client_for(tmp_path, model_factory=None) as client:
        pages = client.app.state.pages
        def fail_receipt(_world_id, _record):
            raise OSError("simulated indexed receipt storage failure")

        monkeypatch.setattr(pages.runtime.storage, "save_page_material", fail_receipt)
        result = upload(client, "home", "Unconfirmed.txt", b"The physical file may exist.\n")
        assert result.status_code == 503
        assert result.json()["error"]["code"] == "material_upload_unconfirmed"
        assert client.get("/api/pages/home/materials").json()["materials"] == []
        files = list((tmp_path / "workspace" / "uploads").iterdir())
        assert len(files) == 1 and files[0].read_bytes() == b"The physical file may exist.\n"
        assert not client.get("/api/pages/home").json()["messages"]


def test_upload_respects_existing_unconfirmed_writer_cleanup(tmp_path):
    with client_for(tmp_path, model_factory=None) as client:
        writer = client.app.state.pages.materials.writer
        writer.quarantine("actual-writer-cleanup-not-confirmed")
        try:
            response = upload(client, "home", "Wait.txt", b"No competing upload.\n")
            assert response.status_code != 201
            assert response.json()["error"]["code"] == "workspace_resource_unavailable"
            assert not (tmp_path / "workspace" / "uploads").exists()
            assert client.get("/api/pages/home/materials").json()["materials"] == []
        finally:
            writer.confirm_cleanup("actual-writer-cleanup-not-confirmed")
        assert upload(client, "home", "Wait.txt", b"Now the lane is available.\n").status_code == 201


def test_materials_survive_native_succession_and_stopped_image_restore(tmp_path, monkeypatch):
    from per_pulse.service import PageService
    from pulse_system.product import image

    directory = tmp_path / "original"
    fixture = MaterialFixture(monkeypatch.setenv)
    pages = PageService(directory, model_factory=fixture.factory)
    content = "\ufeffOriginal material, café\r\n".encode()
    try:
        created = pages.create_page("Continuing file", "Hold this supplied material.")
        page_id = created["page"]["id"]
        runtime = pages.runtime
        record = pages.materials.upload(page_id, "Original.csv", content, upload_id=uuid4().hex,
            world_id=runtime.world_id, expected_digest=hashlib.sha256(content).hexdigest())["material"]
        sent = pages.send(page_id, "Retain this source.", materials=[record["id"]])
        source_id = sent["messageId"]
        context = pages.learning._context(page_id)
        result = runtime._mgr.pulse(runtime.continuity_engram_id,
            pulse_event=runtime.causal_ledger.get_event(source_id), execution_context=context,
            runtime_fence=runtime._current_runtime_fence())
        before = next(row for row in pages.view(page_id)["messages"] if row["id"] == source_id)
        returned_id = pages.return_home(page_id, "Keep the original source.", source_id,
                                       include_materials=True)["messageId"]
        prepared = runtime._mgr.prepare_succession(runtime.continuity_engram_id,
            parent_event_id=result.result_event_id, runtime_fence=runtime._current_runtime_fence())
        successor = runtime._mgr.commit_succession(prepared, runtime_fence=runtime._current_runtime_fence()).new_id
        assert pages.materials.read(page_id, record["id"])["content"].encode() == content
    finally:
        assert pages.runtime.close().clean
    archive, restored = tmp_path / "private.pulse", tmp_path / "restored"
    image.save(directory, archive)
    assert image.restore(archive, restored)["model_calls"] == 0
    pages = PageService(restored, model_factory=None)
    try:
        assert pages.runtime.continuity_engram_id == successor
        assert pages.materials.listing(page_id)["materials"] == [record]
        assert pages.materials.read(page_id, record["id"])["content"].encode() == content
        assert (restored / "workspace" / record["path"]).read_bytes() == content
        assert next(row for row in pages.view(page_id)["messages"] if row["id"] == source_id) == before
        assert next(row for row in pages.view("home")["messages"] if row["id"] == returned_id)["materials"] == [record]
        assert not pages.runtime.kernel_service._runtimes
    finally:
        assert pages.runtime.close().clean


def test_cross_work_material_preserves_verified_original_upload_without_copying_private_history(tmp_path):
    """An explicitly selected shared file carries its real upload source, not an inferred Work."""
    with client_for(tmp_path, model_factory=None) as client:
        original_page = new_page(client)["page"]["id"]
        receiving_page = new_page(client)["page"]["id"]
        next_page = new_page(client)["page"]["id"]
        original = upload(client, original_page, "source.md", b"PROVENANCE_SOURCE_ONLY\\n").json()["material"]
        headers = {
            "X-Per-Pulse-World": client.app.state.pages.runtime.world_id,
            "X-Per-Pulse-Service-Instance": client.app.state.pages.service_instance_id,
        }

        def attach(page, path, digest):
            response = client.post(f"/api/pages/{page}/materials/reference",
                json={"path": path, "sha256": digest}, headers=headers)
            assert response.status_code == 201, response.text
            return response.json()["material"]

        receiving = attach(receiving_page, original["path"], original["sha256"])
        assert (receiving["source"], receiving["originPageId"], receiving["originMaterialId"]) == (
            "workspace_reference", original_page, original["id"]
        )
        assert receiving["pageId"] == receiving_page and receiving["id"] != original["id"]
        assert attach(receiving_page, original["path"], original["sha256"]) == receiving

        next_reference = attach(next_page, receiving["path"], receiving["sha256"])
        assert (next_reference["originPageId"], next_reference["originMaterialId"]) == (
            original_page, original["id"]
        )
        assert next_reference["id"] not in (original["id"], receiving["id"])
        assert client.get(f"/api/pages/{receiving_page}/materials/{receiving['id']}").json()["material"] == receiving
        assert client.get(f"/api/pages/{receiving_page}/materials/{original['id']}").status_code == 404
        assert client.get(f"/api/pages/{original_page}/materials/{receiving['id']}").status_code == 404

        message = client.post(f"/api/pages/{receiving_page}/messages",
            json={"content": "Use this specific version.", "materials": [receiving["id"]]})
        assert message.status_code == 202
        observed = message.json()["view"]["messages"][-1]
        assert observed["materials"] == [receiving]
        assert "PROVENANCE_SOURCE_ONLY" not in observed["content"]
        assert receiving["originPageId"] not in observed["content"]
        assert receiving["originMaterialId"] not in observed["content"]
        returned = client.post(f"/api/pages/{receiving_page}/return",
            json={"messageId": observed["id"], "content": "Selected work", "includeMaterials": True})
        assert returned.status_code == 201
        transferred = next(row for row in returned.json()["view"]["messages"]
                           if row["id"] == returned.json()["messageId"])
        assert transferred["materials"] == [receiving]

        # A plain filesystem file has no known original Work. Never invent one.
        scratch = tmp_path / "workspace" / "unattributed.txt"
        scratch.write_text("Not a saved upload.\\n", encoding="utf-8")
        unknown = attach(next_page, "unattributed.txt", hashlib.sha256(scratch.read_bytes()).hexdigest())
        assert unknown["source"] == "workspace_reference"
        assert "originPageId" not in unknown and "originMaterialId" not in unknown

        changed = tmp_path / "workspace" / original["path"]
        changed.write_text("CHANGED_FILE", encoding="utf-8")
        stale = client.post(f"/api/pages/{next_page}/materials/reference",
            json={"path": original["path"], "sha256": original["sha256"]}, headers=headers)
        assert stale.status_code == 409
        assert "CHANGED_FILE" not in stale.text

    with client_for(tmp_path, model_factory=None) as client:
        restored = client.get(f"/api/pages/{receiving_page}/materials").json()["materials"]
        assert restored == [receiving]
        assert client.get(f"/api/pages/{next_page}/materials").json()["materials"] == [unknown, next_reference]


def test_old_world_material_receipts_migrate_without_a_lifetime_limit(tmp_path):
    """Cold opening preserves old identities and permits new material after 1024."""
    with client_for(tmp_path, model_factory=None) as client:
        pages = client.app.state.pages
        original = upload(client, "home", "Original.txt", b"keep this version\n").json()["material"]
        # Reproduce a genuine legacy JSON shape using one existing physical
        # file: each receipt represents an independent reference to that file.
        legacy = {
            uuid4().hex: {**original, "id": uuid4().hex}
            for _ in range(1024)
        }
        # The dictionary key is the receipt identity, as in previous versions.
        legacy = {record["id"]: record for record in legacy.values()}
        pages._state["materials"] = legacy
        pages._save()
        old_id = next(iter(legacy))
        world_id = pages.runtime.world_id

    with client_for(tmp_path, model_factory=None) as client:
        pages = client.app.state.pages
        assert pages.runtime.world_id == world_id
        assert "materials" not in pages._state
        assert pages.runtime.storage.get_page_material(world_id, old_id) == legacy[old_id]
        assert client.get(f"/api/pages/home/materials/{old_id}").json()["content"] == "keep this version\n"
        listing = client.get("/api/pages/home/materials").json()
        assert len(listing["materials"]) == 100 and listing["truncated"] is True
        next_upload = upload(client, "home", "After-limit.txt", b"still writable\n")
        assert next_upload.status_code == 201, next_upload.text
        assert "materials" not in pages.runtime.storage.load_component_state(pages._state_key)

    with client_for(tmp_path, model_factory=None) as client:
        assert client.get(f"/api/pages/home/materials/{old_id}").status_code == 200
        assert client.get(f"/api/pages/home/materials/{next_upload.json()['material']['id']}").status_code == 200


@pytest.mark.parametrize("failure", ["prepare", "publish", "receipt", "changed", "deleted"])
def test_uncertain_upload_recovery_in_original_work(tmp_path, monkeypatch, failure):
    data = b"Quarterly report\n"
    identity = uuid4().hex
    with client_for(tmp_path, model_factory=None) as client:
        work = new_page(client)["page"]["id"]
        pages = client.app.state.pages
        world = pages.runtime.world_id
        storage = pages.runtime.storage
        def fail(*args, **kwargs):
            raise OSError("injected upload interruption")
        with monkeypatch.context() as patch:
            if failure == "prepare":
                patch.setattr(storage, "prepare_page_upload", fail)
            elif failure == "publish":
                # Failure after binding the destination but before any bytes.
                from pulse_system.product.files import FileAccessError
                original = pages.materials.files.upload
                def interrupt(name, content, *, prepare):
                    def prepared(receipt):
                        prepare(receipt)
                        raise FileAccessError("upload_failed_or_unconfirmed", 503)
                    return original(name, content, prepare=prepared)
                patch.setattr(pages.materials.files, "upload", interrupt)
            else:
                patch.setattr(storage, "save_page_material", fail)
            assert upload(client, work, "report.txt", data, identity=identity).status_code == 503
        pending = storage.get_page_upload_intent(world, identity)
        assert client.get(f"/api/pages/{work}/materials").json()["materials"] == []
        if failure in ("prepare", "publish"):
            assert not (tmp_path / "workspace" / "uploads").exists()
        else:
            path = tmp_path / "workspace" / pending["path"]
            assert path.read_bytes() == data
            stamp = path.stat().st_mtime_ns
            if failure == "changed":
                path.write_bytes(b"replacement")
            if failure == "deleted":
                path.unlink()
    with client_for(tmp_path, model_factory=None) as client:
        storage = client.app.state.pages.runtime.storage
        if failure != "prepare":
            for page, name, content in (("home", "report.txt", data), (work, "renamed.txt", data),
                                        (work, "report.txt", b"different")):
                assert upload(client, page, name, content, identity=identity).status_code == 409
        retry = upload(client, work, "report.txt", data, identity=identity)
        if failure in ("prepare", "receipt"):
            assert retry.status_code == 201, retry.text
            record = retry.json()["material"]
            if failure == "receipt":
                assert record == pending and retry.json()["repeated"]
                assert path.stat().st_mtime_ns == stamp
            assert storage.get_page_upload_intent(world, identity) is None
            assert len(list((tmp_path / "workspace" / "uploads").iterdir())) == 1
            sent = client.post(f"/api/pages/{work}/messages", json={"content": "Use the original.", "materials": [identity]})
            assert sent.status_code == 202
        else:
            assert retry.status_code == 409
            assert storage.get_page_upload_intent(world, identity) == pending
            assert storage.get_page_material(world, identity) is None
            if failure == "changed":
                assert path.read_bytes() == b"replacement"
                assert len(list(path.parent.iterdir())) == 1
            elif failure == "deleted":
                assert list(path.parent.iterdir()) == []
            else:
                assert not (tmp_path / "workspace" / "uploads").exists()
    if failure in ("prepare", "receipt"):
        with client_for(tmp_path, model_factory=None) as client:
            assert client.get(f"/api/pages/{work}/materials").json()["materials"] == [record]
            assert client.get(f"/api/pages/{work}/materials/{identity}").json()["content"].encode() == data



@pytest.mark.parametrize("changed", [False, True])
def test_select_unconfirmed_upload_after_restart_preserves_native_origin(tmp_path, monkeypatch, changed):
    identity = uuid4().hex
    name = "Recovery source café.txt"
    data = "The original source survives restart.\n".encode()
    with client_for(tmp_path, model_factory=None) as client:
        work = new_page(client)["page"]["id"]
        world = client.app.state.pages.runtime.world_id
        storage = client.app.state.pages.runtime.storage

        def fail(*args, **kwargs):
            raise OSError("injected receipt interruption")

        with monkeypatch.context() as patch:
            patch.setattr(storage, "save_page_material", fail)
            assert upload(client, work, name, data, identity=identity).status_code == 503
        pending = storage.get_page_upload_intent(world, identity)
        assert pending is not None
        path = tmp_path / "workspace" / pending["path"]
        assert path.read_bytes() == data
        # The pre-existing upload naming contract remains unchanged.
        assert identity not in path.name
        assert path.name.split("-", 1)[1] == name
        assert storage.get_page_material(world, identity) is None
        if changed:
            path.write_bytes(b"Replacement source")
        stamp = path.stat().st_mtime_ns

    with client_for(tmp_path, model_factory=None) as client:
        pages = client.app.state.pages
        storage = pages.runtime.storage
        headers = {"X-Per-Pulse-World": world, "X-Per-Pulse-Service-Instance": pages.service_instance_id}

        def attach(page, relative_path, digest):
            result = client.post(f"/api/pages/{page}/materials/reference",
                json={"path": relative_path, "sha256": digest}, headers=headers)
            assert result.status_code == 201, result.text
            return result.json()["material"]

        # A separate path with identical bytes is not the reserved destination.
        copied_path = "uploads/" + uuid4().hex + "-copy.txt"
        (tmp_path / "workspace" / copied_path).write_bytes(data)
        copied = attach(work, copied_path, pending["sha256"])
        assert copied["id"] != identity and "originMaterialId" not in copied
        assert storage.get_page_upload_intent(world, identity) == pending

        # A foreign Work cannot finish the original Work's upload.
        foreign = new_page(client)["page"]["id"]
        actual_digest = hashlib.sha256(path.read_bytes()).hexdigest()
        other = attach(foreign, pending["path"], actual_digest)
        assert other["id"] != identity and "originMaterialId" not in other
        assert storage.get_page_upload_intent(world, identity) == pending

        if changed:
            stale = client.post(f"/api/pages/{work}/materials/reference",
                json={"path": pending["path"], "sha256": pending["sha256"]}, headers=headers)
            assert stale.status_code == 409
            replacement = attach(work, pending["path"], actual_digest)
            assert replacement["id"] != identity and "originMaterialId" not in replacement
            assert storage.get_page_upload_intent(world, identity) == pending
            assert storage.get_page_material(world, identity) is None
        else:
            earlier = client.post(f"/api/pages/{foreign}/messages",
                json={"content": "Use the available file.", "materials": [other["id"]]})
            assert earlier.status_code == 202
            earlier_message = earlier.json()["view"]["messages"][-1]
            assert earlier_message["materials"] == [other]
            assert attach(work, pending["path"], actual_digest) == pending
            assert attach(work, pending["path"], actual_digest) == pending
            sourced = attach(foreign, pending["path"], actual_digest)
            assert sourced["id"] != other["id"]
            assert (sourced["originPageId"], sourced["originMaterialId"], sourced["name"]) == (
                work, identity, name)
            assert attach(foreign, pending["path"], actual_digest) == sourced
            assert storage.get_page_material(world, other["id"]) == other
            later = client.post(f"/api/pages/{foreign}/messages",
                json={"content": "Use the now-confirmed original.", "materials": [sourced["id"]]})
            assert later.status_code == 202
            assert later.json()["view"]["messages"][-1]["materials"] == [sourced]
            assert next(row for row in later.json()["view"]["messages"]
                        if row["id"] == earlier_message["id"])["materials"] == [other]
            assert storage.get_page_upload_intent(world, identity) is None
            assert storage.get_page_material(world, identity) == pending
            sent = client.post(f"/api/pages/{work}/messages",
                json={"content": "Use the recovered source.", "materials": [identity]})
            assert sent.status_code == 202
            assert sent.json()["view"]["messages"][-1]["materials"] == [pending]
            receiving = new_page(client)["page"]["id"]
            reused = attach(receiving, pending["path"], actual_digest)
            assert (reused["originPageId"], reused["originMaterialId"], reused["name"]) == (
                work, identity, name)
            sent = client.post(f"/api/pages/{receiving}/messages",
                json={"content": "Use the source in this Work.", "materials": [reused["id"]]})
            assert sent.status_code == 202
            observed = sent.json()["view"]["messages"][-1]
            returned = client.post(f"/api/pages/{receiving}/return",
                json={"messageId": observed["id"], "content": "Selected work", "includeMaterials": True})
            assert returned.status_code == 201
            transferred = next(row for row in returned.json()["view"]["messages"]
                               if row["id"] == returned.json()["messageId"])
            assert transferred["materials"] == [reused]
        assert path.stat().st_mtime_ns == stamp
        assert len(list(path.parent.iterdir())) == 2

    with client_for(tmp_path, model_factory=None) as client:
        storage = client.app.state.pages.runtime.storage
        if changed:
            assert storage.get_page_upload_intent(world, identity) == pending
            assert storage.get_page_material(world, identity) is None
        else:
            assert client.get(f"/api/pages/{work}/materials/{identity}").json()["material"] == pending
            assert client.get(f"/api/pages/{receiving}/materials/{reused['id']}").json()["material"] == reused
            assert client.get(f"/api/pages/{foreign}/materials/{other['id']}").json()["material"] == other
            assert client.get(f"/api/pages/{foreign}/materials/{sourced['id']}").json()["material"] == sourced
            history = client.get(f"/api/pages/{foreign}").json()["messages"]
            assert next(row for row in history if row["id"] == earlier_message["id"])["materials"] == [other]
            assert next(row for row in history if row["id"] == later.json()["view"]["messages"][-1]["id"])["materials"] == [sourced]
            assert client.get(f"/api/pages/{work}/materials/{identity}").json()["content"].encode() == data
