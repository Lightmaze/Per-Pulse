/** Native activity choices through the actual browser and persistent World.
 * Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises';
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
const installedWheel = process.env.PER_PULSE_INSTALLED_WHEEL === '1';
const start = (dataDir = directory, learning = false, heldReplacement = false, observation = false) => {
  const child = spawn(process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'), [
    ...(installedWheel ? ['-I'] : []),
    join(root, 'tests/browser/native_activity_server.py'), '--data-dir', dataDir, '--port', String(port), ...(learning ? ['--learning'] : []), ...(heldReplacement ? ['--held-replacement'] : []), ...(observation ? ['--observation'] : []),
  ], { cwd: installedWheel ? directory : root,
    env: installedWheel ? process.env : { ...process.env, PYTHONPATH: join(root, 'src') },
    stdio: ['ignore', 'pipe', 'pipe'] });
  child.stderr.on('data', data => { serverLog += data; });
  child.stdout.on('data', data => {
    serverLog += data;
    if (installedWheel) process.stdout.write(data);
  });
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
  // Read-only diagnostics from the real host distinguish an allowance hold,
  // a pending or failed activation, and a missing plan from a UI timing error.
  const diagnostics = {};
  for (const path of ['/api/pulse', '/api/pulse/weekly-usage', '/__activity/status']) {
    try {
      const response = await fetch(base + path, { signal: AbortSignal.timeout(1500) });
      const value = await response.json();
      diagnostics[path] = path === '/api/pulse'
        ? { budget: value.budget, activityPlans: value.activityPlans, recentActivations: value.recentActivations }
        : value;
    } catch (error) { diagnostics[path] = String(error); }
  }
  throw new Error('Timed out: ' + label + '\n' + JSON.stringify(diagnostics) + '\n' + serverLog);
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
  // A separate World exercises a replacement while an old continuation is
  // held by the weekly allowance. Do this once, not for every rating variant.
  if ((process.env.PER_PULSE_SHARED_ACTIVITY_EXPERIENCE || '0') === '0') {
    await stop(server);
    const heldDir = join(directory, 'held-replacement');
    server = start(heldDir, false, true);
    await wait(() => fetch(base + '/api/health'), value => value.ok, 'held replacement server');
    const heldPage = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    heldPage.on('pageerror', error => errors.push(error.message));
    await heldPage.goto(base);
    const openHeldActivity = () => heldPage.getByRole('button', { name: 'Activity', exact: true }).click();
    const closeHeldActivity = () => heldPage.getByRole('button', { name: 'Close dialog', exact: true }).click();
    const enableHeld = async limit => {
      await openHeldActivity();
      await heldPage.getByRole('spinbutton', { name: 'Requests per week', exact: true }).fill(String(limit));
      await heldPage.getByRole('button', { name: 'Start autonomous practice', exact: true }).click();
      await heldPage.getByRole('button', { name: 'Pause autonomous practice', exact: true }).waitFor();
      await closeHeldActivity();
    };
    const pauseHeld = async () => {
      await openHeldActivity();
      await heldPage.getByRole('button', { name: 'Pause autonomous practice', exact: true }).click();
      await heldPage.getByText('Autonomous model requests are disabled.', { exact: true }).waitFor();
      await closeHeldActivity();
    };
    const setHeldAdmissionPaused = async paused => {
      const response = await fetch(base + '/api/pulse', { method: 'PATCH',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ paused }) });
      assert.ok(response.ok, await response.text());
    };
    // Account for the real Home first departure before the intended Work.
    await enableHeld(1);
    await wait(() => get('/__activity/status'), s => s.admissions.some(a =>
      a.lane === 'first_departure' && a.status === 'settled'), 'Home first departure settles');
    await setHeldAdmissionPaused(true);
    await pauseHeld();
    await heldPage.getByRole('button', { name: 'Create a page', exact: true }).click();
    await heldPage.getByRole('textbox', { name: 'Page name', exact: true }).fill('Held measurement');
    await heldPage.getByRole('textbox', { name: 'Where should we begin?', exact: true }).fill('BROWSER_HELD_PLAN');
    await heldPage.getByRole('button', { name: 'Create page', exact: true }).click();
    await heldPage.getByRole('heading', { name: 'Held measurement', exact: true }).waitFor();
    const heldUrl = heldPage.url();
    const heldId = decodeURIComponent(new URL(heldUrl).pathname.split('/').pop());
    const heldPlan = async () => (await get('/api/pulse')).activityPlans.find(p => p.pageId === heldId);
    const oldPlan = await wait(heldPlan, p => p?.options[0]?.id === 'measurement', 'original plan');
    await wait(() => get('/api/pages/' + heldId), p => p.page.status === 'idle', 'original plan settles');
    await enableHeld(2);
    await setHeldAdmissionPaused(false);
    const held = await wait(() => get('/__activity/status'), s => s.roots.some(r =>
      r.status === 'uncertain') && s.admissions.some(a =>
      a.lane === 'provider_continuation' && a.status === 'queued'), 'old partial activity and queued continuation');
    const oldRoot = held.roots.find(r => r.status === 'uncertain');
    const oldChild = held.admissions.find(a => a.lane === 'provider_continuation');
    assert.equal(oldRoot.selection.policy_source.sourceActionId, oldPlan.sourceActionId);
    const heldSource = join(heldDir, 'workspace', 'held-browser-measurement.md');
    assert.equal(await readFile(heldSource, 'utf8'), 'Confirmed measurement: 42.\n');
    const heldMtime = (await stat(heldSource, { bigint: true })).mtimeNs;
    assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, 2);
    await openHeldActivity();
    // Activity exposes the World allowance itself; the Work status label is
    // a separate projection and is not a child of the dialog.
    const allowanceRegion = heldPage.getByRole('region', { name: 'Autonomous provider requests' });
    await allowanceRegion.getByText('Used 2 of 2 requests this week (0 reserved, 0 available).', { exact: true }).waitFor();
    await heldPage.getByText('This page: 1 background queued · 0 running.', { exact: true }).waitFor();
    await closeHeldActivity();
    await setHeldAdmissionPaused(true);
    await pauseHeld();
    await heldPage.getByRole('textbox', { name: 'Message Held measurement', exact: true })
      .fill('Archive only the confirmed measurement; abandon the remaining work.');
    await heldPage.getByRole('button', { name: 'Send message', exact: true }).click();
    const replacement = await wait(heldPlan, p => p?.version === oldPlan.version + 1 &&
      p.options[0]?.instruction === 'BROWSER_ARCHIVE_MEASUREMENT', 'replacement plan');
    assert.equal(replacement.options[0].id, oldPlan.options[0].id);
    assert.notEqual(replacement.sourceActionId, oldPlan.sourceActionId);
    await wait(() => get('/__activity/status'), s => s.admissions.some(a =>
      a.id === oldChild.id && a.status === 'cancelled'), 'old continuation retired');
    await wait(() => get('/api/pages/' + heldId), p => p.page.status === 'idle', 'replacement message settles');
    await openHeldActivity();
    const replacementRegion = heldPage.getByRole('region', { name: "This page's activity plan" });
    await replacementRegion.getByText('Activity choices (' + replacement.options.length + ')', { exact: true }).click();
    await replacementRegion.getByText('measurement · Work', { exact: false }).waitFor();
    await replacementRegion.getByRole('button', { name: replacement.sourceMessageId ? 'Open original message' : 'Open source page', exact: true }).click();
    await heldPage.getByRole('heading', { name: 'Held measurement', exact: true }).waitFor();
    if (replacement.sourceMessageId) await heldPage.locator('#message-' + replacement.sourceMessageId).waitFor();
    const priorUsage = (await get('/api/pulse/weekly-usage')).usage;
    const accountingPath = '/__activity/status?week=' + encodeURIComponent(priorUsage.week);
    const priorAccounting = await get(accountingPath);
    assert.equal(priorUsage.consumed, 2);
    assert.equal(priorUsage.held, 0);
    assert.equal(priorAccounting.completedOrigins.length, 2);
    assert.ok(priorAccounting.completedOrigins.includes(oldRoot.id));
    await stop(server);
    server = start(heldDir, false, true);
    await wait(() => fetch(base + '/api/health'), v => v.ok, 'replacement restart');
    await heldPage.goto(heldUrl);
    const persisted = await get('/__activity/status');
    assert.equal(persisted.world, held.world);
    assert.equal(persisted.subject, held.subject);
    assert.equal(persisted.requests, 0);
    assert.equal((await heldPlan()).sourceActionId, replacement.sourceActionId);
    await enableHeld(10);
    await setHeldAdmissionPaused(false);
    const homeView = await wait(() => get('/api/pages/home'), v => v.messages.some(m =>
      m.sourcePageId === heldId && m.reportedArtifact?.path === 'held-browser-archive.md'), 'replacement delivers to Home');
    const delivered = homeView.messages.find(m => m.sourcePageId === heldId &&
      m.reportedArtifact?.path === 'held-browser-archive.md');
    const completed = await wait(() => get('/__activity/status'), s => s.roots.length === 2 &&
      s.roots.some(r => r.id !== oldRoot.id && r.status === 'settled'), 'new activity settles');
    const newRoot = completed.roots.find(r => r.id !== oldRoot.id);
    assert.equal(newRoot.subject, held.subject);
    assert.equal(newRoot.selection.policy_source.sourceActionId, replacement.sourceActionId);
    const resting = await wait(heldPlan, p => p?.selected?.kind === 'rest', 'replacement rests');
    // The report card appears before the receiving Home model turn finishes.
    // Keep the allowance open until that exact causal input settles.
    const reflection = await wait(() => get(accountingPath), s =>
      s.reportInputs.length === 1 && s.reportInputs[0].status === 'settled',
      'Home archive reflection settles');
    const homeInput = reflection.reportInputs[0];
    assert.equal(homeInput.origin, newRoot.id);
    const archiveCalls = reflection.requestScopes.filter(r =>
      r.contextId === 'work:' + newRoot.center && r.archive);
    const homeCalls = reflection.requestScopes.filter(r => r.contextId === '' && r.report);
    assert.equal(archiveCalls.length, 4, JSON.stringify(reflection));
    assert.equal(homeCalls.length, 1, JSON.stringify(reflection));
    await setHeldAdmissionPaused(true);
    await pauseHeld();
    const spent = (await get('/api/pulse/weekly-usage')).usage;
    const accounting = await get(accountingPath);
    const expectedOrigins = [...priorAccounting.completedOrigins, ...Array(5).fill(newRoot.id)].sort();
    assert.deepEqual(accounting.completedOrigins.sort(), expectedOrigins, JSON.stringify(accounting));
    assert.equal(spent.consumed, 7, JSON.stringify(accounting));
    assert.equal(spent.held, 0);
    assert.equal(spent.states.uncertain, 0);
    const verifyArchive = async () => {
      await heldPage.goto(base);
      const article = heldPage.locator('#message-' + delivered.id);
      const card = article.locator('[aria-label="File delivered from Work"]');
      await card.getByRole('button', { name: 'Open verified file', exact: true }).click();
      const [download] = await Promise.all([heldPage.waitForEvent('download'),
        card.getByRole('button', { name: 'Download file', exact: true }).click()]);
      const bytes = await readFile(await download.path());
      assert.equal(bytes.toString('utf8'), 'Archived measurement: 42 units.\n');
      assert.equal(createHash('sha256').update(bytes).digest('hex'), delivered.reportedArtifact.sha256);
      await card.getByRole('button', { name: 'Close file preview', exact: true }).click();
      await article.locator('.source-line a.session-link').click();
      await heldPage.getByRole('heading', { name: 'Held measurement', exact: true }).waitFor();
      assert.equal((await stat(heldSource, { bigint: true })).mtimeNs, heldMtime);
      await assert.rejects(stat(join(heldDir, 'workspace', 'obsolete-browser-result.md')), { code: 'ENOENT' });
    };
    await verifyArchive();
    const archivePath = join(heldDir, 'workspace', 'held-browser-archive.md');
    const archiveMtime = (await stat(archivePath, { bigint: true })).mtimeNs;
    await stop(server);
    server = start(heldDir, false, true);
    await wait(() => fetch(base + '/api/health'), v => v.ok, 'resting replacement restart');
    await verifyArchive();
    assert.equal((await get('/__activity/status')).requests, 0);
    assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, spent.consumed);
    const reopenedAccounting = await get(accountingPath);
    assert.deepEqual(reopenedAccounting.completedOrigins.sort(), expectedOrigins);
    assert.deepEqual(reopenedAccounting.reportInputs, [homeInput]);
    assert.equal((await heldPlan()).selected.wake_at, resting.selected.wake_at);
    assert.equal((await stat(archivePath, { bigint: true })).mtimeNs, archiveMtime);
    await heldPage.close();
    console.log(JSON.stringify({ passed: 1, journey: 'replace a held purpose in the browser, retire the queued continuation, restart, autonomously deliver the new archive and preserve rest', modelEvidence: 'explicit synthetic HTTP; real Chromium, World, Kernel, SQLite and files' }));
  }
  // Exercise a newly selected reading observation, not a preloaded lesson.
  if ((process.env.PER_PULSE_SHARED_ACTIVITY_EXPERIENCE || '0') === '0') {
    await stop(server);
    const observationDir = join(directory, 'observation-continuation');
    server = start(observationDir, false, false, true);
    await wait(() => fetch(base + '/api/health'), v => v.ok, 'observation server');
    const sourceText = 'Calibration handbook\nCalibration summaries must use the measured input, not the draft.\nOther handbook content.\n';
    const passage = 'Calibration summaries must use the measured input, not the draft.';
    const sourcePath = join(observationDir, 'workspace', 'handbook.txt');
    await writeFile(sourcePath, sourceText);
    await writeFile(join(observationDir, 'workspace', 'measured-input.txt'), 'Observed calibration: 42 units.\n');
    await writeFile(join(observationDir, 'workspace', 'draft-input.txt'), 'Draft estimate: 80 units.\n');
    const sourceMtime = (await stat(sourcePath, { bigint: true })).mtimeNs;
    const observationPage = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    observationPage.on('pageerror', error => errors.push(error.message));
    await observationPage.goto(base);
    const openActivity = () => observationPage.getByRole('button', { name: 'Activity', exact: true }).click();
    const closeDialog = () => observationPage.getByRole('button', { name: 'Close dialog', exact: true }).click();
    const setPaused = async paused => {
      const response = await fetch(base + '/api/pulse', { method: 'PATCH',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ paused }) });
      assert.ok(response.ok, await response.text());
    };
    const enable = async limit => {
      await openActivity();
      await observationPage.getByRole('spinbutton', { name: 'Requests per week', exact: true }).fill(String(limit));
      await observationPage.getByRole('button', { name: 'Start autonomous practice', exact: true }).click();
      await observationPage.getByRole('button', { name: 'Pause autonomous practice', exact: true }).waitFor();
      await closeDialog();
    };
    const pause = async () => {
      await setPaused(true);
      await openActivity();
      await observationPage.getByRole('button', { name: 'Pause autonomous practice', exact: true }).click();
      await observationPage.getByText('Autonomous model requests are disabled.', { exact: true }).waitFor();
      await closeDialog();
    };
    const create = async (title, instruction) => {
      await observationPage.getByRole('button', { name: 'Create a page', exact: true }).click();
      await observationPage.getByRole('textbox', { name: 'Page name', exact: true }).fill(title);
      await observationPage.getByRole('textbox', { name: 'Where should we begin?', exact: true }).fill(instruction);
      await observationPage.getByRole('button', { name: 'Create page', exact: true }).click();
      await observationPage.getByRole('heading', { name: title, exact: true }).waitFor();
      return decodeURIComponent(new URL(observationPage.url()).pathname.split('/').pop());
    };
    // Account for Home's first departure before the two reading requests.
    await enable(1);
    await wait(() => get('/__activity/status'), s => s.admissions.some(a =>
      a.lane === 'first_departure' && a.status === 'settled'), 'observation Home first departure');
    await pause();
    const reading = await create('Read calibration handbook', 'SET_OBSERVATION_PLAN');
    const readingUrl = observationPage.url();
    const plan = () => get('/api/pulse').then(s => s.activityPlans.find(p => p.pageId === reading));
    await wait(plan, p => p?.options[0]?.id === 'observe', 'reading activity plan');
    await wait(() => get('/api/pages/' + reading), p => p.page.status === 'idle', 'reading plan settles');
    await enable(3);
    await setPaused(false);
    const held = await wait(() => get('/__activity/status'), s =>
      s.observationCaptures.length === 1 && s.observationCaptures[0].status === 'prepared' &&
      s.admissions.some(a => a.lane === 'provider_continuation' && a.status === 'queued'), 'prepared observation held');
    const capture = held.observationCaptures[0];
    const child = held.admissions.find(a => a.lane === 'provider_continuation');
    assert.equal(capture.arguments.excerpt, passage);
    assert.deepEqual(held.observationExperiences, []);
    await openActivity();
    await observationPage.getByRole('region', { name: 'Autonomous provider requests' })
      .getByText('Used 3 of 3 requests this week (0 reserved, 0 available).', { exact: true }).waitFor();
    await observationPage.getByText('This page: 1 background queued · 0 running.', { exact: true }).waitFor();
    await closeDialog();
    await pause();
    await stop(server);
    server = start(observationDir, false, false, true);
    await wait(() => fetch(base + '/api/health'), v => v.ok, 'held observation restart');
    await observationPage.goto(readingUrl);
    const before = await get('/__activity/status');
    assert.equal(before.world, held.world);
    assert.equal(before.subject, held.subject);
    assert.equal(before.requests, 0);
    assert.equal(before.observationCaptures[0].experience_id, capture.experience_id);
    assert.equal(before.observationCaptures[0].status, 'prepared');
    assert.equal(before.admissions.find(a => a.id === child.id).status, 'queued');
    await enable(4);
    await setPaused(false);
    const settled = await wait(() => get('/__activity/status'), s =>
      s.observationExperiences.length === 1 &&
      s.admissions.some(a => a.id === child.id && a.status === 'settled'), 'original reading capture settles');
    const saved = settled.observationExperiences[0];
    assert.equal(saved.id, capture.experience_id);
    assert.equal(saved.excerpt, passage);
    assert.equal(saved.source.reading_receipt_id, capture.arguments.receipt_id);
    assert.equal(saved.source.selector_evidence_class, 'TEST_DOUBLE');
    assert.notEqual(saved.source.learning_turn_id, saved.source.learning_settlement_turn_id);
    await pause();
    const usage = (await get('/api/pulse/weekly-usage')).usage;
    assert.equal(usage.consumed, 4);
    assert.equal(usage.held, 0);
    assert.equal(usage.states.uncertain, 0);
    const verifyExperience = async () => {
      await observationPage.goto(readingUrl);
      await observationPage.getByRole('heading', { name: 'Read calibration handbook', exact: true }).waitFor();
      await observationPage.getByRole('button', { name: 'Settings', exact: true }).click();
      await observationPage.getByRole('button', { name: 'View this page’s experience', exact: true }).click();
      const dialog = observationPage.getByRole('dialog');
      await dialog.getByRole('heading', { name: 'Calibration handbook', exact: true }).waitFor();
      assert.equal(await dialog.locator('.saved-example code').textContent(), passage);
      await dialog.getByText('Source experience', { exact: true }).click();
      await dialog.getByText('Source read: handbook.txt', { exact: true }).waitFor();
      await dialog.getByText('Recorded version', { exact: true }).click();
      await dialog.getByText('SHA-256: ' + createHash('sha256').update(sourceText).digest('hex'), { exact: true }).waitFor();
      await closeDialog();
    };
    await verifyExperience();
    const later = await create('Calibration summary', 'Prepare the calibration summary from the appropriate input.');
    const homeView = await wait(() => get('/api/pages/home'), v => v.messages.some(m =>
      m.sourcePageId === later && m.reportedArtifact?.path === 'calibration-summary.md'), 'learned summary delivered');
    const report = homeView.messages.find(m => m.sourcePageId === later &&
      m.reportedArtifact?.path === 'calibration-summary.md');
    const resultPath = join(observationDir, 'workspace', 'calibration-summary.md');
    const verifyDownload = async () => {
      await observationPage.goto(base);
      const article = observationPage.locator('#message-' + report.id);
      const card = article.locator('[aria-label="File delivered from Work"]');
      await card.getByRole('button', { name: 'Open verified file', exact: true }).click();
      const [download] = await Promise.all([observationPage.waitForEvent('download'),
        card.getByRole('button', { name: 'Download file', exact: true }).click()]);
      const bytes = await readFile(await download.path());
      assert.equal(bytes.toString('utf8'), '# Calibration summary\nObserved calibration: 42 units.\n');
      assert.equal(createHash('sha256').update(bytes).digest('hex'), report.reportedArtifact.sha256);
      await card.getByRole('button', { name: 'Close file preview', exact: true }).click();
      await article.locator('.source-line a.session-link').click();
      await observationPage.getByRole('heading', { name: 'Calibration summary', exact: true }).waitFor();
      assert.equal(await readFile(sourcePath, 'utf8'), sourceText);
      assert.equal((await stat(sourcePath, { bigint: true })).mtimeNs, sourceMtime);
    };
    await verifyDownload();
    assert.deepEqual((await get('/__activity/status')).selectedPaths, ['measured-input.txt']);
    const resultMtime = (await stat(resultPath, { bigint: true })).mtimeNs;
    await stop(server);
    server = start(observationDir, false, false, true);
    await wait(() => fetch(base + '/api/health'), v => v.ok, 'learned delivery restart');
    await verifyExperience();
    await verifyDownload();
    const final = await get('/__activity/status');
    assert.equal(final.requests, 0);
    assert.equal(final.world, held.world);
    assert.equal(final.subject, held.subject);
    assert.equal(final.observationCaptures.length, 1);
    assert.equal(final.observationExperiences.length, 1);
    assert.equal(final.observationExperiences[0].id, saved.id);
    assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, usage.consumed);
    assert.equal((await stat(resultPath, { bigint: true })).mtimeNs, resultMtime);
    await observationPage.close();
    console.log(JSON.stringify({ passed: 1, journey: 'new autonomous reading observation survives a weekly hold, changes a later Work file, and retains its original source and Home download across two restarts', modelEvidence: 'explicit synthetic HTTP; actual Chromium, World, Kernel, SQLite and files' }));
  }
  // Exercise the explicit rating control and its actual downstream effect
  // in a fresh, isolated World; use no browser interception or fake UI state.
  await stop(server);
  const learningDir = join(directory, 'learning');
  server = start(learningDir, true);
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'activity learning World');
  const learnedPage = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  learnedPage.on('pageerror', error => errors.push(error.message));
  await learnedPage.goto(base);
  const openActivity = () => learnedPage.getByRole('button', { name: 'Activity', exact: true }).click();
  const closeDialog = () => learnedPage.getByRole('button', { name: 'Close dialog', exact: true }).click();
  // Weekly spending permission and native admission are separate controls.
  // Stage each next plan while admission is held, then use the real practice
  // UI before releasing the hold. Disabling spending alone can still leave
  // an unrelated queued admission in the rolling hourly window.
  const setBackgroundPaused = async paused => {
    const response = await fetch(base + '/api/pulse', { method: 'PATCH',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ paused }) });
    assert.ok(response.ok, await response.text());
  };
  const resumePractice = async (weeklyLimit = 20) => {
    await openActivity();
    await learnedPage.getByRole('spinbutton', { name: 'Requests per week', exact: true }).fill(String(weeklyLimit));
    await learnedPage.getByRole('button', { name: 'Start autonomous practice', exact: true }).click();
    await learnedPage.getByRole('button', { name: 'Pause autonomous practice', exact: true }).waitFor();
    await closeDialog();
    await setBackgroundPaused(false);
  };
  const pausePractice = async () => {
    await setBackgroundPaused(true);
    await openActivity();
    await learnedPage.getByRole('button', { name: 'Pause autonomous practice', exact: true }).click();
    await learnedPage.getByText('Autonomous model requests are disabled.', { exact: true }).waitFor();
    await closeDialog();
  };
  const newWork = async (title, instruction) => {
    await learnedPage.getByRole('button', { name: 'Create a page', exact: true }).click();
    await learnedPage.getByRole('textbox', { name: 'Page name', exact: true }).fill(title);
    await learnedPage.getByRole('textbox', { name: 'Where should we begin?', exact: true }).fill(instruction);
    await learnedPage.getByRole('button', { name: 'Create page', exact: true }).click();
    await learnedPage.getByRole('heading', { name: title, exact: true }).waitFor();
    return decodeURIComponent(new URL(learnedPage.url()).pathname.split('/').pop());
  };
  const stagedPlan = async id => {
    const plan = await wait(async () => (await get('/api/pulse')).activityPlans.find(p => p.pageId === id),
      p => p?.options?.length > 0, 'foreground plan is durable before resume');
    assert.equal(plan.selected, null);
    await wait(() => get('/api/pages/' + id), p => p.page.status === 'idle', 'plan-setting turn settles');
    return plan;
  };
  const activationFor = async id => (await get('/api/pulse')).recentActivations.find(a =>
    a.pageId === id && a.status === 'settled' && a.resultMessageId);
  const restAfterWork = async (id, rootCount) => {
    const plan = await wait(async () => (await get('/api/pulse')).activityPlans.find(p => p.pageId === id),
      p => p?.selected?.kind === 'rest', 'completed activity chooses local rest');
    assert.ok(Date.parse(plan.selected.wake_at) > Date.now());
    assert.equal((await get('/__activity/status')).roots.length, rootCount);
  };
  const clearPlan = async (id, title) => {
    await learnedPage.getByRole('textbox', { name: 'Message ' + title, exact: true }).fill('BROWSER_RATE_CLEAR');
    await learnedPage.getByRole('button', { name: 'Send message', exact: true }).click();
    await wait(async () => (await get('/api/pulse')).activityPlans.find(p => p.pageId === id),
      p => p && p.options.length === 0, 'clear local activity plan');
    await wait(() => get('/api/pages/' + id), p => p.page.status === 'idle', 'clear plan settles');
  };
  const reopenLearning = async url => {
    await stop(server);
    server = start(learningDir, true);
    await wait(() => fetch(base + '/api/health'), value => value.ok, 'same learning World restart');
    await learnedPage.goto(url);
  };
  // Starting practice creates a real Home first departure, even when the
  // next intended activity belongs to another Work. Let that first turn
  // finish with spending enabled before exercising the staged Work plans.
  // Otherwise the first Pause can retain a legitimate Home continuation
  // and consume the final hourly admission needed by the withdrawal case.
  await resumePractice();
  const departure = await wait(() => get('/__activity/status'),
    s => s.admissions.some(a => a.lane === 'first_departure' && a.status === 'settled'),
    'first Home departure settles before staged Work');
  await wait(() => get('/api/pages/home'), v => v.page.status === 'idle' &&
    v.messages.some(m => m.role === 'assistant' && m.status === 'settled' &&
      m.content === 'Completed this fixture step.'), 'first Home departure has its completed reply');
  assert.deepEqual(departure.admissions.map(a => a.lane), ['first_departure']);
  await pausePractice();
  const mode = process.env.PER_PULSE_SHARED_ACTIVITY_EXPERIENCE || '0';
  const aliases = mode === '3';
  const ratedSource = await newWork('Rated review source', 'BROWSER_RATE_SOURCE');
  await stagedPlan(ratedSource);
  await resumePractice();
  const ratedSourceUrl = learnedPage.url();
  const sourceActivity = await wait(() => activationFor(ratedSource), Boolean, 'source activity settled');
  await restAfterWork(ratedSource, 1);
  await pausePractice();
  await openActivity();
  // An intended activity has a real SELF input message, unlike an empty
  // autonomous departure. The Activity link may open that input, while the
  // separately verified result is the assistant message we must actually rate.
  const recent = learnedPage.getByRole('region', { name: 'Recent activity', exact: true });
  const sourceRow = recent.locator('li').filter({ has: learnedPage.locator('.pulse-activity-identity[title=' + JSON.stringify(sourceActivity.eventId) + ']') });
  const sourceLink = sourceActivity.messageId === sourceActivity.eventId ? 'Open local message' : 'Open result';
  await sourceRow.getByRole('button', { name: 'Rated review source · ' + sourceLink, exact: true }).click();
  await learnedPage.getByRole('heading', { name: 'Rated review source', exact: true }).waitFor();
  const sourceResult = (await get('/api/pages/' + ratedSource)).messages.find(m => m.id === sourceActivity.resultMessageId);
  assert.equal(sourceResult?.role, 'assistant');
  assert.equal(sourceResult?.status, 'settled');
  const beforeRating = await get('/__activity/status');
  const saveRatedExample = async title => {
    await learnedPage.locator('#message-' + sourceActivity.resultMessageId).getByRole('button', { name: 'Save example', exact: true }).click();
    const editor = learnedPage.getByRole('dialog', { name: 'Save example', exact: true });
    await editor.getByRole('textbox', { name: 'Example name', exact: true }).fill(title);
    await editor.getByRole('textbox', { name: 'Original passage', exact: true }).fill(sourceResult.content);
    await editor.getByRole('button', { name: 'Save example', exact: true }).click();
    const lesson = learnedPage.locator('.lesson').filter({ has: learnedPage.getByRole('heading', { name: title, exact: true }) });
    await lesson.waitFor();
    await lesson.getByRole('button', { name: 'Give feedback', exact: true }).click();
    await lesson.getByRole('textbox', { name: 'What changed in the result?', exact: true }).fill('The original review produced the needed source.');
    await lesson.getByLabel('Link a result from this page (optional)', { exact: true }).selectOption(sourceActivity.resultMessageId);
    await lesson.getByRole('checkbox', { name: 'Use this rating of the original activity result in future activity choices', exact: true }).check();
    assert.ok(await lesson.getByRole('checkbox', { name: 'Record this result only (keep current guidance unchanged)', exact: true }).isChecked());
    await lesson.getByRole('button', { name: 'It helped', exact: true }).click();
    await lesson.getByText('Later feedback (1)', { exact: true }).click();
    await lesson.getByText('Activity outcome rating', { exact: false }).waitFor();
    const rated = (await get('/api/pages/' + ratedSource + '/posture')).experiences.find(e => e.title === title);
    assert.equal(rated.feedback.at(-1).source.activity_outcome, true);
    assert.equal(rated.feedback.at(-1).source.result_message_id, sourceActivity.resultMessageId);
    await closeDialog();
    return rated;
  };
  const rated = await saveRatedExample('Rated source result');
  const alias = aliases ? await saveRatedExample('Rated source result (alternative)') : null;
  assert.ok(!aliases || alias.id !== rated.id);
  const lesson = learnedPage.locator('.lesson').filter({ has: learnedPage.getByRole('heading', { name: aliases ? 'Rated source result (alternative)' : 'Rated source result', exact: true }) });
  assert.equal((await get('/__activity/status')).requests, beforeRating.requests);
  await clearPlan(ratedSource, 'Rated review source');
  await reopenLearning(ratedSourceUrl);
  assert.equal((await get('/__activity/status')).world, beforeRating.world);
  const reviewed = await newWork('Learned review', 'BROWSER_RATE_TARGET');
  const reviewedUrl = learnedPage.url();
  const linkedPlan = await stagedPlan(reviewed);
  assert.equal(linkedPlan.options[0].rated_experience_id, rated.id);
  const shared = mode === '1';
  const choiceSet = mode === '2' || aliases;
  const draw = aliases ? .6772 : .623;
  const learnedActivityId = choiceSet ? 'recheck-alt' : shared ? 'review' : 'recheck';
  assert.equal(linkedPlan.options[0].id, shared ? 'review' : 'recheck');
  assert.equal(linkedPlan.options[0].instruction, shared ? 'ACTIVITY_BROWSER_REVIEW' : 'ACTIVITY_BROWSER_RECHECK');
  if (shared || choiceSet) assert.equal(linkedPlan.options[1].rated_experience_id, aliases ? alias.id : rated.id);
  if (choiceSet) {
    assert.equal(linkedPlan.options[1].id, learnedActivityId);
    assert.equal(linkedPlan.options[2].rated_experience_id, undefined);
  }
  await resumePractice();
  const learnedActivity = await wait(() => activationFor(reviewed), Boolean, 'rated later activity settled');
  assert.equal(learnedActivity.ratedActivitySelection.activityId, learnedActivityId);
  const { prior, probabilities } = learnedActivity.ratedActivitySelection;
  if (choiceSet) {
    assert.ok(Math.abs(prior.recheck - (aliases ? .25 : 1 / 6)) < 1e-12);
    assert.ok(Math.abs(prior['recheck-alt'] - (aliases ? .25 : 1 / 3)) < 1e-12);
    assert.equal(prior.fallback, .5);
    assert.ok(probabilities.recheck + probabilities['recheck-alt'] > draw);
    assert.ok(Math.abs(probabilities['recheck-alt'] - (aliases ? 1 : 2) * probabilities.recheck) < 1e-12);
  } else {
    assert.equal(prior[learnedActivityId], .5);
    assert.ok(probabilities[learnedActivityId] > .623);
  }
  const learnedRoot = (await get('/__activity/status')).roots.find(r => r.id === learnedActivity.eventId);
  const linkedEvidence = learnedRoot.selection.outcome_preference.evidence[0];
  if (choiceSet) {
    assert.equal(linkedEvidence.match_kind, 'model_linked_experience_set');
    assert.deepEqual(linkedEvidence.activity_ids, ['recheck', 'recheck-alt']);
    assert.equal(linkedEvidence.source_activity_id, 'review');
    if (aliases) {
      assert.deepEqual(linkedEvidence.applicability_experience_ids, [rated.id, alias.id].sort());
      assert.equal(linkedEvidence.feedback_id, alias.feedback.at(-1).id);
    } else assert.equal(linkedEvidence.applicability_experience_id, rated.id);
    assert.ok(learnedRoot.selection.outcome_preference.kl <= .15);
  } else if (shared) {
    assert.equal(linkedEvidence.match_kind, undefined);
    assert.equal(learnedRoot.selection.outcome_preference.evidence.length, 1);
  } else {
    assert.equal(linkedEvidence.match_kind, 'model_linked_experience');
    assert.equal(linkedEvidence.source_activity_id, 'review');
  }
  if (!choiceSet) assert.equal(linkedEvidence.activity_id, learnedActivityId);
  assert.equal(linkedEvidence.experience_id, aliases ? alias.id : rated.id);
  assert.equal(linkedEvidence.root_event_id, sourceActivity.eventId);
  assert.equal(learnedActivity.ratedActivitySelection.probabilities.rest, 0);
  assert.equal(learnedActivity.ratedActivitySelection.evidenceCount, 1);
  await restAfterWork(reviewed, 2);
  // Home receives the Work report as its own SELF stimulus. A visible
  // report card may still be queued or running. Let the original Home
  // turn finish before disabling spending, rather than accidentally
  // creating a safe provider continuation for that unrelated turn.
  await wait(() => get('/api/pages/home'), v => v.page.status === 'idle' &&
    v.messages.some(m => m.sourcePageId === reviewed &&
      m.reportedArtifact?.path === 'rated-browser-review.md' && m.status === 'settled'),
    'Home consumes the original review report before Pause');
  await pausePractice();
  await clearPlan(reviewed, 'Learned review');
  const historical = async () => {
    await openActivity();
    await learnedPage.getByText('Selected ' + learnedActivityId + ' using 1 rated outcomes', { exact: true }).click();
    const probability = learnedActivity.ratedActivitySelection.probabilities[learnedActivityId];
    const priorLabel = (100 * prior[learnedActivityId]).toFixed(1);
    await learnedPage.getByText(learnedActivityId + ': ' + priorLabel + '% before ratings → ' + (100 * probability).toFixed(1) + '% at selection', { exact: true }).waitFor();
    if (choiceSet) {
      const other = 'recheck';
      await learnedPage.getByText(other + ': ' + (100 * prior[other]).toFixed(1) + '% before ratings → ' +
        (100 * probabilities[other]).toFixed(1) + '% at selection', { exact: true }).waitFor();
    }
    await closeDialog();
  };
  await historical();
  const downloadResult = async (id, path, expected) => {
    const result = await wait(() => get('/api/pages/home'), v => v.messages.some(m =>
      m.sourcePageId === id && m.reportedArtifact?.path === path), 'Home result ' + path);
    const message = result.messages.find(m => m.sourcePageId === id && m.reportedArtifact?.path === path);
    await learnedPage.goto(base);
    const file = learnedPage.locator('#message-' + message.id).locator('[aria-label="File delivered from Work"]');
    await file.getByRole('button', { name: 'Open verified file', exact: true }).click();
    const [download] = await Promise.all([learnedPage.waitForEvent('download'),
      file.getByRole('button', { name: 'Download file', exact: true }).click()]);
    const bytes = await readFile(await download.path());
    assert.equal(bytes.toString('utf8'), expected);
    assert.equal(createHash('sha256').update(bytes).digest('hex'), message.reportedArtifact.sha256);
  };
  await downloadResult(reviewed, 'rated-browser-review.md', 'Reviewed source: 42.\n');
  const resting = await newWork('Rated local rest', 'BROWSER_RATE_REST');
  const restingUrl = learnedPage.url();
  await stagedPlan(resting);
  await resumePractice();
  const restingPlan = () => get('/api/pulse').then(v => v.activityPlans.find(p => p.pageId === resting));
  const sampledRest = await wait(restingPlan, p => p?.selected?.kind === 'rest', 'rated rest selected');
  const restPreference = sampledRest.selected.outcome_preference;
  assert.equal(restPreference.prior.rest, .75);
  assert.ok(restPreference.probabilities.rest < .75);
  assert.equal(restPreference.evidence.length, 1);
  await pausePractice();
  // Establish the second model-proposed applicability relation before
  // withdrawal. Restart and draw only after the original rating is revoked.
  const fallback = await newWork('Review after withdrawal', 'BROWSER_RATE_TARGET');
  const fallbackUrl = learnedPage.url();
  const fallbackPlan = await stagedPlan(fallback);
  assert.deepEqual(fallbackPlan.options, linkedPlan.options);
  await reopenLearning(ratedSourceUrl);
  await learnedPage.getByRole('button', { name: 'Settings', exact: true }).click();
  await learnedPage.getByRole('button', { name: 'View this page’s experience', exact: true }).click();
  await lesson.getByRole('button', { name: 'Give feedback', exact: true }).click();
  await lesson.getByRole('textbox', { name: 'What changed in the result?', exact: true }).fill('Withdraw the review until a fresh observation is available.');
  await lesson.getByRole('button', { name: 'Withdraw from use', exact: true }).click();
  await wait(() => get('/api/pages/' + ratedSource + '/posture'), v => v.experiences.some(e =>
    e.id === (aliases ? alias.id : rated.id) && !e.active), 'withdraw original activity rating');
  await closeDialog();
  await reopenLearning(reviewedUrl);
  await historical();
  await learnedPage.goto(restingUrl);
  assert.deepEqual((await restingPlan()).selected.outcome_preference, restPreference);
  const beforeWake = await get('/__activity/status');
  // One foreground turn wakes and clears the plan while practice remains
  // disabled. Do not allow a second genuine rest to replace the first receipt.
  await clearPlan(resting, 'Rated local rest');
  const woke = await wait(restingPlan, p => p?.lastWake?.reason === 'human_input', 'rated rest wakes on clear');
  assert.equal(woke.lastWake.plannedAt, sampledRest.selected.wake_at);
  assert.deepEqual(woke.lastWake.outcome_preference, restPreference);
  assert.equal(woke.lastWake.policy_source.sourceActionId, sampledRest.sourceActionId);
  assert.equal((await get('/api/pulse/weekly-usage')).usage.enabled, false);
  assert.deepEqual((await get('/__activity/status')).roots, beforeWake.roots);
  await reopenLearning(restingUrl);
  assert.deepEqual((await restingPlan()).lastWake, woke.lastWake);
  await openActivity();
  const lastRest = learnedPage.getByRole('region', { name: 'Last completed rest' });
  await lastRest.getByText('Selected rest using 1 rated outcomes', { exact: true }).click();
  await lastRest.getByText('rest: 75.0% before ratings → ' + (100 * restPreference.probabilities.rest).toFixed(1) + '% at selection', { exact: true }).waitFor();
  await closeDialog();
  assert.equal((await get('/__activity/status')).requests, 0);
  // The completed Home departure and two intended work roots account
  // for exactly three admissions. The rest draw has no provider admission.
  // Check the same finite budget before the final withdrawal control.
  const beforeFallback = (await get('/api/pulse')).budget;
  const admissionLedger = await get('/__activity/status');
  assert.equal(beforeFallback.limit, 4);
  assert.equal(beforeFallback.remaining, 1, JSON.stringify({
    budget: beforeFallback, ledger: admissionLedger,
  }));
  assert.equal(admissionLedger.admissions.filter(a => a.lane === 'first_departure').length, 1);
  assert.equal(admissionLedger.admissions.filter(a => a.lane === 'provider_continuation').length, 0);
  await learnedPage.goto(fallbackUrl);
  assert.deepEqual((await stagedPlan(fallback)).options, linkedPlan.options);
  // The previous 20-request allowance was exhausted mid-fallback in both
  // alias-mode CI runs. Explicitly authorize the last leg through the same
  // UI before admission; keep the hourly admission and token limits unchanged.
  const beforeFinalUsage = (await get('/api/pulse/weekly-usage')).usage;
  assert.equal(beforeFinalUsage.weekly_limit, 20);
  assert.equal(beforeFinalUsage.enabled, false);
  const finalAllowance = aliases ? 28 : 20;
  await resumePractice(finalAllowance);
  const fallbackActivity = await wait(() => activationFor(fallback), Boolean, 'post-withdrawal activity settles');
  if (aliases) {
    const selection = fallbackActivity.ratedActivitySelection;
    assert.equal(selection.activityId, 'fallback');
    assert.equal(selection.evidenceCount, 1);
    assert.ok(selection.probabilities.recheck > .25);
    assert.ok(selection.probabilities['recheck-alt'] < .25);
    assert.ok(selection.probabilities.recheck + selection.probabilities['recheck-alt'] < draw);
    const root = (await get('/__activity/status')).roots.find(r => r.id === fallbackActivity.eventId);
    const evidence = root.selection.outcome_preference.evidence[0];
    assert.equal(evidence.activity_id, 'recheck');
    assert.equal(evidence.applicability_experience_id, rated.id);
    assert.equal(evidence.feedback_id, rated.feedback.at(-1).id);
    assert.equal(evidence.root_event_id, sourceActivity.eventId);
  } else assert.ok(!fallbackActivity.ratedActivitySelection);
  await restAfterWork(fallback, 3);
  await pausePractice();
  const finalUsage = (await get('/api/pulse/weekly-usage')).usage;
  assert.equal(finalUsage.weekly_limit, finalAllowance);
  assert.equal(finalUsage.enabled, false);
  assert.equal(finalUsage.held, 0);
  assert.ok(finalUsage.consumed > beforeFinalUsage.consumed && finalUsage.consumed <= finalAllowance);
  assert.equal(finalUsage.states.uncertain, 0);
  await clearPlan(fallback, 'Review after withdrawal');
  await downloadResult(fallback, 'rated-browser-fallback.md', 'Fallback result.\n');
  await downloadResult(reviewed, 'rated-browser-review.md', 'Reviewed source: 42.\n');
  assert.equal(await readFile(join(learningDir, 'workspace', 'rated-browser-source.md'), 'utf8'), 'Verified source: 42.\n');
  assert.equal((await get('/__activity/status')).roots.length, 3);
  assert.equal((await get('/__activity/status')).subject, beforeRating.subject);
  await learnedPage.close();
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ passed: 1, journey: aliases ? 'two rated examples of one original result condition one choice set; partial withdrawal preserves the remaining evidence, changes the sampled file, and preserves history after restart' : choiceSet ? 'one rated source conditions an unequal-weight choice set, selects and delivers the alternative, withdrawal restores fallback after restart' : shared ? 'shared rated experience in competing choices, exact original activity precedence, Home download, withdrawal, restart and fallback' : 'original activity rating through browser, Posture discovery, rephrased sampled work and Home download, pre-draw withdrawal, restart, fallback file and immutable history',
    modelEvidence: 'explicit synthetic HTTP; real Chromium, World, Kernel, SQLite and files' }));
  console.log(JSON.stringify({ passed: 1, journey: 'visible local plan, original source and persisted wake, sibling isolation, native foreground wake, revised activity, allowance, cross-Work file and Home download after restart',
    modelEvidence: 'explicit synthetic HTTP; real Chromium, World, Kernel, SQLite and files' }));
} finally {
  await browser?.close();
  await stop(server);
  await rm(directory, { recursive: true, force: true });
}
