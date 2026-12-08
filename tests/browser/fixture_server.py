"""Synthetic provider server used only for this sprint's browser checks."""
import json
import hashlib
import os
import re
from pathlib import Path
import tempfile
import threading

import httpx
import uvicorn

from per_pulse.app import create_app
from pulse_harness.adapters.chat_http import ChatHTTPConfig, ChatHTTPModelAdapter

os.environ['PER_PULSE_QA_KEY'] = 'synthetic-test-credential'
configured_state = os.environ.get('PER_PULSE_QA_DATA_DIR')
temporary = None if configured_state else tempfile.TemporaryDirectory(prefix='per-pulse-browser-')
state = Path(configured_state or temporary.name)
release = threading.Event()
entered = threading.Event()
requests = []
request_traces = []
return_entered = threading.Event()
return_release = threading.Event()
before = 'Draft heading.\npassword=abc\nOrdinary report content.\n'
literal_before = 'Draft heading.\n[REDACTED] is literal source text.\n'
large_before = 'DRAFT ' + 'An explicitly synthetic long report. ' * 1_400 + '\n'
rewrite_before = 'Original report.\n'
rewrite_after = 'A complete rewritten line: "quoted", café and source text.\r\n' * 4_000
document_name = 'field-note-\u6e90.md'
document = '''# A field note

This **confirmed file** keeps its source available for later work.

## Observe, then decide

1. Open the original material.
2. Keep the observation separate from its interpretation.

> A successful file write confirms the effect, not the quality of its argument.

| Source | Observation | Interpretation | Version | Context | Next step |
| --- | --- | --- | --- | --- | --- |
| Field notes | The page is readable | Test a second case | Original | Reading | Review |

[A source](https://example.org/source)
[An inert executable link](javascript:alert(1))
[A relative file](../private-note.md)

![A diagram described without fetching it](https://remote.invalid/unexpected-source-image.png)

<script>window.rawDocumentRuns = true</script>

```html
<strong>This code stays literal.</strong>
```
'''
document_revision = '# A later version\n\nPRIVATE_LATER_WORK_RESULT belongs to its own original receipt.\n'
(state / 'workspace').mkdir(exist_ok=True)
for filename, content in [('redacted.txt', before), ('literal-markers.txt', literal_before), ('large-report.txt', large_before),
                          ('rewritten-report.txt', rewrite_before)]:
    if not (state / 'workspace' / filename).exists():
        (state / 'workspace' / filename).write_bytes(content.encode('utf-8'))
download_name = 'Café 100% 文本.txt'
download_before = '\ufeffDRAFT\r\n' + 'A fixture line: café 文本.\r\n' * 1400
if not (state / 'workspace' / download_name).exists():
    (state / 'workspace' / download_name).write_bytes(download_before.encode('utf-8'))

