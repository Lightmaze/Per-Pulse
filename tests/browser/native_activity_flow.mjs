/** Native activity choices through the actual browser and persistent World.
 * Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, rm, stat } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const directory = await mkdtemp(join(tmpdir(), 'per-pulse-native-activity-'));
const socket = createServer();
await new Promise(done => socket.listen(0, '127.0.0.1', done));
const port = socket.address().port;
await new Promise(done => socket.close(done));
const base = 'http://127.0.0.1:' + port;
let serverLog = '';
const start = () => {
  const child = spawn(process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'), [
    join(root, 'tests/browser/native_activity_server.py'), '--data-dir', directory, '--port', String(port),
  ], { cwd: root, env: { ...process.env, PYTHONPATH: join(root, 'src') }, stdio: ['ignore', 'pipe', 'pipe'] });
  child.stderr.on('data', data => { serverLog += data; });
  return child;
};
const stop = async child => {
  if (child.exitCode !== null || child.signalCode !== null) return;
  await new Promise(done => { child.once('exit', done); child.kill('SIGTERM'); });
};
const get = async path => (await fetch(base + path)).json();
const wait = async (read, ready, label) => {
  const end = Date.now() + 25000;
  while (Date.now() < end) {
    try { const value = await read(); if (ready(value)) return value; } catch {}
    await new Promise(done => setTimeout(done, 80));
  }
  throw new Error('Timed out: ' + label + '\n' + serverLog);
};
let server = start();
let browser;
try {
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'native activity server');
  browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
    args: process.env.PLAYWRIGHT_CHROMIUM_ARGS ? JSON.parse(process.env.PLAYWRIGHT_CHROMIUM_ARGS) : undefined });
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base);
  const createWork = async (title, instruction) => {
    await page.getByRole('button', { name: 'Create a page', exact: true }).click();
    await page.getByRole('textbox', { name: 'Page name', exact: true }).fill(title);
    await page.getByRole('textbox', { name: 'Where should we begin?', exact: true }).fill(instruction);
    await page.getByRole('button', { name: 'Create page', exact: true }).click();
    await page.getByRole('heading', { name: title, exact: true }).waitFor();
    return decodeURIComponent(new URL(page.url()).pathname.split('/').pop());
  };
  const source = await createWork('Measurement source', 'BROWSER_BUILD_SOURCE');
  const sourceUrl = page.url();
  await wait(() => get('/api/pages/' + source), v => v.page.status === 'idle' && v.artifacts.length === 1, 'source Work completed');
  const sourcePath = join(directory, 'workspace', 'activity-browser-source.md');
  assert.equal(await readFile(sourcePath, 'utf8'), 'Verified measurement: 42.\n');
  const sourceTime = (await stat(sourcePath, { bigint: true })).mtimeNs;
  const target = await createWork('Activity synthesis', 'BROWSER_SET_REST');
  const planView = async () => (await get('/api/pulse')).activityPlans?.[0];
  const original = await wait(planView, p => p?.selected?.kind === 'rest', 'model-selected rest');
  const before = await get('/__activity/status');
  assert.ok(original.sourceActionId);
  assert.deepEqual(before.roots, []);
  const wake = original.selected.wake_at;
  const targetUrl = page.url();
  assert.equal(original.pageId, target);
  assert.equal(original.sourcePageId, target);
  const openPlan = async () => {
    await page.getByRole('button', { name: 'Activity', exact: true }).click();
    const region = page.getByRole('region', { name: "This page's activity plan" });
    await region.waitFor();
    return region;
  };
  const checkRestPlan = async () => {
    const region = await openPlan();
    await region.getByText('Rest selected: ' + original.selected.id, { exact: true }).waitFor();
    assert.equal(await region.locator('time').getAttribute('datetime'), wake);
    await region.getByText('Activity choices (' + original.options.length + ')', { exact: true }).click();
    await region.getByText('Weight ' + original.options[0].weight, { exact: false }).first().waitFor();
    return region;
  };
  const planRegion = await checkRestPlan();
  await planRegion.getByRole('button', { name: original.sourceMessageId ? 'Open original message' : 'Open source page', exact: true }).click();
  await page.getByRole('heading', { name: 'Activity synthesis', exact: true }).waitFor();
  if (original.sourceMessageId) await page.locator('#message-' + original.sourceMessageId).waitFor();
  await page.goto(sourceUrl);
  await page.getByRole('button', { name: 'Activity', exact: true }).click();
  await page.getByRole('button', { name: 'Refresh', exact: true }).waitFor();
  assert.equal(await page.getByRole('region', { name: "This page's activity plan" }).count(), 0);
  await page.getByRole('button', { name: 'Close dialog', exact: true }).click();
  await page.goto(targetUrl);
  assert.equal((await get('/__activity/status')).requests, before.requests);
  await stop(server);
  server = start();
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'resting World restart');
  await page.reload();
  const composer = page.getByRole('textbox', { name: 'Message Activity synthesis', exact: true });
  await composer.waitFor();
  const retained = await planView();
  assert.equal(retained.selected.wake_at, wake);
  assert.equal(retained.sourceActionId, original.sourceActionId);
  const restarted = await get('/__activity/status');
  assert.equal(restarted.world, before.world);
  assert.equal(restarted.subject, before.subject);
  assert.equal(restarted.requests, 0);
  await checkRestPlan();
  await page.getByRole('button', { name: 'Close dialog', exact: true }).click();
  assert.equal((await get('/__activity/status')).requests, 0);
  await composer.fill('Wake now to review the measurement.');
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  const awoken = await wait(planView, p => p?.lastWake?.reason === 'human_input', 'foreground message wakes plan');
  assert.equal(awoken.lastWake.plannedAt, wake);
  assert.ok(Date.parse(awoken.lastWake.observedAt) < Date.parse(wake));
  await wait(() => get('/api/pages/' + target), v => v.page.status === 'idle' && v.messages.some(m =>
    m.role === 'user' && m.content === 'Wake now to review the measurement.'), 'foreground question completed');
  await composer.fill('BROWSER_SET_WORK: prepare a synthesis from the measurement.');
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  const revised = await wait(planView, p => p?.version === original.version + 1 && p.options[0]?.id === 'synthesis', 'revised model plan');
  assert.notEqual(revised.sourceActionId, original.sourceActionId);
  const revisedRegion = await openPlan();
  await revisedRegion.getByText('Activity choices (' + revised.options.length + ')', { exact: true }).click();
  await revisedRegion.getByText('synthesis · Work', { exact: false }).waitFor();
  await page.getByRole('spinbutton', { name: 'Requests per week', exact: true }).fill('20');
  await page.getByRole('button', { name: 'Start autonomous practice', exact: true }).click();
  const home = await wait(() => get('/api/pages/home'), v => v.messages.some(m =>
    m.sourcePageId === target && m.reportedArtifact?.path === 'activity-browser-result.md'), 'native activity delivers Home report');
  const report = home.messages.find(m => m.sourcePageId === target && m.reportedArtifact?.path === 'activity-browser-result.md');
  assert.ok(report.sourceMessageId);
  await wait(planView, p => p?.version === revised.version + 1 && p.options[0]?.kind === 'rest', 'activity returns to rest');
  const resultStatus = await wait(() => get('/__activity/status'), s => s.roots.length === 1 && s.roots[0].status === 'settled', 'native activity settles once');
  assert.equal(resultStatus.roots[0].subject, before.subject);
  assert.equal(resultStatus.roots[0].selection.policy_source.sourceActionId, revised.sourceActionId);
  assert.equal(resultStatus.roots[0].selection.activity_id, 'synthesis');
  await page.getByRole('button', { name: 'Pause autonomous practice', exact: true }).click();
  await page.getByText('Autonomous model requests are disabled.', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Close dialog', exact: true }).click();
  const usage = (await get('/api/pulse/weekly-usage')).usage;
  assert.ok(usage.consumed >= 4 && usage.consumed <= 20);
  assert.equal(usage.enabled, false);
  const checkDownload = async () => {
    await page.goto(base);
    const article = page.locator('#message-' + report.id);
    const card = article.locator('[aria-label="File delivered from Work"]');
    await card.getByRole('button', { name: 'Open verified file', exact: true }).click();
    const [download] = await Promise.all([page.waitForEvent('download'),
      card.getByRole('button', { name: 'Download file', exact: true }).click()]);
    const bytes = await readFile(await download.path());
    assert.equal(bytes.toString('utf8'), 'Measured result: 42.\n');
    assert.equal(createHash('sha256').update(bytes).digest('hex'), report.reportedArtifact.sha256);
    await card.getByRole('button', { name: 'Close file preview', exact: true }).click();
    await article.locator('.source-line a.session-link').click();
    await page.getByRole('heading', { name: 'Activity synthesis', exact: true }).waitFor();
  };
  await checkDownload();
  const resultPath = join(directory, 'workspace', 'activity-browser-result.md');
  const resultTime = (await stat(resultPath, { bigint: true })).mtimeNs;
  await stop(server);
  server = start();
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'paused completed World restart');
  await checkDownload();
  assert.equal((await get('/__activity/status')).requests, 0);
  assert.equal((await get('/__activity/status')).roots[0].id, resultStatus.roots[0].id);
  assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, usage.consumed);
  assert.equal((await stat(resultPath, { bigint: true })).mtimeNs, resultTime);
  assert.equal((await stat(sourcePath, { bigint: true })).mtimeNs, sourceTime);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ passed: 1, journey: 'visible local plan, original source and persisted wake, sibling isolation, native foreground wake, revised activity, allowance, cross-Work file and Home download after restart',
    modelEvidence: 'explicit synthetic HTTP; real Chromium, World, Kernel, SQLite and files' }));
} finally {
  await browser?.close();
  await stop(server);
  await rm(directory, { recursive: true, force: true });
}
