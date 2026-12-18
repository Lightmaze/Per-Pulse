"""A native approval is complete only after its World result can be reopened.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
import os
import threading
import time

from fastapi.testclient import TestClient
import pytest

from per_pulse.app import create_app
from pulse_harness.core import TurnStatus
from pulse_system.core.types.models import HarnessTurnState
from pulse_system.product import image
from test_execution import _factory, _new_page, _wait


@pytest.mark.skipif(os.name != 'posix', reason='cold Image requires POSIX')
@pytest.mark.parametrize('decision', ['allow_once', 'deny'])
def test_native_approval_delivery_status_survives_cold_reopen(tmp_path, monkeypatch, decision):
    home, carried, archive = tmp_path / 'original', tmp_path / 'carried', tmp_path / 'world.zip'
    requests = []
    release = threading.Event()
    with TestClient(create_app(home, model_factory=_factory(monkeypatch, requests),
                               allow_workspace_actions=True), base_url='http://localhost') as client:
        runtime = client.app.state.pages.runtime
        execution = client.app.state.pages.execution
        world_id = runtime.world_id
        original_resume = runtime.engine._resume_ready_parked

        # Delay only coordinator scheduling, not provider output, Kernel
        # commits, effect admission, World settlement or shutdown behavior.
        def hold_resume():
            if release.is_set():
                original_resume()

        monkeypatch.setattr(runtime.engine, '_resume_ready_parked', hold_resume)
        try:
            work = _new_page(client)
            waiting = _wait(execution, work, lambda v: any(a['canResolve'] for a in v['pendingActions']))
            action = next(a for a in waiting['pendingActions'] if a['canResolve'])
            turn_id = waiting['turnId']
            deadline = time.monotonic() + 8
            while turn_id not in runtime.engine._parked:
                assert time.monotonic() < deadline, 'The original approval must detach.'
                time.sleep(.025)
            approved = client.post(f'/api/pages/{work}/execution/actions/{action["actionId"]}',
                                   json={'decision': decision})
            assert approved.status_code == 200, approved.text
            scope = runtime.kernel_service.store.action_scope_for_session(execution._scope(work), action['actionId'])
            assert runtime.kernel_service.store.get_turn(scope).status is TurnStatus.SUCCEEDED
            assert runtime.causal_ledger.get_turn_for_world(turn_id, world_id).state is HarnessTurnState.RUNNING
            before = client.get(f'/api/pages/{work}/execution').json()
            assert before['status'] == 'working', before
            assert before['canCancel'] is False and not before['pendingActions']
            assert (home / 'workspace/one.txt').exists() == (decision == 'allow_once')
            assert len(requests) == 2
        finally:
            release.set()
        # No private World polling is needed by the caller after the fix.
        _wait(execution, work, lambda v: v['status'] == 'idle' and v['turnId'] == turn_id)
        assert runtime.causal_ledger.get_turn_for_world(turn_id, world_id).state is HarnessTurnState.SETTLED
        view = client.get(f'/api/pages/{work}').json()
        final = next(m for m in reversed(view['messages']) if m['role'] == 'assistant')
        returned = client.post(f'/api/pages/{work}/return', json={'content': final['content'], 'messageId': final['id']})
        assert returned.status_code == 201, returned.text
        source_id = returned.json()['view']['messages'][-1]['sourceMessageId']
        assert source_id == final['id']
    assert image.save(home, archive)['model_calls'] == 0
    assert image.restore(archive, carried)['world_id'] == world_id
    with TestClient(create_app(carried, model_factory=None), base_url='http://localhost') as client:
        assert client.get('/api/bootstrap').json()['workspaceId'] == world_id
        assert any(m['id'] == source_id for m in client.get(f'/api/pages/{work}').json()['messages'])
        assert any(m.get('sourceMessageId') == source_id for m in client.get('/api/pages/home').json()['messages'])
        assert (carried / 'workspace/one.txt').exists() == (decision == 'allow_once')
        if decision == 'allow_once':
            assert (carried / 'workspace/one.txt').read_text() == 'Written by one.txt.\n'
    assert len(requests) == 2
