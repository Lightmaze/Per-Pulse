/** Real Chromium journey across SIGKILL of a live Pulse provider request.
 * Synthetic model decisions; native World, Kernel, SQLite, files and lease.
 * Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
 */
import assert from 'node:assert/strict';
import { spawn, execFile } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, mkdir, readFile, stat, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';
import { promisify } from 'node:util';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const python = process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python');
const directory = await mkdtemp(join(tmpdir(), 'per-pulse-active-crash-'));
const home = join(directory, 'home'), evidenceDir = join(directory, 'evidence');
const screenshots = process.env.PER_PULSE_CRASH_SCREENSHOTS;
const evidence = 'The north entrance is open; use the north entrance.';
const foregroundBytes = '# Current work\nComplete the independent checklist.\n';
const resumedBytes = '# Access brief\n' + evidence + '\n';
const socket = createServer();
await new Promise(done => socket.listen(0, '127.0.0.1', done));
const port = socket.address().port;
await new Promise(done => socket.close(done));
const base = 'http://127.0.0.1:' + port;
let server, browser, serverLog = '';
const checks = [], errors = [];
const delay = ms => new Promise(done => setTimeout(done, ms));
const wait = async (probe, label, timeout = 25000) => {
  const end = Date.now() + timeout;
  let last;
  while (Date.now() < end) {
    try { const value = await probe(); if (value) return value; }
    catch (error) { last = error; }
    await delay(80);
  }
  throw new Error('Timed out: ' + label + '\n' + (last || '') + '\n' + serverLog);
};
const installedWheel = process.env.PER_PULSE_INSTALLED_WHEEL === '1';
const start = mode => {
  const child = spawn(python, [...(installedWheel ? ['-I'] : []), join(root, 'tests/browser/active_pulse_crash_server.py'),
    '--data-dir', home, '--evidence-dir', evidenceDir, '--port', String(port), '--mode', mode],
  { cwd: installedWheel ? directory : root, stdio: ['ignore', 'pipe', 'pipe'] });
  child.stdout.on('data', data => { serverLog += data; });
  child.stderr.on('data', data => { serverLog += data; });
  return child;
};
const stop = async (child, signal = 'SIGTERM') => {
  if (!child || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, 'exit');
  child.kill(signal);
  const force = setTimeout(() => child.kill('SIGKILL'), 10000);
  try { await exited; } finally { clearTimeout(force); }
};
const get = async path => {
  const response = await fetch(base + path);
  assert.ok(response.ok, path + ': ' + response.status);
  return response.json();
};
const send = async (path, body, method = 'PATCH', expected = 200) => {
  const response = await fetch(base + path, { method, headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body) });
  assert.equal(response.status, expected, await response.clone().text());
  return response.json();
};
const view = id => get('/api/pages/' + encodeURIComponent(id));
const pulse = () => get('/api/pulse');
const status = () => get('/api/__pulse-crash/status');
const journal = async () => (await readFile(join(evidenceDir, 'pulse-requests.jsonl'), 'utf8'))
  .trim().split('\n').map(JSON.parse);
const alive = () => wait(async () => (await fetch(base + '/api/health')).ok, 'service ready');
const idle = (id, answer) => wait(async () => {
  const snapshot = await view(id);
  return snapshot.page.status === 'idle' &&
    snapshot.messages.some(row => row.role === 'assistant' && row.content === answer) && snapshot;
}, 'settled answer: ' + answer);

