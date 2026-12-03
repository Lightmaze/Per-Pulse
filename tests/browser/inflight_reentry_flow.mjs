/** Return to the same Work while its native quiet provider request is held.
 * Explicit synthetic HTTP; real browser, World, Kernel, SQLite and files.
 * Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, stat, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const directory = await mkdtemp(join(tmpdir(), 'per-pulse-live-reentry-'));
const socket = createServer();
await new Promise(done => socket.listen(0, '127.0.0.1', done));
const port = socket.address().port;
await new Promise(done => socket.close(done));
const base = 'http://127.0.0.1:' + port;
const title = 'Continuing draft';
const revision = 'REVISE_DURING_QUIET_PULSE: prepare a planning brief, not the old draft.';
const brief = '# Planning brief\nUse the retained source; verify assumptions.\n';
let server, browser, log = '';
const errors = [];
const delay = ms => new Promise(done => setTimeout(done, ms));
const wait = async (probe, label) => {
  const deadline = Date.now() + 20000;
  let last;
  while (Date.now() < deadline) {
    try { const value = await probe(); if (value) return value; } catch (error) { last = error; }
    await delay(80);
  }
  throw new Error('Timed out: ' + label + '\n' + (last || '') + '\n' + log);
};
const get = async path => {
  const response = await fetch(base + path);
  assert.ok(response.ok, path + ': ' + response.status);
  return response.json();
};
const change = async (path, body, method = 'PATCH') => {
  const response = await fetch(base + path, { method, headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body) });
  assert.ok(response.ok, await response.clone().text());
  return response.json();
};
const start = async resume => {
  server = spawn(process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'), [
    join(root, 'tests/browser/inflight_reentry_server.py'), '--data-dir', directory,
    '--port', String(port), ...(resume ? ['--resume'] : []),
  ], {cwd: root, env: {...process.env, PYTHONPATH: join(root, 'src')}, stdio: ['ignore', 'pipe', 'pipe']});
  server.stderr.on('data', data => { log += data; });
  await wait(async () => (await fetch(base + '/api/health')).ok, 'service ready');
};
const stop = async () => {
  if (!server || server.exitCode !== null || server.signalCode !== null) return;
  const exited = once(server, 'exit');
  server.kill('SIGTERM');
  const force = setTimeout(() => server.kill('SIGKILL'), 10000);
  try { await exited; } finally { clearTimeout(force); }
};
try {
  await start(false);
  await change('/api/pulse', {paused: true});
  await change('/api/pulse/weekly-usage', {enabled: true, weeklyLimit: 20});
  browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
    args: process.env.PLAYWRIGHT_CHROMIUM_ARGS ? JSON.parse(process.env.PLAYWRIGHT_CHROMIUM_ARGS) : undefined,
  });
  const page = await browser.newPage({viewport: {width: 1280, height: 900}});
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base);
  await page.getByRole('button', {name: 'Create a page', exact: true}).click();
  await page.getByRole('textbox', {name: 'Page name', exact: true}).fill(title);
  await page.getByRole('textbox', {name: 'Where should we begin?', exact: true}).fill('Prepare a draft from the source.');
  await page.getByRole('button', {name: 'Create page', exact: true}).click();
  await page.getByRole('heading', {name: title, exact: true}).waitFor();
  const workURL = page.url();
  const work = decodeURIComponent(new URL(workURL).pathname.split('/').pop());
  const view = () => get('/api/pages/' + work);
  const status = () => get('/api/__reentry/status/' + work);
  const event = id => get('/api/__reentry/event/' + id);
  await wait(async () => (await view()).messages.some(m => m.content === 'Ready for quiet work.'), 'initial reply');
  await page.goto(base);
  const activity = () => page.getByRole('button', {name: 'Activity', exact: true}).click();
  const closeActivity = () => page.getByRole('button', {name: 'Close dialog', exact: true}).click();
  await activity();
  await page.getByRole('button', {name: 'Resume background', exact: true}).click();
  await page.getByRole('button', {name: 'Pause background', exact: true}).waitFor();
  await closeActivity();
  const active = await wait(async () => {
    const state = await status();
    return state.entered && state.events.some(e => e.kind === 'reentry' && e.status === 'running') && state;
  }, 'native quiet request running while on Home');
  const rootEvent = active.events.find(e => e.kind === 'reentry' && e.status === 'running');
  await page.goto(workURL);
  await activity();
  await page.getByRole('button', {name: 'Hold this page', exact: true}).click();
  await page.getByRole('button', {name: 'Resume this page', exact: true}).waitFor();
  await closeActivity();
  const composer = page.getByRole('textbox', {name: 'Message ' + title, exact: true});
  await composer.fill(revision);
  const receipt = page.waitForResponse(response => response.url().endsWith('/api/pages/' + work + '/messages')
    && response.request().method() === 'POST');
  await page.getByRole('button', {name: 'Send message', exact: true}).click();
  const sent = await receipt;
  assert.equal(sent.status(), 202, await sent.text());
  const user = (await sent.json()).messageId;
  assert.equal((await event(user)).status, 'queued');
  assert.equal((await event(rootEvent.id)).status, 'running');
  assert.equal((await status()).released, false);
  await change('/api/__reentry/release', {}, 'POST');
  await page.getByText('Revision recorded.', {exact: true}).waitFor();
  await wait(async () => (await event(user)).status === 'settled', 'foreground revision settles');
  const settled = await status();
  assert.deepEqual(settled.decisions, ['background-first', 'revision']);
  assert.equal(settled.events.find(e => e.id === rootEvent.id).supersededBy, user);
  assert.equal(settled.events.filter(e => e.kind === 'provider_continuation').length, 0);
  assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, 1);
  const source = join(directory, 'workspace', 'retained-source.txt');
  assert.equal(await readFile(source, 'utf8'), 'Original source receipt.\n');
  assert.equal(await readFile(join(directory, 'workspace', 'revision.txt'), 'utf8'), 'Prepare a planning brief.\n');
  const mtime = (await stat(source, {bigint: true})).mtimeNs;
  // Inspect the normal Activity view, not only the native fixture trace.
  const retainedCopy = 'Unfinished background activities kept for continuation: 1. They are waiting to enter the queue.';
  await page.getByRole('button', {name: 'Activity', exact: true}).click();
  await page.getByText(retainedCopy, {exact: true}).waitFor();
  const budget = (await get('/api/pulse')).budget;
  assert.equal(budget.remaining, 0);
  const next = await page.evaluate(value => new Date(value).toLocaleString(), budget.nextAdmissionAfter);
  await page.getByText('The rolling count allows another admission after ' + next
    + '. Other limits or holds may still apply. To change the hourly count, restart with --pulse-budget.', {exact: true}).waitFor();
  // A person can release the local hold without accidentally buying another
  // hourly admission. The original continuation remains visible and unqueued.
  await page.getByRole('button', {name: 'Resume this page', exact: true}).click();
  await page.getByRole('button', {name: 'Hold this page', exact: true}).waitFor();
  await page.getByText(retainedCopy, {exact: true}).waitFor();
  assert.equal((await status()).events.filter(e => e.kind === 'provider_continuation').length, 0);
  await page.getByRole('button', {name: 'Hold this page', exact: true}).click();
  await page.getByRole('button', {name: 'Resume this page', exact: true}).waitFor();
  await closeActivity();
  await page.goto(base);
  await page.getByRole('button', {name: 'Activity', exact: true}).click();
  const otherActivity = page.getByRole('region', {name: 'Unfinished activity on other pages'});
  await otherActivity.getByText('· ' + retainedCopy, {exact: true}).waitFor();
  await otherActivity.getByRole('button', {name: title, exact: true}).click();
  await page.getByRole('heading', {name: title, exact: true}).waitFor();
  await stop();
  await start(true);
  await page.reload();
  await composer.waitFor();
  const restored = await wait(async () => {
    const state = await status();
    return state.events.some(e => e.kind === 'provider_continuation' && e.status === 'queued') && state;
  }, 'retained continuation admitted after restart');
  assert.equal(restored.world, active.world);
  assert.equal(restored.subject, active.subject);
  assert.deepEqual(restored.decisions, []);
  const continuation = restored.events.find(e => e.kind === 'provider_continuation');
  assert.equal(continuation.parent, rootEvent.id);
  assert.equal((await event(user)).status, 'settled');
  await page.getByRole('button', {name: 'Activity', exact: true}).click();
  await page.getByText('This page: 1 background queued · 0 running.', {exact: true}).waitFor();
  assert.equal(await page.getByText(retainedCopy, {exact: true}).count(), 0);
  await page.getByRole('button', {name: 'Resume this page', exact: true}).click();
  await page.getByRole('button', {name: 'Hold this page', exact: true}).waitFor();
  await closeActivity();
  await wait(async () => (await event(continuation.id)).status === 'settled', 'original continuation settles');
  const delivered = await wait(async () => {
    const home = await get('/api/pages/home');
    return home.page.status === 'idle' && home.messages.find(m =>
      m.activation === 'work_report' && m.sourcePageId === work && m.reportedArtifact?.path === 'planning-brief.md');
  }, 'actual revised artifact delivered to Home');
  assert.deepEqual((await status()).decisions, ['continuation']);
  assert.equal(await readFile(join(directory, 'workspace', 'planning-brief.md'), 'utf8'), brief);
  assert.equal((await stat(source, {bigint: true})).mtimeNs, mtime);
  await activity();
  await page.getByRole('button', {name: 'Pause background', exact: true}).click();
  await page.getByRole('button', {name: 'Resume background', exact: true}).waitFor();
  await closeActivity();
  const usage = (await get('/api/pulse/weekly-usage')).usage;
  assert.equal(usage.consumed, usage.states.completed);
  assert.ok(usage.consumed > 1 && usage.consumed <= 20);
  const download = async () => {
    await page.goto(base);
    const card = page.locator('#message-' + delivered.id);
    await card.getByRole('button', {name: 'Open verified file', exact: true}).click();
    const [file] = await Promise.all([page.waitForEvent('download'),
      card.getByRole('button', {name: 'Download file', exact: true}).click()]);
    const bytes = await readFile(await file.path());
    assert.equal(file.suggestedFilename(), 'planning-brief.md');
    assert.equal(bytes.toString('utf8'), brief);
    assert.equal(createHash('sha256').update(bytes).digest('hex'), delivered.reportedArtifact.sha256);
    await card.locator('.source-line a.session-link').click();
    await page.getByRole('heading', {name: title, exact: true}).waitFor();
  };
  await download();
  await stop();
  await start(true);
  await download();
  assert.deepEqual((await status()).decisions, []);
  assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, usage.consumed);
  assert.equal((await stat(source, {bigint: true})).mtimeNs, mtime);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({passed: 1, journey: 'live same-Work return, user revision, retained continuation, Home download and restart',
    modelEvidence: 'explicit synthetic HTTP; real Chromium, World, Kernel and SQLite'}));
} finally {
  await browser?.close();
  await stop();
  await rm(directory, {recursive: true, force: true});
}
