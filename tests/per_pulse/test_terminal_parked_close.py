"""Finish the original terminal Work across graceful close and cold Image.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
import json
import os
import sqlite3
import threading
import time

from fastapi.testclient import TestClient
import httpx
import pytest

from per_pulse.app import create_app
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter
from pulse_harness.core import TurnStatus
from pulse_system.core.types.models import HarnessTurnState
from pulse_system.product import image
from test_execution import _new_page, _wait


def _usage_factory(monkeypatch, requests):
    monkeypatch.setenv('PER_PULSE_TERMINAL_FIXTURE_KEY', 'synthetic-credential')

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if not any(m['role'] == 'tool' for m in body['messages']):
            delta = {'tool_calls': [{'index': 0, 'id': 'fixture-file', 'type': 'function',
                'function': {'name': 'mutate_file', 'arguments': json.dumps({
                    'path': 'one.txt', 'expected_digest': None,
                    'content': 'Written by one.txt.\n',
                })}}]}
            reason = 'tool_calls'
        else:
            delta = {'content': 'Fixture response from the original page.'}
            reason = 'stop'
        chunks = [
            {'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]},
            {'choices': [{'index': 0, 'delta': {}, 'finish_reason': reason}]},
            {'choices': [], 'usage': {'prompt_tokens': 32, 'completion_tokens': 8, 'total_tokens': 40}},
        ]
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
            content=''.join('data: ' + json.dumps(c) + '\n\n' for c in chunks) + 'data: [DONE]\n\n')

    return lambda _scope: ChatHTTPModelAdapter(
        ChatHTTPConfig('https://fixture.invalid/chat/completions', 'terminal-fixture',
                       credential_env='PER_PULSE_TERMINAL_FIXTURE_KEY'),
        transport=httpx.MockTransport(respond),
    )


@pytest.mark.skipif(os.name != 'posix', reason='cold Image requires POSIX')
@pytest.mark.parametrize('decision', ['allow_once', 'deny'])
@pytest.mark.parametrize('projection', ['parked', 'queued', 'scheduled'])
@pytest.mark.parametrize('posture', [False, True])
def test_terminal_parked_close(tmp_path, monkeypatch, decision, projection, posture):
    home, carried, archive = tmp_path / 'original', tmp_path / 'carried', tmp_path / 'world.zip'
    requests = []
    projection_entered = threading.Event()
    with TestClient(create_app(home, model_factory=_usage_factory(monkeypatch, requests),
                               allow_workspace_actions=True, posture=posture), base_url='http://localhost') as client:
        runtime = client.app.state.pages.runtime
        execution = client.app.state.pages.execution
        world_id = runtime.world_id
        engine = runtime.engine
        if projection == 'parked':
            # Hold only coordinator scheduling, not provider/effect/settlement.
            monkeypatch.setattr(engine, '_resume_ready_parked', lambda: None)
        elif projection == 'scheduled':
            original_resume_one = engine._resume_one

            def hold_projection(*args):
                projection_entered.set()
                deadline = time.monotonic() + 8
                while not engine._shutdown_started:
                    assert time.monotonic() < deadline
                    time.sleep(.005)
                return original_resume_one(*args)

            monkeypatch.setattr(engine, '_resume_one', hold_projection)
        work = _new_page(client)
        waiting = _wait(execution, work, lambda v: any(a['canResolve'] for a in v['pendingActions']))
        action = next(a for a in waiting['pendingActions'] if a['canResolve'])
        turn_id = waiting['turnId']
        deadline = time.monotonic() + 8
        while turn_id not in engine._parked:
            assert time.monotonic() < deadline, 'The original approval must detach.'
            time.sleep(.025)
        queued = []
        if projection == 'queued':
            # Occupy the real executor's workers after the Work has detached.
            # The original short projection is queued, not started. A close
            # must reclaim that exact projection, not cancel it as new work.
            executor = engine._pulse_executor
            ready = threading.Barrier(executor._max_workers + 1)
            queued_ready = threading.Event()

            def occupy_worker():
                ready.wait(timeout=8)
                assert queued_ready.wait(8)
                deadline = time.monotonic() + 8
                while not queued[0].cancelled():
                    assert time.monotonic() < deadline
                    time.sleep(.005)

            blockers = [executor.submit(occupy_worker) for _ in range(executor._max_workers)]
            ready.wait(timeout=8)
        approved = client.post(f'/api/pages/{work}/execution/actions/{action["actionId"]}',
                               json={'decision': decision})
        assert approved.status_code == 200, approved.text
        scope = runtime.kernel_service.store.action_scope_for_session(execution._scope(work), action['actionId'])
        assert runtime.kernel_service.store.get_turn(scope).status is TurnStatus.SUCCEEDED
        if projection == 'scheduled':
            assert projection_entered.wait(5)
        elif projection == 'queued':
            deadline = time.monotonic() + 8
            while turn_id in engine._parked:
                assert time.monotonic() < deadline
                time.sleep(.005)
            with engine._shutdown_lock:
                queued.extend(engine._inflight)
            assert len(queued) == 1 and not queued[0].running() and not queued[0].done()
            queued_ready.set()
        turn = runtime.causal_ledger.get_turn_for_world(turn_id, world_id)
        assert turn.state is HarnessTurnState.RUNNING
        before = client.get(f'/api/pages/{work}/execution').json()
        assert before['status'] == 'working', before
        assert before['canCancel'] is False and not before['pendingActions']
        assert (home / 'workspace/one.txt').exists() == (decision == 'allow_once')
        assert len(requests) == 2
        assert engine._runtime.snapshot()['total_pulses'] == 0
        # Normal app shutdown, no manual release of the parked coordinator.
    if projection == 'queued':
        assert queued[0].cancelled()
        assert all(blocker.result(timeout=1) is None for blocker in blockers)
    budget = engine._runtime.snapshot()
    with sqlite3.connect(home / 'world.db') as db:
        row = db.execute('SELECT state, error_code, error_phase, prompt_accepted FROM harness_turns WHERE id=?', (turn_id,)).fetchone()
        reservation = db.execute('SELECT state, outcome FROM center_reservations WHERE event_id=?', (turn.event_id,)).fetchall()
    with sqlite3.connect(home / 'kernel.db') as db:
        kernel = db.execute('SELECT status FROM turns WHERE turn_id=?', (turn_id,)).fetchone()
    assert row == ('settled', None, None, 1), row
    assert reservation == [('settled', 'succeeded')], reservation
    assert kernel == ('succeeded',)
    assert budget['total_pulses'] == 1
    assert budget['total_input_tokens'] == 64
    assert budget['total_output_tokens'] == 16
    assert image.save(home, archive)['model_calls'] == 0
    assert image.restore(archive, carried)['world_id'] == world_id
    with TestClient(create_app(carried, model_factory=None), base_url='http://localhost') as client:
        view = client.get(f'/api/pages/{work}').json()
        final = next(m for m in reversed(view['messages']) if m['role'] == 'assistant')
        assert final['content'] == 'Fixture response from the original page.'
        returned = client.post(f'/api/pages/{work}/return', json={'content': final['content'], 'messageId': final['id']})
        assert returned.status_code == 201, returned.text
        assert returned.json()['view']['messages'][-1]['sourceMessageId'] == final['id']
        assert (carried / 'workspace/one.txt').exists() == (decision == 'allow_once')
        if decision == 'allow_once':
            assert (carried / 'workspace/one.txt').read_text() == 'Written by one.txt.\n'
    assert len(requests) == 2