def handler(request):
    body = json.loads(request.content)
    requests.append(body)
    # Match Anthropic's real schema rejection, including native runtime tools.
    for tool in body.get('tools', []):
        schema = tool['function']['parameters']
        if any(key in schema for key in ('oneOf', 'anyOf', 'allOf')):
            return httpx.Response(400, json={'error': {'message': 'Unsupported root tool schema composition'}})
    messages = body['messages']
    text = json.dumps(messages)
    current_user = next((m for m in reversed(messages) if m.get('role') == 'user'), {})
    current_text = json.dumps(current_user.get('content', ''))
    has_tool = any(m.get('role') == 'tool' for m in messages)
    # A real native failed Work is needed alongside approval holds: the
    # foreground admission limit must not be bypassed by synthetic statuses.
    if 'FAIL_FOR_REVIEW' in current_text:
        return httpx.Response(400, headers={'content-type': 'application/json'},
                              json={'error': {'message': 'Explicit synthetic provider rejection'}})
    if 'FAIL_AFTER_TOOL' in text and has_tool:
        return httpx.Response(500, headers={'content-type': 'application/json'},
                              json={'error': {'message': 'Explicit synthetic provider failure after the tool'}})
    if 'SLOW_AFTER_APPROVAL' in text and has_tool:
        entered.set()
        release.wait(30)
    if 'FROM_CONFIRMED_DOCUMENT' in text:
        current = messages[max(i for i, m in enumerate(messages) if m['role'] == 'user'):]
        tools = [m for m in current if m['role'] == 'tool']
        assert 'per-pulse.material-references.v1' in json.dumps(current), 'first model decision must receive the attached original'
        if not tools:
            delta = {'tool_calls': [{'index': 0, 'id': 'new-work-read', 'type': 'function', 'function': {
                'name': 'reading', 'arguments': json.dumps({
                    'op': 'open', 'path': document_name, 'max_chars': 4096,
                }),
            }}]}
            finish = 'tool_calls'
        elif len(tools) == 1:
            read = json.loads(tools[0]['content'])
            assert read['status'] == 'succeeded', read
            assert 'This **confirmed file**' in read['output']['content']
            delta = {'tool_calls': [{'index': 0, 'id': 'new-work-result', 'type': 'function', 'function': {
                'name': 'mutate_file', 'arguments': json.dumps({
                    'path': 'continued-field-note.md', 'expected_digest': None,
                    'content': '# Continued source\\n\\n' + read['output']['content'],
                }),
            }}]}
            finish = 'tool_calls'
        else:
            delta = {'content': 'Synthetic fixture: continued the verified source into a new file.'}
            finish = 'stop'
    elif not has_tool and 'WRITE_' in text:
        name = 'slow.txt' if 'SLOW_AFTER_APPROVAL' in text else 'declined.txt' if 'WRITE_DECLINE' in text else 'approved.txt'
        arguments = {'path': name, 'expected_digest': None, 'content': 'A real file from a synthetic model fixture.\n'}
        pending_review = re.search(r'WRITE_PENDING_REVIEW_(\d+)', current_text)
        if pending_review:
            index = pending_review.group(1)
            arguments = {
                'path': f'pending-review-{index}.txt', 'expected_digest': None,
                'content': f'Confirmed review {index}.\n',
            }
        if 'WRITE_LITERAL_MARKER' in text:
            arguments = {'path': 'literal-markers.txt', 'expected_digest': hashlib.sha256(literal_before.encode()).hexdigest(), 'patch': {'edits': [{'old': 'Draft heading.', 'new': 'Final heading.'}]}}
        elif 'WRITE_REDACTED' in text:
            arguments = {'path': 'redacted.txt', 'expected_digest': hashlib.sha256(before.encode()).hexdigest(), 'patch': {'edits': [{'old': 'Draft heading.', 'new': 'Final heading.'}]}}
        if 'WRITE_LARGE' in text:
            arguments = {'path': 'large-report.txt', 'expected_digest': hashlib.sha256(large_before.encode()).hexdigest(), 'patch': {'edits': [{'old': 'DRAFT', 'new': 'FINAL'}]}}
        if 'WRITE_REWRITE' in text:
            arguments = {'path': 'rewritten-report.txt', 'expected_digest': hashlib.sha256(rewrite_before.encode()).hexdigest(), 'content': rewrite_after}
        if 'WRITE_DOCUMENT' in text:
            arguments = {'path': document_name, 'expected_digest': None, 'content': document}
        if 'WRITE_DOCUMENT_REVISION' in text:
            arguments = {'path': document_name, 'expected_digest': hashlib.sha256(document.encode()).hexdigest(), 'content': document_revision}
        if 'WRITE_DOWNLOAD' in text:
            arguments = {'path': download_name, 'expected_digest': hashlib.sha256(download_before.encode()).hexdigest(), 'patch': {'edits': [{'old': 'DRAFT', 'new': 'FINAL'}]}}
        if 'WRITE_DOWNLOAD_REVISION' in text:
            final = download_before.replace('DRAFT', 'FINAL', 1)
            arguments = {'path': download_name, 'expected_digest': hashlib.sha256(final.encode()).hexdigest(),
                         'content': 'Verified revised report.\n'}
        if 'WRITE_HTML' in text:
            arguments = {'path': 'preview.html', 'expected_digest': None, 'content': '<!doctype html><script>fetch("/__fixture/should-not-run")</script><p>Explicit synthetic HTML result.</p>'}
        delta = {'tool_calls': [{'index': 0, 'id': 'fixture-file', 'type': 'function', 'function': {
            'name': 'mutate_file', 'arguments': json.dumps(arguments)
        }}]}
        finish = 'tool_calls'
    else:
        delta = {'content': 'Synthetic model fixture: this page has finished its turn.'}
        finish = 'stop'
    chunks = [{'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}], 'usage': None},
              {'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}], 'usage': None},
              {'choices': [], 'usage': {'prompt_tokens': 120, 'completion_tokens': 8, 'total_tokens': 128}}]
    # Exercise standard CR-only framing and a leading BOM through the browser's
    # approval, file effect, tool continuation and source-return journey.
    stream = '\ufeff' + ''.join('data: ' + json.dumps(c) + '\r\r' for c in chunks) + 'data: [DONE]\r\r'
    return httpx.Response(200, headers={'content-type':'text/event-stream'}, content=stream)

def scoped_transport(request, scope):
    # Observe at the physical transport boundary, independently of the
    # scenario handler. Shared browser scenarios replace handler(request)
    # and may delegate to the original one-argument handler.
    messages = json.loads(request.content)['messages']
    current_user = next((m for m in reversed(messages) if m.get('role') == 'user'), {})
    current_text = json.dumps(current_user.get('content', ''))
    # Test-only request identity; never copy the whole prompt into the trace.
    trace = {'contextId': scope.context_id, 'sessionId': scope.session_id,
             'currentUserSha256': hashlib.sha256(current_text.encode()).hexdigest(),
             'workspaceStatusReturn': 'WORKSPACE_STATUS_RETURN' in current_text}
    try:
        runtime = app.state.pages.runtime
        active = runtime.harness._provider_parent_scope(scope)
        trace['turnId'] = active.turn_id
        turn = runtime.causal_ledger.get_turn(active.turn_id)
        event = runtime.causal_ledger.get_event(turn.event_id) if turn else None
        if event is not None:
            trace.update(eventId=event.id, eventKind=event.kind.value,
                         eventSource=event.source.value, eventStatus=event.status.value)
    except Exception as exc:
        # A diagnostic read must not change the fixture's provider response.
        trace['scopeObservationError'] = type(exc).__name__
    request_traces.append(trace)
    if trace['workspaceStatusReturn']:
        return_entered.set()
        if not return_release.wait(30):
            raise RuntimeError('Workspace-status return was never released by the browser')
    return handler(request)


def factory(scope):
    return ChatHTTPModelAdapter(ChatHTTPConfig('https://fixture.invalid/chat/completions', 'synthetic-browser-fixture', credential_env='PER_PULSE_QA_KEY'), transport=httpx.MockTransport(lambda request: scoped_transport(request, scope)))

app = create_app(state, model_factory=factory, allow_workspace_actions=True)

@app.get('/__fixture/status')
def status():
    return {'requests': len(requests), 'entered': entered.is_set(),
            'returnEntered': return_entered.is_set(), 'requestTrace': list(request_traces), 'files': sorted(p.name for p in (state / 'workspace').glob('*.txt')),
            'document': {'path': document_name, 'content': document, 'sha256': hashlib.sha256(document.encode()).hexdigest(),
                         'revision': document_revision}}

@app.get('/__fixture/release')
def unblock():
    release.set()
    return {'released': True}

@app.get('/__fixture/release-return')
def unblock_return():
    return_release.set()
    return {'released': True}

@app.post('/__fixture/replace-download')
def replace_download():
    (state / 'workspace' / download_name).write_text('PRIVATE_LATER_WRITER: a different version.\n')
    return {'replaced': True}

# Put fixture routes before the frontend catch-all, only in this test server.
fixture_routes = app.router.routes[-4:]
del app.router.routes[-4:]
frontend_index = next(i for i, route in enumerate(app.router.routes) if getattr(route, 'path', None) == '/{route:path}')
app.router.routes[frontend_index:frontend_index] = fixture_routes

if __name__ == '__main__':
    uvicorn.run(app, host='127.0.0.1', port=int(os.environ.get('PER_PULSE_QA_PORT', '8146')), log_level='warning')
