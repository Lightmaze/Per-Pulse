"""A versioned targeted passage can support a sourced Work deliverable.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
The HTTP choices are synthetic; native observations, files and reports are real.
"""
import hashlib

import pytest

from per_pulse.service import PageService, PulseSettings
from test_internal_work_organization import WorkFixture, run_event


@pytest.mark.parametrize('mode', ['pinned', 'unpinned', 'find_only', 'late', 'changed'])
def test_targeted_passage_report_across_restart(tmp_path, monkeypatch, mode):
    monkeypatch.setenv('P_PULSE_CONTEXT_TOKENS', '64000')
    fixture = WorkFixture(monkeypatch.setenv)
    prefix = 'Unrelated background.\n' * 450
    finding = 'DECISION: the verified field observation is café 🌍.\n'
    original = prefix + finding + 'Further evidence.\n' * 20
    expected = hashlib.sha256(finding.encode()).hexdigest() + '\n'

    def service():
        return PageService(tmp_path, model_factory=fixture.factory, posture=False,
                           allow_workspace_actions=True, auto_apply_edits=True,
                           pulse=PulseSettings(enabled=False))

    def activate(pages, message_id):
        return run_event(pages.runtime, pages.runtime.causal_ledger.get_event(message_id))

    def send(pages, work, text, plan):
        fixture.plan = plan
        activate(pages, pages.send(work, text)['messageId'])
        return fixture.outcomes

    pages = service()
    try:
        fixture.plan = [('mutate_file', {'path': 'long-field.txt', 'expected_digest': None,
                                        'content': original})]
        created = pages.create_page('Field notes', 'Save the original field observations.')
        source = created['page']['id']
        activate(pages, created['initialMessageId'])
        artifact, = pages.artifacts.snapshot(source)['artifacts']
        find = {'op': 'find', 'path': artifact['path'], 'query': 'DECISION:'}
        if mode != 'unpinned':
            find['expected_digest'] = artifact['sha256']
        fixture.plan = [('reading', find)]
        created = pages.create_page('Decision brief', 'Locate the relevant decision in the field notes.')
        target = created['page']['id']
        activate(pages, created['initialMessageId'])
        found = fixture.outcomes[0]['output']
        assert found['matches'][0]['start_char'] == len(prefix)
        follow = ('reading', {'op': 'follow', 'receipt_id': found['receipt_id'],
                              'match_index': 0, 'max_chars': len(finding)})
    finally:
        assert pages.runtime.close().clean

    pages = service()
    try:
        if mode == 'changed':
            (tmp_path / 'workspace' / 'long-field.txt').write_text(original + 'An external edit.\n')
        if mode == 'late':
            outcome, = send(pages, target, 'Save an independent draft before reading.',
                            [('mutate_file', {'path': 'brief.txt', 'expected_digest': None,
                                              'content': 'Independent draft.\n'})])
            assert outcome['status'] == 'succeeded'
        if mode != 'find_only':
            outcome, = send(pages, target, 'Read the located passage after restarting.', [follow])
            if mode == 'changed':
                assert outcome['status'] == 'failed'
                assert outcome['error_code'] == 'reading_source_changed'
            else:
                assert outcome['status'] == 'succeeded', outcome
                assert outcome['output']['content'] == finding
                assert outcome['output']['position']['start_char'] == len(prefix)
                assert outcome['output']['followed_from']['receipt_id'] == found['receipt_id']
                expected = hashlib.sha256(outcome['output']['content'].encode()).hexdigest() + '\n'
        if mode != 'late':
            if mode in {'find_only', 'changed'}:
                expected = 'Independent draft.\n'
            outcome, = send(pages, target, 'Save the selected passage digest or independent draft.',
                            [('mutate_file', {'path': 'brief.txt', 'expected_digest': None,
                                              'content': expected})])
            assert outcome['status'] == 'succeeded', outcome
        else:
            expected = 'Independent draft.\n'
        result, = pages.artifacts.snapshot(target)['artifacts']
        outcome, = send(pages, target, 'Return the brief with its source.',
                        [('work', {'op': 'report', 'kind': 'result', 'note': 'Decision brief.',
                                   'artifact_path': 'brief.txt', 'input_file_work_id': source,
                                   'input_file_artifact_id': artifact['id']})])
        valid = mode == 'pinned'
        assert (outcome['status'] == 'succeeded') == valid, outcome
        pages.runtime._native_work.drain()
        reports = [r for r in pages.runtime.storage.native_work_requests(limit=32)
                   if r['arguments']['op'] == 'report']
        assert len(reports) == int(valid)
        if valid:
            assert reports[0]['status'] == 'delivered'
            event_id = reports[0]['event_id']
    finally:
        assert pages.runtime.close().clean

    pages = service()
    try:
        assert pages.artifacts.download(target, result['id'])['content'] == expected.encode()
        if valid:
            home = next(m for m in pages.view('home')['messages'] if m['id'] == event_id)
            assert home['inputArtifact']['artifactId'] == artifact['id']
            assert home['reportedArtifact']['artifactId'] == result['id']
        else:
            assert not any('Decision brief.' in m['content'] for m in pages.view('home')['messages'])
    finally:
        assert pages.runtime.close().clean
