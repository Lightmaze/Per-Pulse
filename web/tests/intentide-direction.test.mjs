import test from 'node:test';
import assert from 'node:assert/strict';
import { directionEdit, directionLength, directionEventText, DIRECTION_LIMIT } from '../src/intentide/directionState.ts';
import { HttpError, request } from '../src/intentide/api.ts';

// Two clients may edit the same durable direction. A poll or conflict response
// must never silently move the draft's expected version to the newer value.
test('a conflicting edit retains both draft and original expected version until review', () => {
  let draft = directionEdit(null, { type: 'open', direction: { text: 'Read the sources.', version: 4 } });
  draft = directionEdit(draft, { type: 'change', text: 'Compare the sources and write a note.' });
  draft = directionEdit(draft, { type: 'conflict' });
  assert.equal(draft.text, 'Compare the sources and write a note.');
  assert.equal(draft.expectedVersion, 4);
  assert.equal(draft.conflicted, true);
  const unchanged = directionEdit(draft, { type: 'review', current: { text: 'Read the sources.', version: 4 }, keepDraft: true });
  assert.equal(unchanged.conflicted, true, 'review cannot clear a conflict before the newer direction arrives');
  const reviewed = directionEdit(draft, { type: 'review', current: { text: 'Focus on one source.', version: 5 }, keepDraft: true });
  assert.equal(reviewed.expectedVersion, 5);
  assert.equal(reviewed.text, draft.text);
  assert.equal(reviewed.conflicted, false);
});

test('using the current direction explicitly replaces the local draft', () => {
  const draft = { text: 'Local text', expectedVersion: 2, conflicted: true };
  assert.deepEqual(directionEdit(draft, { type: 'review', current: { text: 'Remote text', version: 3 }, keepDraft: false }), {
    text: 'Remote text', expectedVersion: 3, conflicted: false,
  });
});

test('a conflicting clear remains an empty draft and cancelling performs no replacement', () => {
  let draft = directionEdit(null, { type: 'open', direction: { text: '', version: 8 } });
  draft = directionEdit(draft, { type: 'conflict' });
  const reviewed = directionEdit(draft, { type: 'review', current: { text: 'New remote direction', version: 9 }, keepDraft: true });
  assert.equal(reviewed.text, '');
  assert.equal(reviewed.expectedVersion, 9);
  assert.equal(directionEdit(reviewed, { type: 'close' }), null);
});

test('the direction limit counts Unicode characters as the backend does', () => {
  assert.equal(directionLength('读🌊'), 2);
  assert.equal(directionLength('🌊'.repeat(DIRECTION_LIMIT)), DIRECTION_LIMIT);
  assert.equal(directionLength('a'.repeat(DIRECTION_LIMIT + 1)), DIRECTION_LIMIT + 1);
});

test('journal direction summaries distinguish clearing and keep long user text bounded', () => {
  assert.equal(directionEventText(''), 'Cleared the continuing direction.');
  assert.equal(directionEventText('Read\n the source.'), 'Updated the continuing direction: Read the source.');
  const summary = directionEventText('🌊'.repeat(201));
  assert.equal(summary, 'Updated the continuing direction: ' + '🌊'.repeat(200) + '…');
});

test('HTTP conflicts retain their status without discarding the server explanation', async t => {
  t.mock.method(globalThis, 'fetch', async () => new Response(JSON.stringify({ detail: 'The direction changed elsewhere.' }), {
    status: 409, headers: { 'Content-Type': 'application/json' },
  }));
  await assert.rejects(request('/api/direction', { method: 'POST', body: JSON.stringify({ text: 'Draft', expected_version: 2 }) }), error => {
    assert.ok(error instanceof HttpError);
    assert.equal(error.status, 409);
    assert.equal(error.message, 'The direction changed elsewhere.');
    return true;
  });
});
