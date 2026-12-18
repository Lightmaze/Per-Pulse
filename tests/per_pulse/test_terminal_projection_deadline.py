"""An overdue terminal projection must not extend its publication authority.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
import json
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from per_pulse.app import create_app
from per_pulse.service import PageService
from pulse_harness.core import TurnStatus
from pulse_system.core.types import RuntimeLeaseState
from pulse_system.service.runtime import ServiceError
from pulse_system.substrate.storage import Storage
from test_execution import _new_page, _wait
from test_terminal_parked_close import _usage_factory


@pytest.mark.parametrize('projection', ['parked', 'scheduled'])
@pytest.mark.parametrize('boundary', ['before_guard', 'inside_projection'])
def test_terminal_projection_deadline(tmp_path, monkeypatch, projection, boundary):
    requests = []
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    kernel_closed = threading.Event()
    store = None
    with TestClient(create_app(tmp_path, model_factory=_usage_factory(monkeypatch, requests),
                               allow_workspace_actions=True, posture=True), base_url='http://localhost') as client:
        runtime = client.app.state.pages.runtime
        engine = runtime.engine
        execution = client.app.state.pages.execution
        method = 'resume_parked_turn' if boundary == 'before_guard' else '_project_terminal'
        original = getattr(runtime.harness, method)
        original_store_close = runtime.kernel_service.store.close

        def observe_store_close():
            original_store_close()
            kernel_closed.set()

        monkeypatch.setattr(runtime.kernel_service.store, 'close', observe_store_close)
        if projection == 'parked':
            monkeypatch.setattr(engine, '_resume_ready_parked', lambda: None)

        def hold(*args, **kwargs):
            if boundary == 'inside_projection' and not kwargs.get('parked_projection'):
                return original(*args, **kwargs)
            entered.set()
            try:
                assert release.wait(12), 'Release the original terminal projection.'
                return original(*args, **kwargs)
            finally:
                finished.set()

        monkeypatch.setattr(runtime.harness, method, hold)
        work = _new_page(client)
        waiting = _wait(execution, work, lambda v: any(a['canResolve'] for a in v['pendingActions']))
        action = next(a for a in waiting['pendingActions'] if a['canResolve'])
        turn_id = waiting['turnId']
        deadline = time.monotonic() + 8
        while turn_id not in engine._parked:
            assert time.monotonic() < deadline
            time.sleep(.025)
        response = client.post(f'/api/pages/{work}/execution/actions/{action["actionId"]}', json={'decision': 'allow_once'})
        assert response.status_code == 200, response.text
        scope = runtime.kernel_service.store.action_scope_for_session(execution._scope(work), action['actionId'])
        assert runtime.kernel_service.store.get_turn(scope).status is TurnStatus.SUCCEEDED
        assert (tmp_path / 'workspace/one.txt').read_text() == 'Written by one.txt.\n'
        assert len(requests) == 2
        if projection == 'scheduled':
            assert entered.wait(5)
        try:
            client.portal.call(runtime.stop)
            start = time.monotonic()
            report = runtime.close(timeout=.5)
            elapsed = time.monotonic() - start
            assert entered.is_set(), 'Close must attempt to settle the original projection.'
            assert elapsed < 2, elapsed
            assert not report.physical_exit_proven, report.to_dict()
            assert report.owner_lease.value == 'release_pending', report.to_dict()
            assert not finished.is_set()
            if boundary == 'inside_projection':
                assert not kernel_closed.is_set(), 'The entered projection still owns its native store.'
            store = Storage(tmp_path / 'world.db')
            lease = store.get_runtime_lease()
            assert lease.state is RuntimeLeaseState.ACTIVE
            with pytest.raises(ServiceError) as conflict:
                PageService(tmp_path, model_factory=None)
            assert conflict.value.error == 'runtime_lease_conflict'
            assert store.get_runtime_lease().epoch == lease.epoch
        finally:
            release.set()
        assert finished.wait(5)
        assert kernel_closed.wait(5)
        deadline = time.monotonic() + 5
        while store.get_runtime_lease().state is not RuntimeLeaseState.RELEASED:
            assert time.monotonic() < deadline, 'Deferred finalizer must release original lease.'
            time.sleep(.025)
        store.close()
        assert runtime.close().to_dict() == report.to_dict()
    with sqlite3.connect(tmp_path / 'world.db') as db:
        row = db.execute('SELECT state FROM harness_turns WHERE id=?', (turn_id,)).fetchone()
        assert row != ('settled',), row
    with TestClient(create_app(tmp_path, model_factory=None), base_url='http://localhost') as client:
        messages = client.get(f'/api/pages/{work}').json()['messages']
        assert not any(m['role'] == 'assistant' and m['content'] == 'Fixture response from the original page.' for m in messages)
        assert (tmp_path / 'workspace/one.txt').read_text() == 'Written by one.txt.\n'
    assert len(requests) == 2


def test_terminal_projection_cannot_publish_after_epoch_takeover(tmp_path, monkeypatch):
    """Advance the lease clock at actual SQLite acquisition, not the publication guard."""
    from pulse_system.core.types import RuntimeLeaseLostError

    requests = []
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    store = None
    with TestClient(create_app(tmp_path, model_factory=_usage_factory(monkeypatch, requests),
                               allow_workspace_actions=True, posture=True), base_url='http://localhost') as client:
        runtime = client.app.state.pages.runtime
        engine = runtime.engine
        execution = client.app.state.pages.execution
        original = runtime.harness._project_terminal

        def hold(*args, **kwargs):
            if not kwargs.get('parked_projection'):
                return original(*args, **kwargs)
            entered.set()
            try:
                assert release.wait(10)
                return original(*args, **kwargs)
            finally:
                finished.set()

        monkeypatch.setattr(runtime.harness, '_project_terminal', hold)
        work = _new_page(client)
        waiting = _wait(execution, work, lambda v: any(a['canResolve'] for a in v['pendingActions']))
        action = next(a for a in waiting['pendingActions'] if a['canResolve'])
        turn_id = waiting['turnId']
        deadline = time.monotonic() + 8
        while turn_id not in engine._parked:
            assert time.monotonic() < deadline
            time.sleep(.025)
        response = client.post(f'/api/pages/{work}/execution/actions/{action["actionId"]}', json={'decision': 'allow_once'})
        assert response.status_code == 200, response.text
        assert entered.wait(5)
        assert len(requests) == 2
        assert (tmp_path / 'workspace/one.txt').read_text() == 'Written by one.txt.\n'
        store = Storage(tmp_path / 'world.db')
        try:
            prior = store.get_runtime_lease()
            successor = store.acquire_runtime_lease('fixture-successor', now=prior.expires_at, ttl_sec=30)
            assert successor.epoch == prior.epoch + 1
            with pytest.raises(RuntimeLeaseLostError):
                runtime._lease_keeper.assert_owned()
            assert runtime._runtime_lease_lost.is_set()
        finally:
            release.set()
        assert finished.wait(5)
        client.portal.call(runtime.stop)
        report = runtime.close(timeout=2)
        assert engine.wait_for_shutdown_drain(5)
        assert store.get_runtime_lease() == successor, 'Stale owner cannot release replacement epoch.'
        assert not report.clean
        with sqlite3.connect(tmp_path / 'world.db') as db:
            row = db.execute('SELECT state FROM harness_turns WHERE id=?', (turn_id,)).fetchone()
            assert row == ('running',), row
        store.release_runtime_lease(successor.owner_id, successor.epoch, now=successor.acquired_at)
        store.close()
    with TestClient(create_app(tmp_path, model_factory=None), base_url='http://localhost') as client:
        messages = client.get(f'/api/pages/{work}').json()['messages']
        assert not any(m['role'] == 'assistant' and m['content'] == 'Fixture response from the original page.' for m in messages)
        assert (tmp_path / 'workspace/one.txt').read_text() == 'Written by one.txt.\n'
    assert len(requests) == 2
