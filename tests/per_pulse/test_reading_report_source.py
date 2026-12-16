"""Versioned native passage reading can support a later sourced Work report.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
Model choices are synthetic; file effects, receipt chronology and Home are native.
"""
import json
import hashlib

import pytest

from per_pulse.service import PageService, PulseSettings
from test_internal_work_organization import WorkFixture, run_event


@pytest.mark.parametrize('mode', ['pinned', 'unpinned', 'late', 'wrong_version', 'find_only', 'read_file'])
def test_versioned_reading_source_report_after_restart(tmp_path, monkeypatch, mode):
    monkeypatch.setenv('P_PULSE_CONTEXT_TOKENS', '64000')
    original = 'Original field notes: café 🌍\n' * 25
    expected = hashlib.sha256(original.encode()).hexdigest() + '\n'

    class Fixture(WorkFixture):
        reading = False

        def handler(self, request):
            if not self.reading:
                return super().handler(request)
            messages = json.loads(request.content)['messages']
            current = max(i for i, m in enumerate(messages) if m['role'] == 'user')
            results = [json.loads(m['content']) for m in messages[current+1:] if m['role'] == 'tool']
            def tool(name, args):
                return self.response(tool=name, arguments=args, sequence=len(results))
            write = {'path': 'derived.txt', 'expected_digest': None, 'content': expected}
            if mode == 'late' and not results:
                return tool('mutate_file', write)
            start = int(mode == 'late')
            if len(results) == start:
                args = {'op': 'open', 'path': 'observations.txt', 'max_chars': 120}
                if mode != 'unpinned':
                    args['expected_digest'] = '0' * 64 if mode == 'wrong_version' else artifact['sha256']
                if mode == 'find_only':
                    args.pop('max_chars'); args.update(op='find', query='field')
                if mode == 'read_file':
                    return tool('read_file', {'path': args['path'], 'expected_digest': args['expected_digest']})
                return tool('reading', args)
            last = results[-1]
            if last['status'] == 'succeeded' and last['output'].get('kind') == 'pulse.reading-passage.v1':
                if last['output']['next']:
                    return tool('reading', {**last['output']['next'], 'max_chars': 120})
                observed = ''.join(x['output']['content'] for x in results[start:] if x['output'].get('kind') == 'pulse.reading-passage.v1')
                assert observed == original
                write['content'] = hashlib.sha256(observed.encode()).hexdigest() + '\n'
            if mode == 'read_file' and len(results) == 1:
                write['content'] = hashlib.sha256(last['output']['content'].encode()).hexdigest() + '\n'
            if not any(x.get('output', {}).get('path') == 'derived.txt' for x in results) and not any(x.get('output', {}).get('report_action_id') for x in results) and last['status'] != 'failed':
                return tool('mutate_file', write)
            if mode == 'wrong_version' and len(results) == 1:
                return tool('mutate_file', write)
            if not any(x.get('output', {}).get('report_action_id') for x in results) and (last['status'] == 'succeeded' or mode == 'wrong_version') and not getattr(self, 'reported', False):
                self.reported = True
                return tool('work', {'op': 'report', 'kind': 'result', 'note': 'Derived field digest.', 'artifact_path': 'derived.txt', 'input_file_work_id': source, 'input_file_artifact_id': artifact['id']})
            self.outcomes = results
            return self.response('Finished synthetic fixture.')

    fixture = Fixture(monkeypatch.setenv)
    def service():
        return PageService(tmp_path, model_factory=fixture.factory, posture=False, allow_workspace_actions=True, auto_apply_edits=True, pulse=PulseSettings(enabled=False))
    def activate(p, created):
        return run_event(p.runtime, p.runtime.causal_ledger.get_event(created['initialMessageId']))
    pages = service()
    try:
        fixture.plan = [('mutate_file', {'path': 'observations.txt', 'expected_digest': None, 'content': original})]
        created = pages.create_page('Original observations', 'Write original observations.')
        source = created['page']['id']; activate(pages, created)
        artifact, = pages.artifacts.snapshot(source)['artifacts']
    finally:
        assert pages.runtime.close().clean
    pages = service()
    try:
        fixture.reading = True
        created = pages.create_page('Derived work', 'Read the original version and deliver its digest.')
        target = created['page']['id']; activate(pages, created)
        assert fixture.reported, fixture.outcomes
        assert (tmp_path / 'workspace' / 'derived.txt').read_text() == expected
        valid = mode in {'pinned', 'read_file'}
        assert (fixture.outcomes[-1]['status'] == 'succeeded') == valid, fixture.outcomes[-1]
        pages.runtime._native_work.drain()
        reports = [r for r in pages.runtime.storage.native_work_requests(limit=32) if r['arguments']['op'] == 'report']
        assert len(reports) == int(valid)
        if valid:
            assert reports[0]['status'] == 'delivered'
            event_id = reports[0]['event_id']
            result, = pages.artifacts.snapshot(target)['artifacts']
    finally:
        assert pages.runtime.close().clean
    pages = service()
    try:
        if valid:
            home = next(m for m in pages.view('home')['messages'] if m['id'] == event_id)
            assert home['inputArtifact']['artifactId'] == artifact['id']
            assert home['reportedArtifact']['artifactId'] == result['id']
            assert pages.artifacts.download(target, result['id'])['content'] == expected.encode()
        else:
            assert not any('Derived field digest.' in m['content'] for m in pages.view('home')['messages'])
    finally:
        assert pages.runtime.close().clean
