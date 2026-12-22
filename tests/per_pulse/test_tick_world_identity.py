"""A stale Home must not start or stop another World's quiet continuation.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
The model is an explicit local HTTP fixture; persistence and runtime are native.
"""
import threading

from test_page_tick import Transport, client_for, eventually, replies, view


def identity(client):
    payload = client.get('/api/bootstrap').json()
    return {'x-per-pulse-world': payload['workspaceId'],
            'x-per-pulse-service-instance': payload['serviceInstanceId']}


def send(client, text):
    assert client.post('/api/pages/home/messages', json={'content': text}).status_code == 202
    eventually(lambda: view(client, 'home'), lambda v: v['page']['status'] == 'idle' and len(replies(v)) == 1)


def test_tick_world_and_instance_fence(tmp_path, monkeypatch):
    a_model, b_model = Transport(monkeypatch), Transport(monkeypatch)
    start, stop = '/api/pages/home/tick', '/api/pages/home/tick/stop'
    with client_for(tmp_path / 'a', model_factory=a_model.factory) as a:
        a_id = identity(a)
        send(a, 'World A private work')
    with client_for(tmp_path / 'b', model_factory=b_model.factory) as b:
        b_id = identity(b)
        assert a_id['x-per-pulse-world'] != b_id['x-per-pulse-world']
        send(b, 'World B private work')
        r = b.post(start, headers=a_id, json={'count': 1})
        print('stale A start into B:', r.status_code)
        assert r.status_code == 409, r.text
        assert r.json()['error']['code'] == 'workspace_changed'
        assert view(b, 'home')['tick'] is None and len(b_model.requests) == 1
        entered, release = threading.Event(), threading.Event()
        def hold():
            entered.set()
            assert release.wait(10)
        b_model.before_reply = hold
        try:
            assert b.post(start, headers=b_id, json={'count': 5}).status_code == 201
            assert entered.wait(10)
            r = b.post(stop, headers=a_id, json={})
            print('stale A stop into B:', r.status_code, 'B run:', view(b, 'home')['tick']['status'])
            assert r.status_code == 409, r.text
            assert view(b, 'home')['tick']['status'] == 'running'
            assert b.post(stop, headers=b_id, json={}).status_code == 200
        finally:
            release.set()
            b_model.before_reply = None
        eventually(lambda: view(b, 'home'), lambda v: v['page']['status'] == 'idle')
        original = view(b, 'home')
        assert original['tick']['status'] == 'stopped'
    with client_for(tmp_path / 'b', model_factory=b_model.factory) as b:
        b2_id = identity(b)
        assert b2_id['x-per-pulse-world'] == b_id['x-per-pulse-world']
        assert b2_id != b_id
        assert replies(view(b, 'home')) == replies(original)
        prior_calls = len(b_model.requests)
        r = b.post(start, headers=b_id, json={'count': 1})
        print('stale B instance start after reopen:', r.status_code)
        assert r.status_code == 409, r.text
        assert r.json()['error']['code'] == 'workspace_changed'
        assert len(b_model.requests) == prior_calls
        assert b.post(start, headers=b2_id, json={'count': 1}).status_code == 201
        eventually(lambda: view(b, 'home'), lambda v: v['tick']['status'] == 'complete')
        assert len(b_model.requests) == prior_calls + 1
        # Deliberate headerless local API remains compatible.
        assert b.post(start, json={'count': 1}).status_code == 201
        eventually(lambda: view(b, 'home'), lambda v: v['tick']['status'] == 'complete')
        assert len(b_model.requests) == prior_calls + 2
        assert [m['content'] for m in view(b, 'home')['messages'] if m['role']=='user'] == ['World B private work']
    with client_for(tmp_path / 'a', model_factory=a_model.factory) as a:
        assert identity(a)['x-per-pulse-world'] == a_id['x-per-pulse-world']
        assert view(a, 'home')['tick'] is None
        assert replies(view(a, 'home')) == ['STEP_1']
        assert len(a_model.requests) == 1
    print('A original history intact; B current and headerless local controls work')
