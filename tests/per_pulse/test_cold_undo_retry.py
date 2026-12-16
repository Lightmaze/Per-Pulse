"""A clean Undo conflict must not strand a cold Work in a dead authority owner."""
from test_artifacts import _client, _factory, _page, _approve


def test_cold_undo_retry_keeps_work_usable_with_old_provider_retained(tmp_path, monkeypatch):
    requests = []
    original = 'Completed report.\n'
    following = 'A new decision after Undo.\n'
    factory = _factory(monkeypatch, {
        'WRITE_ORIGINAL': {'path': 'report.txt', 'expected_digest': None, 'content': original},
        'WRITE_FOLLOWING': {'path': 'next.txt', 'expected_digest': None, 'content': following},
    }, requests)
    target = tmp_path / 'workspace' / 'report.txt'
    next_file = tmp_path / 'workspace' / 'next.txt'
    with _client(tmp_path, model_factory=factory, allow_workspace_actions=True) as client:
        work = _page(client, 'WRITE_ORIGINAL')
        old = _approve(client.app.state.pages.execution, work)
        world = client.get('/api/bootstrap').json()['workspaceId']
        assert target.read_text() == original
    target.write_text('Edited by the owner.\n')
    with _client(tmp_path, model_factory=factory, allow_workspace_actions=True) as client:
        assert client.get('/api/bootstrap').json()['workspaceId'] == world
        execution = client.app.state.pages.execution
        kernel = execution._kernel
        retained = []
        original_provider = kernel._provider
        def keep_provider_alive():
            provider = original_provider()
            retained.append(provider)
            return provider
        monkeypatch.setattr(kernel, '_provider', keep_provider_alive)
        endpoint = f'/api/pages/{work}/artifacts/{old}/undo'
        count = len(requests)
        blocked = client.post(endpoint, json={})
        assert blocked.status_code == 409
        assert blocked.json()['error']['code'] == 'artifact_version_changed'
        assert len(retained) == 1
        assert target.read_text() == 'Edited by the owner.\n'
        assert len(requests) == count
        target.write_text(original)
        done = client.post(endpoint, json={})
        assert done.status_code == 200, done.text
        assert done.json()['artifact']['undone']
        assert len(retained) == 2
        assert retained[0] is not retained[1]
        assert not target.exists()
        assert len(requests) == count
        # The same Work keeps its original history and can deliver a new file.
        assert client.post(f'/api/pages/{work}/messages', json={'content':'WRITE_FOLLOWING'}).status_code == 202
        new = _approve(execution, work)
        assert new != old and next_file.read_text() == following
        assert client.post(endpoint, json={}).json()['error']['code'] == 'artifact_already_undone'
        assert next_file.read_text() == following
    with _client(tmp_path, model_factory=None, allow_workspace_actions=True) as client:
        assert client.get('/api/bootstrap').json()['workspaceId'] == world
        artifacts = {a['id']:a for a in client.get(f'/api/pages/{work}').json()['artifacts']}
        assert artifacts[old]['undone'] and not artifacts[new]['undone']
        assert not target.exists() and next_file.read_text() == following