try {
  server = start('before-crash');
  await alive();
  await send('/api/pulse/weekly-usage', { enabled: true, weeklyLimit: 1000 });
  await send('/api/pulse', { paused: true });
  browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
    args: process.env.PLAYWRIGHT_CHROMIUM_ARGS ? JSON.parse(process.env.PLAYWRIGHT_CHROMIUM_ARGS) : undefined,
  });
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base);
  const create = async (title, instruction, answer = 'Ready for the next contribution.') => {
    await page.getByRole('button', { name: 'Create a page', exact: true }).click();
    await page.getByRole('textbox', { name: 'Page name', exact: true }).fill(title);
    await page.getByRole('textbox', { name: 'Where should we begin?', exact: true }).fill(instruction);
    await page.getByRole('button', { name: 'Create page', exact: true }).click();
    await page.getByRole('heading', { name: title, exact: true }).waitFor();
    const id = decodeURIComponent(new URL(page.url()).pathname.split('/').pop());
    await idle(id, answer);
    return id;
  };
  const open = async (id, title) => {
    await page.goto(base + (id === 'home' ? '/' : '/page/' + encodeURIComponent(id)));
    await page.getByRole('textbox', { name: 'Message ' + title, exact: true }).waitFor();
  };
  const deliver = async (work, path, bytes) => {
    const report = await wait(async () => {
      const snapshot = await view('home');
      return snapshot.page.status === 'idle' &&
        snapshot.messages.some(row => row.role === 'assistant' && row.content === 'Received ' + path + '.') &&
        snapshot.messages.find(row => row.sourcePageId === work && row.reportedArtifact?.path === path);
    }, 'Home has consumed the exact native report ' + path);
    const [artifact] = (await get('/api/pages/' + work + '/artifacts')).artifacts;
    assert.equal(report.reportedArtifact.artifactId, artifact.id);
    await wait(async () => (await get('/api/__pulse-crash/event/' + report.id)).status === 'settled',
      'exact Home report causal event settled');
    await open('home', 'Home');
    const card = page.locator('#message-' + report.id);
    await card.getByRole('button', { name: 'Open verified file' }).click();
    const download = page.waitForEvent('download');
    await card.getByRole('button', { name: 'Download file', exact: true }).click();
    const result = await download;
    assert.equal(result.suggestedFilename(), path);
    assert.equal(await readFile(await result.path(), 'utf8'), bytes);
    return { reportId: report.id, artifactId: artifact.id };
  };
  const source = await create('Entrance observation', 'Prepare the entrance observation.');
  const interrupted = await create('Interrupted reading', 'INTERRUPTED_READER');
  const retained = await create('Later access brief', 'RETAINED_ACCESS_BRIEF');
  const retainedDraft = 'Keep the access brief draft while Pulse is paused.';
  await page.locator('.composer textarea').fill(retainedDraft);
  await wait(async () => {
    // The rendered draft survives an ordinary navigation, so wait for its
    // normal persistence before leaving the Work.
    await page.getByRole('textbox', { name: 'Message Later access brief', exact: true }).waitFor();
    return (await page.locator('.composer textarea').inputValue()) === retainedDraft;
  }, 'retained draft');
  for (const target of [interrupted, retained])
    await send('/api/pulse/connections', { sourcePageId: source, targetPageId: target, weight: .9 }, 'POST', 201);
  await send('/api/pulse/contexts/' + retained, { paused: true });
  await open(source, 'Entrance observation');
  await page.locator('.composer textarea').fill('PUBLISH_ACCESS_EVIDENCE');
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  const sourceState = await idle(source, evidence);
  const sourceResult = sourceState.messages.find(row => row.content === evidence).id;
  await send('/api/pulse', { paused: false });
  await wait(async () => (await journal()).some(row => row.kind === 'blocked'), 'active native HTTP request');
  const beforeCrash = await wait(async () => {
    const snapshot = await status();
    return snapshot.propagations.length === 2 &&
      snapshot.propagations.some(row => row.status === 'running') &&
      snapshot.propagations.some(row => row.status === 'queued') && snapshot;
  }, 'one running and one held native propagation');
  const active = beforeCrash.propagations.find(row => row.status === 'running');
  const queued = beforeCrash.propagations.find(row => row.status === 'queued');
  assert.equal(active.parent, sourceResult);
  assert.equal(queued.parent, sourceResult);
  assert.equal((await pulse()).budget.used, 2);
  await send('/api/pulse', { paused: true });
  const foreground = await create('Current checklist', 'FOREGROUND_CHECKLIST', 'The requested file is complete.');
  const foregroundReceipt = await deliver(foreground, 'foreground-checklist.md', foregroundBytes);
  const foregroundPath = join(home, 'workspace', 'foreground-checklist.md');
  const mtime = (await stat(foregroundPath)).mtimeMs;
  const crashState = await status();
  assert.equal(crashState.propagations.find(row => row.id === active.id).status, 'running');
  assert.equal(crashState.propagations.find(row => row.id === queued.id).status, 'queued');
  await open(retained, 'Later access brief');
  assert.equal(await page.locator('.composer textarea').inputValue(), retainedDraft);
  const requests = await journal();
  checks.push('active native Pulse and held sibling coexist with a completed, downloaded foreground file');
  // Confirm real OS death before reading the native lease. Never shorten it.
  await stop(server, 'SIGKILL');
  assert.equal(server.signalCode, 'SIGKILL');
  const { stdout } = await promisify(execFile)(python, ['-c',
    'import sqlite3, sys; db = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True); print(db.execute("SELECT expires_at FROM runtime_leases WHERE scope = ?", ("pulse_world",)).fetchone()[0]); db.close()',
    join(home, 'world.db')]);
  const leaseDelay = Math.max(0, Date.parse(stdout.trim()) - Date.now() + 250);
  assert.ok(Number.isFinite(leaseDelay) && leaseDelay < 35000);
  await delay(leaseDelay);
  server = start('after-crash');
  await alive();
  const restored = await status();
  assert.equal(restored.world, beforeCrash.world);
  assert.equal(restored.subject, beforeCrash.subject);
  assert.equal((await pulse()).paused, true);
  assert.equal((await pulse()).budget.used, 2);
  assert.equal(restored.propagations.find(row => row.id === queued.id).status, 'queued');
  assert.ok(!['queued', 'running'].includes(restored.propagations.find(row => row.id === active.id).status));
  assert.deepEqual(await deliver(foreground, 'foreground-checklist.md', foregroundBytes), foregroundReceipt);
  assert.equal((await stat(foregroundPath)).mtimeMs, mtime);
  await open(retained, 'Later access brief');
  assert.equal(await page.locator('.composer textarea').inputValue(), retainedDraft);
  assert.deepEqual(await journal(), requests, 'Paused restart issued a new model request');
  checks.push('physical death and native lease recovery preserve the paused World, queued identity, original file, and Work draft');
  if (screenshots) {
    await mkdir(screenshots, { recursive: true });
    await page.screenshot({ path: join(screenshots, 'active-pulse-crash-paused.png') });
  }
  await send('/api/pulse/contexts/' + retained, { paused: false });
  assert.equal((await status()).propagations.find(row => row.id === queued.id).status, 'queued');
  await send('/api/pulse', { paused: false });
  const resumed = await idle(retained, 'The requested file is complete.');
  const incoming = resumed.messages.find(row => row.id === queued.id);
  assert.equal(incoming.sourcePageId, source);
  assert.equal(incoming.sourceMessageId, sourceResult);
  const resumedReceipt = await deliver(retained, 'resumed-access.md', resumedBytes);
  assert.equal((await status()).propagations.find(row => row.id === queued.id).status, 'settled');
  assert.equal((await pulse()).budget.used, 2);
  const resumedPath = join(home, 'workspace', 'resumed-access.md');
  const resumedMtime = (await stat(resumedPath)).mtimeMs;
  const afterResume = await journal();
  const interruptedContext = requests.find(row => row.task === 'INTERRUPTED_READER').context;
  assert.ok(!afterResume.slice(requests.length).some(row => row.context === interruptedContext));
  assert.ok(afterResume.slice(requests.length).some(row => row.task === evidence && row.hasEvidence));
  assert.ok(!(await view(interrupted)).messages.some(row => row.content === 'An aborted transport must not publish this late reply.'));
  checks.push('the original queued sibling resumes from the original source, delivers exact new file bytes, and does not replay interrupted work');
  await send('/api/pulse', { paused: true });
  await stop(server);
  server = start('after-crash');
  await alive();
  assert.equal((await status()).world, beforeCrash.world);
  assert.deepEqual(await deliver(foreground, 'foreground-checklist.md', foregroundBytes), foregroundReceipt);
  assert.deepEqual(await deliver(retained, 'resumed-access.md', resumedBytes), resumedReceipt);
  assert.equal((await stat(foregroundPath)).mtimeMs, mtime);
  assert.equal((await stat(resumedPath)).mtimeMs, resumedMtime);
  assert.deepEqual(await journal(), afterResume);
  assert.equal((await pulse()).budget.used, 2);
  assert.deepEqual(errors, []);
  if (screenshots) await page.screenshot({ path: join(screenshots, 'active-pulse-crash-restored-deliveries.png') });
  checks.push('a second restart preserves both receipts, bytes, effect modification times and budget without additional requests');
  console.log(JSON.stringify({ passed: checks.length, checks, leaseWaitMs: leaseDelay, installedWheel,
    provider: 'explicit synthetic HTTP; real Chromium, native World/Kernel/SQLite and OS process death' }));
} catch (error) {
  console.error(error.stack, '\nSERVER:\n', serverLog);
  process.exitCode = 1;
} finally {
  await browser?.close();
  await stop(server);
  await rm(directory, { recursive: true, force: true });
}
