"""Finish foreground work while one Pulse is live, then resume its sibling.

Explicit synthetic HTTP decisions; native World, Kernel, SQLite and real files.
Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing

from fastapi.testclient import TestClient
import httpx
import pytest

from material_fixture import MaterialFixture
from per_pulse.app import create_app
from per_pulse.service import PulseSettings
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_system.product import image
from test_pulse_integration import client_for, connect, eventually, page, view


@pytest.mark.parametrize("cold_migration", [False, pytest.param(True, marks=pytest.mark.skipif(
    os.name != "posix", reason="cold Image requires POSIX"))])
def test_paused_shutdown_retains_sibling_influence_and_foreground_delivery(tmp_path, monkeypatch, cold_migration):
    monkeypatch.setenv("PER_PULSE_SHUTDOWN_CONTINUITY_KEY", "explicit-synthetic-credential")
    entered, release, aborted = threading.Event(), threading.Event(), threading.Event()
    calls = []
    local_contexts = {}
    lock = threading.Lock()
    evidence = "The north entrance is open; use the north entrance."
    late_reply = "An aborted transport must not publish this late reply."
    foreground_bytes = "# Current work\nComplete the independent checklist.\n"
    resumed_bytes = "# Access brief\n" + evidence + "\n"

    def factory(scope):
        def respond(request):
            messages = json.loads(request.content)["messages"]
            text = json.dumps(messages)
            user_indices = [i for i, row in enumerate(messages) if row["role"] == "user"]
            boundary = user_indices[-1] if user_indices else -1
            task = str(messages[boundary]["content"]) if boundary >= 0 else ""
            # The factory is bound to a session, not a turn. Its turn_id is
            # empty even during native propagation. Route this explicit HTTP
            # fixture using the observed destination session and incoming
            # prompt; the durable causal ledger below checks turn identity.
            with lock:
                for marker in ("INTERRUPTED_READER", "RETAINED_ACCESS_BRIEF"):
                    if task == marker:
                        previous = local_contexts.setdefault(marker, scope.context_id)
                        assert previous == scope.context_id
                calls.append((scope.context_id, task, evidence in text))
                interrupted_turn = (scope.context_id == local_contexts.get("INTERRUPTED_READER")
                                    and task != "INTERRUPTED_READER")
                retained_turn = (scope.context_id == local_contexts.get("RETAINED_ACCESS_BRIEF")
                                 and task != "RETAINED_ACCESS_BRIEF")
            if "PUBLISH_ACCESS_EVIDENCE" in task:
                return MaterialFixture.response(evidence)
            # A delivered Work report is itself a native Home stimulus. It
            # may still need a model turn even while autonomous Pulse is held.
            if task.startswith("Selected update from Work "):
                for filename in ("foreground-checklist.md", "resumed-access.md"):
                    if filename in task:
                        return MaterialFixture.response(f"Received {filename}.")
                raise AssertionError(f"Unexpected Work report: {task!r}")
            if interrupted_turn:
                assert task == evidence, "The native propagation lost its source prompt."
                entered.set()
                if not release.wait(60):
                    return httpx.Response(504, text="Explicit fixture timeout")
                return MaterialFixture.response(late_reply)
            if "FOREGROUND_CHECKLIST" in task:
                path, body = "foreground-checklist.md", foreground_bytes
            elif retained_turn:
                assert task == evidence, "The resumed propagation lost its source prompt."
                path, body = "resumed-access.md", resumed_bytes
            else:
                return MaterialFixture.response("Ready for the next contribution.")
            results = [json.loads(row["content"]) for row in messages[boundary + 1:]
                       if row["role"] == "tool"]
            if not results:
                return MaterialFixture.response(tool="mutate_file", arguments={
                    "path": path, "expected_digest": None, "content": body,
                })
            assert all(result["status"] == "succeeded" for result in results)
            if len(results) == 1:
                return MaterialFixture.response(tool="work", sequence=1, arguments={
                    "op": "report", "kind": "result", "note": "Completed the requested file.",
                    "artifact_path": path,
                })
            return MaterialFixture.response("The requested file is complete.")

        return ChatHTTPModelAdapter(
            ChatHTTPConfig("https://fixture.invalid/chat/completions", "shutdown-continuity-fixture",
                           credential_env="PER_PULSE_SHUTDOWN_CONTINUITY_KEY", max_retries=0),
            transport=httpx.MockTransport(respond),
        )

    settings = PulseSettings(enabled=True, spontaneous_rate=0, check_interval_seconds=.01,
                             refractory_seconds=0, max_background_pulses_per_hour=2,
                             max_propagation_depth=1)
    options = dict(pulse=settings, model_factory=factory, posture=False,
                   allow_workspace_actions=True, auto_apply_edits=True)

    def patch(client, path, body):
        result = client.patch(path, json=body)
        assert result.status_code == 200, result.text
        return result.json()

    def idle(client, work, answer):
        return eventually(lambda: view(client, work),
                          lambda state: state["page"]["status"] == "idle" and any(
                              row["role"] == "assistant" and row["content"] == answer
                              for row in state["messages"]), timeout=15)

    def file_delivery(client, work, path, expected):
        home = eventually(lambda: view(client, "home"), lambda state: any(
            row.get("sourcePageId") == work and
            (row.get("reportedArtifact") or {}).get("path") == path
            for row in state["messages"]), timeout=15)
        card = next(row for row in home["messages"] if row.get("sourcePageId") == work
                    and (row.get("reportedArtifact") or {}).get("path") == path)
        artifact, = client.get(f"/api/pages/{work}/artifacts").json()["artifacts"]
        assert card["reportedArtifact"]["artifactId"] == artifact["id"]
        assert client.get(f"/api/pages/{work}/artifacts/{artifact['id']}/download").content == expected.encode()
        return artifact["id"], card["id"]

    def settled_home_report(client, runtime, report_id, path):
        # The visible file card only proves ingress, not that Home consumed
        # the report. Complete this foreground continuation before measuring
        # whether the paused restart sends any new provider requests.
        event = eventually(lambda: runtime.causal_ledger.get_event(report_id),
                           lambda row: row is not None and row.status.value == "settled", timeout=15)
        assert event.center_id is None
        idle(client, "home", f"Received {path}.")
        with lock:
            assert sum(task.startswith("Selected update from Work ") and path in task
                       for _, task, _ in calls) == 1, calls

    with client_for(tmp_path, **options) as client:
        runtime = client.app.state.pages.runtime
        subject, world = runtime.continuity_engram_id, runtime.world_id
        patch(client, "/api/pulse", {"paused": True})
        source = page(client, "Entrance observation", "Prepare the entrance observation.")
        interrupted = page(client, "Interrupted reading", "INTERRUPTED_READER")
        retained = page(client, "Later access brief", "RETAINED_ACCESS_BRIEF")
        for work in (source, interrupted, retained):
            idle(client, work, "Ready for the next contribution.")
        connect(client, source, interrupted, weight=.9)
        connect(client, source, retained, weight=.9)
        patch(client, f"/api/pulse/contexts/{retained}", {"paused": True})
        sent = client.post(f"/api/pages/{source}/messages", json={"content": "PUBLISH_ACCESS_EVIDENCE"})
        assert sent.status_code == 202, sent.text
        original = idle(client, source, evidence)
        source_result = next(row["id"] for row in original["messages"] if row["content"] == evidence)

        def propagations():
            return runtime.causal_ledger.list_events(kind="propagation", limit=20)

        patch(client, "/api/pulse", {"paused": False})
        try:
            eventually(propagations, lambda events: len(events) == 2)
            assert entered.wait(15), (
                f"The first native propagation did not reach its expected model scope; "
                f"requests={calls!r}, events={propagations()!r}, "
                f"activity={client.get('/api/pulse').json()!r}"
            )
            rows = propagations()
            centers = {work: runtime.world.get_task_front(work).center_id
                       for work in (interrupted, retained)}
            active = next(row for row in rows if row.center_id == centers[interrupted])
            queued = next(row for row in rows if row.center_id == centers[retained])
            assert active.status.value == "running"
            assert queued.status.value == "queued"
            assert active.parent_event_id == queued.parent_event_id == source_result
            assert client.get("/api/pulse").json()["budget"]["used"] == 2

            # Pause only new activity. The other Work remains in a real
            # provider request while the person completes their own file.
            patch(client, "/api/pulse", {"paused": True})
            foreground = page(client, "Current checklist", "FOREGROUND_CHECKLIST")
            idle(client, foreground, "The requested file is complete.")
            output, report_id = file_delivery(client, foreground, "foreground-checklist.md", foreground_bytes)
            settled_home_report(client, runtime, report_id, "foreground-checklist.md")
            written = tmp_path / "workspace" / "foreground-checklist.md"
            mtime = written.stat().st_mtime_ns
            assert not release.is_set()
            assert runtime.causal_ledger.get_event(active.id).status.value == "running"
            assert runtime.causal_ledger.get_event(queued.id).status.value == "queued"

            # Let native abort persist the cancellation before the synthetic
            # transport returns. Do not synthesize a terminal causal event,
            # remove the lease, or force a new execution context.
            original_abort = runtime.harness.abort
            def cooperative_abort(engram_id):
                try:
                    return original_abort(engram_id)
                finally:
                    aborted.set()
                    release.set()
            with monkeypatch.context() as patcher:
                patcher.setattr(runtime.harness, "abort", cooperative_abort)
                client.portal.call(runtime.stop)
                shutdown = runtime.close(timeout=10)
                assert aborted.is_set()
                assert shutdown.physical_exit_proven, shutdown.to_dict()
                assert shutdown.owner_lease.value == "released", shutdown.to_dict()
        finally:
            release.set()

    with lock:
        before = len(calls)
    original_home = tmp_path
    original_file = written
    original_mtime = mtime
    if cold_migration:
        def rows(home, db, query, parameters=()):
            with closing(sqlite3.connect((home / db).as_uri() + "?mode=ro", uri=True)) as conn:
                return conn.execute(query, parameters).fetchall()
        history = rows(tmp_path, "world.db", "SELECT id,error_code,error_phase,prompt_accepted FROM harness_turns WHERE state='uncertain'")
        assert len(history) == 1
        turn, code, phase, accepted = history[0]
        assert (code, phase, accepted) == ("lease_fenced", "kernel", 1)
        assert rows(tmp_path, "kernel.db", "SELECT status FROM turns WHERE turn_id=?", (turn,)) == [("cancelled",)]
        assert rows(tmp_path, "world.db", "SELECT state FROM runtime_leases WHERE scope='pulse_world'") == [("released",)]
        source_bytes = {name: (tmp_path / name).read_bytes() for name in ("world.db", "kernel.db")}
        with pytest.raises(image.ImageError, match="unsettled native turns"):
            image.save(tmp_path, tmp_path.parent / (tmp_path.name + "-default.zip"))
        faults = [
            ("wrong-phase", "world.db", "UPDATE harness_turns SET error_phase='transport' WHERE state='uncertain'", "settled process recovery"),
            ("unaccepted", "world.db", "UPDATE harness_turns SET prompt_accepted=0 WHERE state='uncertain'", "settled process recovery"),
            ("failed-kernel", "kernel.db", "UPDATE turns SET status='failed' WHERE turn_id=?", "matching cancelled Kernel"),
            ("foreign-context", "kernel.db", "UPDATE turns SET context_id='work:other' WHERE turn_id=?", "matching cancelled Kernel"),
            ("uncertain-effect", "kernel.db", "UPDATE actions SET status='uncertain'", "unfinished actions"),
        ]
        for name, db, statement, reason in faults:
            broken = tmp_path.parent / (tmp_path.name + "-" + name)
            shutil.copytree(tmp_path, broken)
            with closing(sqlite3.connect(broken / db)) as conn, conn:
                assert conn.execute(statement, (turn,) if "?" in statement else ()).rowcount > 0
            refused = broken.with_suffix(".zip")
            with pytest.raises(image.ImageError, match=reason):
                image.save(broken, refused, include_recovered_history=True)
            assert not refused.exists()
        # Preserve the interrupted turn as history; do not replay it.
        archive = tmp_path.parent / (tmp_path.name + "-cold.zip")
        migrated = tmp_path.parent / (tmp_path.name + "-restored")
        saved = image.save(tmp_path, archive, include_recovered_history=True)
        assert saved["model_calls"] == 0 and saved["retained_uncertain_turns"] == [turn]
        assert image.inspect(archive)["retained_uncertain_turns"] == [turn]
        restored = image.restore(archive, migrated)
        assert restored["world_id"] == world and restored["retained_uncertain_turns"] == [turn]
        assert all((original_home / name).read_bytes() == data for name, data in source_bytes.items())
        tmp_path = migrated
        written = tmp_path / "workspace" / "foreground-checklist.md"
        assert written.read_bytes() == foreground_bytes.encode()
        mtime = written.stat().st_mtime_ns
        assert not (original_home / "workspace" / "resumed-access.md").exists()
    # A plain restart or cold migration restores the original user policy.
    with TestClient(create_app(tmp_path, **options), base_url="http://localhost") as client:
        runtime = client.app.state.pages.runtime
        assert (runtime.world_id, runtime.continuity_engram_id) == (world, subject)
        state = client.get("/api/pulse").json()
        assert state["paused"] and state["budget"]["used"] == 2
        assert runtime.causal_ledger.get_event(queued.id).status.value == "queued"
        assert runtime.causal_ledger.get_event(active.id).status.value not in {"queued", "running"}
        assert all(row["content"] != late_reply for row in view(client, interrupted)["messages"])
        assert file_delivery(client, foreground, "foreground-checklist.md", foreground_bytes) == (output, report_id)
        assert written.stat().st_mtime_ns == mtime
        assert next(row["id"] for row in view(client, source)["messages"] if row["content"] == evidence) == source_result
        time.sleep(.1)
        with lock:
            assert len(calls) == before, f"Unexpected requests after paused restart: {calls[before:]!r}"
        patch(client, f"/api/pulse/contexts/{retained}", {"paused": False})
        assert runtime.causal_ledger.get_event(queued.id).status.value == "queued"
        patch(client, "/api/pulse", {"paused": False})
        idle(client, retained, "The requested file is complete.")
        resumed_output, resumed_report = file_delivery(client, retained, "resumed-access.md", resumed_bytes)
        settled_home_report(client, runtime, resumed_report, "resumed-access.md")
        assert runtime.causal_ledger.get_event(queued.id).status.value == "settled"
        visible = next(row for row in view(client, retained)["messages"] if row["id"] == queued.id)
        assert visible["sourcePageId"] == source and visible["sourceMessageId"] == source_result
        assert client.get("/api/pulse").json()["budget"]["used"] == 2
        assert written.stat().st_mtime_ns == mtime
        with lock:
            assert not any(context == local_contexts["INTERRUPTED_READER"]
                           for context, _, _ in calls[before:])
            assert any(context == local_contexts["RETAINED_ACCESS_BRIEF"] and has_evidence
                       for context, _, has_evidence in calls[before:])

    with lock:
        before_final_restart = len(calls)
    with TestClient(create_app(tmp_path, **options), base_url="http://localhost") as client:
        assert file_delivery(client, retained, "resumed-access.md", resumed_bytes) == (resumed_output, resumed_report)
        assert file_delivery(client, foreground, "foreground-checklist.md", foreground_bytes) == (output, report_id)
        assert written.stat().st_mtime_ns == mtime
        assert client.get("/api/pulse").json()["budget"]["used"] == 2

    with lock:
        assert not any(task.startswith("Selected update from Work ") or
                       context == local_contexts["INTERRUPTED_READER"]
                       for context, task, _ in calls[before_final_restart:]), calls[before_final_restart:]

    if cold_migration:
        assert original_file.stat().st_mtime_ns == original_mtime
        assert original_file.read_bytes() == foreground_bytes.encode()
        assert not (original_home / "workspace" / "resumed-access.md").exists()
        assert all((original_home / name).read_bytes() == data for name, data in source_bytes.items())
