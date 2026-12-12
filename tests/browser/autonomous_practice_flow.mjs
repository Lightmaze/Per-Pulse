/** Synthetic model decisions on the actual World, Kernel, files and restart path.
 * Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtemp, mkdir, readFile, rm, stat } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const directory = await mkdtemp(join(tmpdir(), 'per-pulse-autonomous-'));
const output = process.env.PER_PULSE_AUTONOMOUS_SCREENSHOTS || await mkdtemp(join(tmpdir(), 'per-pulse-autonomous-browser-'));
await mkdir(output, { recursive: true });
const socket = createServer();
await new Promise(done => socket.listen(0, '127.0.0.1', done));
const port = socket.address().port;
await new Promise(done => socket.close(done));
const base = `http://127.0.0.1:${port}`;
let serverLog = '';
const start = (dataDir = directory, purposeRevision = false, learnedRevision = false, longBoundary = null, crossWork = false) => {
  const child = spawn(process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'), [
    join(root, 'tests/browser/autonomous_practice_server.py'), '--data-dir', dataDir, '--port', String(port),
    ...(purposeRevision ? ['--purpose-revision'] : []),
    ...(learnedRevision ? ['--learned-revision'] : []),
    ...(longBoundary ? ['--long-boundary', longBoundary] : []),
    ...(crossWork ? ['--cross-work'] : []),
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
  const end = Date.now() + 20000;
  while (Date.now() < end) {
    try { const value = await read(); if (ready(value)) return value; } catch {}
    await new Promise(done => setTimeout(done, 80));
  }
  throw new Error(`Timed out: ${label}\n${serverLog}`);
};
const checks = [];
const errors = [];
let server = start();
let browser;
try {
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'native server');
  const fresh = await get('/__autonomous/status');
  assert.equal(fresh.requests, 0);
  assert.deepEqual(fresh.departures, []);
  browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
    args: process.env.PLAYWRIGHT_CHROMIUM_ARGS ? JSON.parse(process.env.PLAYWRIGHT_CHROMIUM_ARGS) : undefined });
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base);
  await page.getByRole('button', { name: 'Activity', exact: true }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  const limit = page.getByRole('spinbutton', { name: 'Requests per week', exact: true });
  await limit.fill('7');
  await page.getByRole('button', { name: 'Save limit', exact: true }).click();
  await wait(() => get('/api/pulse/weekly-usage'), value => !value.usage.enabled && value.usage.weekly_limit === 7,
    'saving while inactive leaves practice off');
  assert.equal((await get('/__autonomous/status')).requests, 0);
  await limit.fill('1');
  assert.equal(await page.locator('.practice-controls').evaluate(el => el.scrollWidth <= el.clientWidth), true);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.getByRole('button', { name: 'Start autonomous practice', exact: true }).click();
  await wait(() => get('/api/pulse/weekly-usage'), value => value.usage.consumed === 1 && value.usage.remaining === 0, 'first request exhausts allowance');
  await wait(() => get('/__autonomous/status'), value => value.departures[0]?.status === 'uncertain', 'original turn retains its partial outcome');
  await page.getByText('Waiting for autonomous allowance', { exact: true }).waitFor();
  await page.getByRole('spinbutton', { name: 'Requests per week', exact: true }).fill('20');
  await page.getByRole('button', { name: 'Save limit', exact: true }).click();
  const pages = await wait(() => get('/api/bootstrap'), value => value.pages.some(p => p.title === 'A small practice'), 'model-created Work');
  const work = pages.pages.find(p => p.title === 'A small practice').id;
  await wait(() => get('/api/pages/' + work), value => value.artifacts.length === 1 && value.page.status === 'idle', 'native file and completed Work');
  const home = await wait(() => get('/api/pages/home'), value => value.messages.filter(m => m.role === 'assistant').length >= 2, 'native report and Home response');
  const complete = await get('/__autonomous/status');
  const usage = await wait(() => get('/api/pulse/weekly-usage'), value => value.usage.consumed === complete.requests
    && value.usage.states.completed === complete.requests, 'unified physical request accounting');
  assert.equal(complete.departures.length, 1);
  assert.equal(complete.departures[0].source, 'self');
  assert.equal(complete.departures[0].parent, null);
  assert.deepEqual(complete.userRoots, []);
  assert.ok(usage.usage.consumed >= 6 && usage.usage.consumed <= 20);
  checks.push('one explicit enable starts from SELF without a user message and reaches a native Work, file and report within one allowance');
  await page.getByRole('button', { name: 'Close dialog', exact: true }).click();
  assert.match(await page.locator('#message-' + complete.departures[0].id).getAttribute('class'), /message-system/);
  const report = home.messages.find(message => message.activation === 'work_report');
  assert.ok(report?.sourceMessageId && report.sourcePageId === work);
  await page.locator('#message-' + report.id).locator('.source-line a.session-link').click();
  await page.getByRole('heading', { name: 'A small practice', exact: true }).waitFor();
  assert.equal(await page.locator('.message-user').count(), 0);
  await page.locator('.message-system').filter({ hasText: 'AUTONOMOUS_PRACTICE_FIXTURE' }).waitFor();
  await page.getByRole('button', { name: /practice\.txt/ }).click();
  await page.getByText('A persisted result from explicitly synthetic autonomous practice.', { exact: true }).waitFor();
  await page.screenshot({ path: join(output, 'autonomous-file-desktop.png') });
  await page.getByRole('button', { name: /practice\.txt/ }).click();
  checks.push('Home shows the SELF origin as workspace activity and the actual report opens its producing Work and exact file');
  const draft = 'Keep this practice draft across pause and restart.';
  await page.getByRole('textbox', { name: /^Message / }).fill(draft);
  await page.getByRole('button', { name: 'Activity', exact: true }).click();
  // Editing the next allowance must not lower it on Pause. A different tab
  // may also save a *newer* World limit while this Activity view is open.
  await page.getByRole('spinbutton', { name: 'Requests per week', exact: true }).fill('2');
  const observation = await get('/api/pulse/observation');
  const changedElsewhere = await fetch(base + '/api/pulse/weekly-usage', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json',
      'X-Per-Pulse-World': observation.workspaceId,
      'X-Per-Pulse-Service-Instance': observation.serviceInstanceId },
    body: JSON.stringify({ enabled: true, weeklyLimit: 23 }),
  });
  assert.equal(changedElsewhere.status, 200, await changedElsewhere.text());
  const pauseRequest = page.waitForRequest(request => request.url().endsWith('/api/pulse/weekly-usage')
    && request.method() === 'PATCH' && request.postDataJSON()?.enabled === false);
  await page.getByRole('button', { name: 'Pause autonomous practice', exact: true }).click();
  assert.deepEqual((await pauseRequest).postDataJSON(), { enabled: false },
    'Pause must not send an allowance from an outdated Activity view');
  await page.getByText('Autonomous model requests are disabled.', { exact: true }).waitFor();
  const paused = await get('/api/pulse/weekly-usage');
  assert.equal(paused.usage.enabled, false);
  assert.equal(paused.usage.weekly_limit, 23);
  assert.equal(await page.getByRole('spinbutton', { name: 'Requests per week', exact: true }).inputValue(), '23');
  await page.getByRole('button', { name: 'Close dialog', exact: true }).click();
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.locator('#interface-language').selectOption('zh-CN');
  await page.getByRole('button', { name: '关闭对话框', exact: true }).click();
  await page.getByRole('button', { name: '活动', exact: true }).click();
  await page.getByRole('button', { name: '开始自主实践', exact: true }).click();
  await wait(() => get('/api/pulse/weekly-usage'), value => value.usage.enabled, 'Chinese resume');
  assert.equal((await get('/__autonomous/status')).requests, complete.requests);
  assert.equal((await get('/__autonomous/status')).departures[0].id, complete.departures[0].id);
  // An unfinished empty/invalid edit must never make Pause unavailable.
  await page.locator('.pulse-activity-section input[type="number"]').first().fill('');
  await page.getByRole('button', { name: '暂停自主实践', exact: true }).click();
  await page.getByText('自主模型请求目前未启用。', { exact: true }).waitFor();
  const pausedAgain = await get('/api/pulse/weekly-usage');
  assert.equal(pausedAgain.usage.enabled, false);
  assert.equal(pausedAgain.usage.weekly_limit, 23);
  assert.equal(await page.locator('.pulse-activity-section input[type="number"]').first().inputValue(), '23');
  checks.push('English and Chinese Pause omit allowance updates, preserve a newer policy saved from another view, and resume the same SELF departure');
  await stop(server);
  server = start();
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'restarted native server');
  await page.reload();
  await page.locator('.composer textarea').waitFor();
  assert.equal(await page.locator('.composer textarea').inputValue(), draft);
  const retained = await get('/api/pulse/weekly-usage');
  assert.equal(retained.usage.enabled, false);
  assert.equal(retained.usage.consumed, usage.usage.consumed);
  const restarted = await get('/__autonomous/status');
  assert.equal(restarted.requests, 0);
  assert.equal(restarted.departures[0].id, complete.departures[0].id);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: /practice\.txt/ }).click();
  await page.getByText('A persisted result from explicitly synthetic autonomous practice.', { exact: true }).waitFor();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  await page.screenshot({ path: join(output, 'autonomous-file-mobile.png') });
  checks.push('SQLite restart preserves pause, usage, Work draft, SELF identity and the real file with no replay on mobile');
  // A second isolated journey follows one Work through a retained SELF
  // action, a user revision, an allowance hold and delivery after restart.
  await page.close();
  await stop(server);
  // Keep the isolated baseline and repeat the entire journey with a prior Work's actual experience.
  for (const learned of [false, true]) {
  const revisionDirectory = join(directory, learned ? 'learned-revision' : 'purpose-revision');
  await mkdir(revisionDirectory);
  server = start(revisionDirectory, true, learned);
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'purpose-revision server');
  const revisionPage = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  revisionPage.on('pageerror', error => errors.push(error.message));
  await revisionPage.goto(base);
  await revisionPage.getByRole('button', { name: 'Create a page', exact: true }).click();
  let sourceWork, sourceMessage;
  if (learned) {
    await revisionPage.getByRole('textbox', { name: 'Page name', exact: true }).fill('Planning source Work');
    await revisionPage.getByRole('textbox', { name: 'Where should we begin?', exact: true })
      .fill('Prepare the release evidence and the planning hypothesis for later use.');
    await revisionPage.getByRole('button', { name: 'Create page', exact: true }).click();
    await revisionPage.getByRole('heading', { name: 'Planning source Work', exact: true }).waitFor();
    sourceWork = decodeURIComponent(new URL(revisionPage.url()).pathname.split('/').pop());
    const source = await wait(() => get('/api/pages/' + sourceWork), value => value.page.status === 'idle'
      && value.artifacts.length === 2 && value.messages.some(m => m.content ===
        'The release evidence and planning hypothesis are distinct source files. [Synthetic fixture]'), 'actual source Work');
    sourceMessage = source.messages.find(m => m.role === 'assistant' && m.content ===
      'The release evidence and planning hypothesis are distinct source files. [Synthetic fixture]');
    assert.ok(sourceMessage);
    await revisionPage.getByRole('button', { name: 'Create a page', exact: true }).click();
  }
  const title = 'Retained work';
  await revisionPage.getByRole('textbox', { name: 'Page name', exact: true }).fill(title);
  await revisionPage.getByRole('textbox', { name: 'Where should we begin?', exact: true }).fill('Initial context.');
  await revisionPage.getByRole('button', { name: 'Create page', exact: true }).click();
  await revisionPage.getByRole('heading', { name: title, exact: true }).waitFor();
  const revisedWork = decodeURIComponent(new URL(revisionPage.url()).pathname.split('/').pop());
  const workView = () => get('/api/pages/' + revisedWork);
  await wait(workView, value => value.page.status === 'idle' && value.messages.some(m => m.role === 'assistant'), 'initial Work');
  // Seed the same host-owned SELF activation as the native regression.
  // Actual work and subsequent user interaction use production paths.
  const world = await get('/api/pulse/observation');
  const configured = await fetch(base + '/api/pulse/weekly-usage', {
    method: 'PATCH', headers: { 'Content-Type': 'application/json',
      'X-Per-Pulse-World': world.workspaceId, 'X-Per-Pulse-Service-Instance': world.serviceInstanceId },
    body: JSON.stringify({ enabled: true, weeklyLimit: 1 }),
  });
  assert.equal(configured.status, 200, await configured.text());
  const queued = await fetch(base + '/__autonomous/reentry/' + revisedWork, { method: 'POST' });
  assert.equal(queued.status, 200, await queued.text());
  const held = await wait(workView, value => value.execution.providerWaiting && value.artifacts.length === 1, 'retained file and allowance hold');
  assert.equal(held.execution.recoveryRequired, false);
  const originalPath = join(revisionDirectory, 'workspace', 'retained.txt');
  assert.equal(await readFile(originalPath, 'utf8'), 'Keep this exact effect.\n');
  const originalMtime = (await stat(originalPath, { bigint: true })).mtimeNs;
  const receipt = await wait(() => get('/__autonomous/status'), value => value.continuations.some(c => c.status === 'queued'), 'durable continuation');
  const continuation = receipt.continuations.find(c => c.status === 'queued').id;
  const revisionTask = 'Change the purpose: produce a planning brief instead.';
  const composer = revisionPage.getByRole('textbox', { name: 'Message ' + title, exact: true });
  await composer.fill(revisionTask);
  await revisionPage.getByRole('button', { name: 'Send message', exact: true }).click();
  await revisionPage.getByText('Revision accepted. [Synthetic fixture]', { exact: true }).waitFor();
  await wait(workView, value => value.page.status !== 'working' && value.messages.some(m => m.role === 'user' && m.content === revisionTask), 'actual user revision');
  assert.equal((await get('/__autonomous/status')).continuations.find(c => c.id === continuation).status, 'queued');
  assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, 1);
  assert.equal((await stat(originalPath, { bigint: true })).mtimeNs, originalMtime);
  checks.push('a real user revises the same held Work while its confirmed file and pending SELF continuation remain intact');
  if (learned) {
    // Retain the original source only after the foreground revision settles.
    // The next autonomous decision must obtain it from the persisted journal.
    const saved = await fetch(base + '/api/pages/' + sourceWork + '/posture/examples', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sourceMessageId: sourceMessage.id, excerpt: sourceMessage.content,
        title: 'Planning hypothesis selection',
        note: 'For a planning brief, choose planning-hypothesis.md, not release-evidence.md. Keep the hypothesis unverified.' }),
    });
    assert.equal(saved.status, 201, await saved.text());
  }

  await stop(server);
  server = start(revisionDirectory, true, learned);
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'purpose-revision restart');
  await revisionPage.reload();
  await composer.waitFor();
  assert.equal((await get('/__autonomous/status')).requests, 0);
  assert.equal((await get('/__autonomous/status')).continuations.find(c => c.id === continuation).status, 'queued');
  await revisionPage.getByRole('button', { name: 'Activity', exact: true }).click();
  await revisionPage.getByRole('spinbutton', { name: 'Requests per week', exact: true }).fill('20');
  await revisionPage.getByRole('button', { name: 'Save limit', exact: true }).click();
  try {
    const completed = await wait(() => get('/__autonomous/status'),
      value => learned
        ? value.continuations.some(c => c.parent === continuation && c.status === 'settled')
        : value.continuations.some(c => c.id === continuation && c.status === 'settled'),
      learned ? 'learned retained continuation yields and its child settles' : 'isolated retained continuation settles');
    if (learned) {
      // Four main rounds finish search, inspect, read and write. The next
      // admitted activation must deliver that same file, without rewriting it.
      assert.equal(completed.continuations.find(c => c.id === continuation).status, 'uncertain');
      assert.equal(completed.continuations.filter(c => c.parent === continuation).length, 1);
      const finished = await workView();
      assert.deepEqual(finished.artifacts.map(a => a.path).sort(), ['planning-brief.md', 'retained.txt']);
      checks.push('the local main-round boundary yields to one causally linked autonomous activation and preserves the completed file');
    }
  } catch (error) {
    // Surface the actual terminal Work state, physical allowance, and
    // synthetic provider traffic before tearing down the persistent World.
    const [execution, allowance, trace] = await Promise.allSettled([
      workView(), get('/api/pulse/weekly-usage'), get('/__autonomous/status'),
    ]);
    console.error(JSON.stringify({ learned, continuation, execution, allowance, trace }));
    throw error;
  }
  const revisedHome = await wait(() => get('/api/pages/home'), value => value.page.status === 'idle'
    && value.messages.some(m => m.activation === 'work_report' && m.sourcePageId === revisedWork && m.reportedArtifact), 'revised result reaches Home');
  const revisedReport = revisedHome.messages.find(m => m.activation === 'work_report' && m.sourcePageId === revisedWork && m.reportedArtifact);
  assert.ok(revisedReport.sourceMessageId);
  const inputs = (await get('/__autonomous/status')).resumeInputs.filter(r => r.context.startsWith('work:'));
  assert.ok(inputs.length > 0 && inputs.every(r => r.latestUser === revisionTask));
  assert.equal(await readFile(originalPath, 'utf8'), 'Keep this exact effect.\n');
  assert.equal((await stat(originalPath, { bigint: true })).mtimeNs, originalMtime);
  const brief = '# Planning brief\nVerify the assumptions before release.\n';
  assert.equal(await readFile(join(revisionDirectory, 'workspace', 'planning-brief.md'), 'utf8'), brief);
  const resumedUsage = await wait(() => get('/api/pulse/weekly-usage'), value =>
    value.usage.consumed === value.usage.states.completed && value.usage.consumed > 1, 'settled allowance accounting');
  assert.ok(resumedUsage.usage.consumed <= 20);
  assert.equal(resumedUsage.usage.consumed, 1 + (await get('/__autonomous/status')).requests);
  await revisionPage.getByRole('button', { name: 'Pause autonomous practice', exact: true }).click();
  await revisionPage.getByText('Autonomous model requests are disabled.', { exact: true }).waitFor();
  await revisionPage.getByRole('button', { name: 'Close dialog', exact: true }).click();
  await revisionPage.goto(base);
  const reportArticle = revisionPage.locator('#message-' + revisedReport.id);
  assert.equal(revisedReport.reportedArtifact.path, 'planning-brief.md');
  assert.equal(revisedReport.reportedArtifact.pageId, revisedWork);
  if (learned) {
    assert.equal(revisedReport.inputArtifact.pageId, sourceWork);
    assert.equal(revisedReport.inputArtifact.path, 'planning-hypothesis.md');
  }
  const outputCard = learned ? reportArticle.locator('[aria-label="File delivered from Work"]') : reportArticle;
  const downloadBrief = async (screenshot) => {
    // The report starts collapsed. Open its version-checked original before
    // downloading, just as the person must do on Home after each restart.
    await outputCard.getByRole('button', { name: 'Open verified file', exact: true }).click();
    await outputCard.getByText('Verify the assumptions before release.', { exact: true }).waitFor();
    const button = outputCard.getByRole('button', { name: 'Download file', exact: true });
    await button.waitFor({ state: 'visible' });
    const [download] = await Promise.all([
      revisionPage.waitForEvent('download'), button.click(),
    ]);
    assert.equal(download.suggestedFilename(), 'planning-brief.md');
    const bytes = await readFile(await download.path());
    assert.equal(bytes.toString('utf8'), brief);
    assert.equal(createHash('sha256').update(bytes).digest('hex'), revisedReport.reportedArtifact.sha256);
    await revisionPage.screenshot({ path: join(output, learned ? 'learned-' + screenshot : screenshot) });
    await outputCard.getByRole('button', { name: 'Close file preview', exact: true }).click();
  };
  await downloadBrief('revised-home-delivery.png');
  await reportArticle.locator('.source-line a.session-link').click();
  await revisionPage.getByRole('heading', { name: title, exact: true }).waitFor();
  await revisionPage.getByRole('button', { name: /planning-brief\.md/ }).click();
  await revisionPage.getByText('Verify the assumptions before release.', { exact: true }).waitFor();
  checks.push('restoring allowance after restart uses the actual revised user message, produces a different file without replay and delivers exact bytes to Home');

  await stop(server);
  server = start(revisionDirectory, true, learned);
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'paused result restart');
  await revisionPage.goto(base);
  await downloadBrief('revised-home-restart.png');
  assert.equal((await get('/__autonomous/status')).requests, 0);
  assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, resumedUsage.usage.consumed);
  assert.equal((await stat(originalPath, { bigint: true })).mtimeNs, originalMtime);
  checks.push('paused restart preserves the revised Home deliverable, original effect and allowance without further provider requests');
  if (learned) {
    const inputCard = reportArticle.locator('[aria-label="Verified source file read for this result"]');
    await inputCard.getByRole('button', { name: 'Open verified file' }).click();
    const [inputDownload] = await Promise.all([
      revisionPage.waitForEvent('download'),
      inputCard.getByRole('button', { name: 'Download file' }).click(),
    ]);
    const bytes = await readFile(await inputDownload.path());
    assert.equal(bytes.toString('utf8'), 'Verify the assumptions before release.\n');
    assert.equal(createHash('sha256').update(bytes).digest('hex'), revisedReport.inputArtifact.sha256);
    await inputCard.getByRole('link', { name: 'Open original source Work' }).click();
    await revisionPage.getByRole('heading', { name: 'Planning source Work', exact: true }).waitFor();
    assert.equal((await get('/__autonomous/status')).requests, 0);
    checks.push('the persisted prior Work example changes the resumed decision to a version-locked source read, exact new file, and original source return after restart');
  }
  await revisionPage.close();
  await stop(server);
  }
  // Exercise first activations with ample allowance, without the earlier
  // budget-resume path. The native API covers both independently as well.
  for (const boundary of ['create', 'report']) {
    const longDirectory = join(directory, 'first-boundary-' + boundary);
    await mkdir(longDirectory);
    server = start(longDirectory, false, false, boundary);
    await wait(() => fetch(base + '/api/health'), value => value.ok, 'first boundary server');
    const longPage = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    longPage.on('pageerror', error => errors.push(error.message));
    await longPage.goto(base);
    await longPage.getByRole('button', { name: 'Activity', exact: true }).click();
    await longPage.getByRole('spinbutton', { name: 'Requests per week', exact: true }).fill('30');
    await longPage.getByRole('button', { name: 'Start autonomous practice', exact: true }).click();
    let delivered;
    try {
      delivered = await wait(() => get('/api/pages/home'), value => value.page.status === 'idle'
        && value.messages.some(m => m.activation === 'work_report' && m.reportedArtifact?.path === 'practice.txt'),
        'first activation ' + boundary + ' handoff reaches Home');
    } catch (error) {
      console.error(JSON.stringify({ boundary, trace: await get('/__autonomous/status'),
        usage: await get('/api/pulse/weekly-usage') }));
      throw error;
    }
    const reports = delivered.messages.filter(m => m.activation === 'work_report' && m.reportedArtifact?.path === 'practice.txt');
    assert.equal(reports.length, 1);
    const report = reports[0];
    const work = report.sourcePageId;
    assert.equal(report.reportedArtifact.pageId, work);
    assert.ok(report.sourceMessageId);
    assert.equal((await get('/api/bootstrap')).pages.filter(p => p.title === 'A small practice').length, 1);
    const trace = await get('/__autonomous/status');
    assert.equal(trace.departures.length, 1);
    if (boundary === 'create') {
      assert.equal(trace.continuations.length, 1);
      assert.equal(trace.continuations[0].parent, trace.departures[0].id);
      assert.equal(trace.continuations[0].status, 'settled');
      assert.ok(trace.requestTrace.some(request => request.toolResults?.some(result =>
        result.output?.recent_requests?.some(item => item.status === 'cancelled' &&
          item.error_code === 'source_did_not_settle' && item.event_id === null))));
    } else {
      assert.equal(trace.continuations.length, 0);
    }
    assert.deepEqual(trace.userRoots, []);
    const usage = await wait(() => get('/api/pulse/weekly-usage'), value =>
      value.usage.states.completed === trace.requests && value.usage.consumed === trace.requests,
      'first boundary physical accounting');
    assert.ok(usage.usage.consumed > 0 && usage.usage.consumed < 30);
    await longPage.getByRole('button', { name: 'Pause autonomous practice', exact: true }).click();
    await longPage.getByText('Autonomous model requests are disabled.', { exact: true }).waitFor();
    await longPage.getByRole('button', { name: 'Close dialog', exact: true }).click();
    await longPage.goto(base);
    const downloadOriginal = async () => {
      const article = longPage.locator('#message-' + report.id);
      await article.getByRole('button', { name: 'Open verified file', exact: true }).click();
      const [download] = await Promise.all([longPage.waitForEvent('download'),
        article.getByRole('button', { name: 'Download file', exact: true }).click()]);
      const bytes = await readFile(await download.path());
      assert.equal(bytes.toString('utf8'), 'A persisted result from explicitly synthetic autonomous practice.\n');
      assert.equal(createHash('sha256').update(bytes).digest('hex'), report.reportedArtifact.sha256);
      await article.getByRole('button', { name: 'Close file preview', exact: true }).click();
    };
    await downloadOriginal();
    await longPage.locator('#message-' + report.id).locator('.source-line a.session-link').click();
    await longPage.getByRole('heading', { name: 'A small practice', exact: true }).waitFor();
    const file = join(longDirectory, 'workspace', 'practice.txt');
    const mtime = (await stat(file, { bigint: true })).mtimeNs;
    await stop(server);
    server = start(longDirectory, false, false, boundary);
    await wait(() => fetch(base + '/api/health'), value => value.ok, 'first boundary restart');
    await longPage.goto(base);
    await downloadOriginal();
    assert.equal((await stat(file, { bigint: true })).mtimeNs, mtime);
    assert.equal((await get('/__autonomous/status')).requests, 0);
    assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, usage.usage.consumed);
    await longPage.screenshot({ path: join(output, 'first-boundary-' + boundary + '.png') });
    checks.push('first autonomous ' + boundary + ' handoff completes within its original allowance, reaches Home and survives restart');
    await longPage.close();
    await stop(server);
  }
  // Learn in an ordinary user Work, restart, then start a genuinely new SELF
  // departure through Activity. No lesson-seeding endpoint or Work B prompt.
  const crossDirectory = join(directory, 'cross-work-correction');
  await mkdir(crossDirectory);
  server = start(crossDirectory, false, false, null, true);
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'cross-Work source server');
  const crossPage = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  crossPage.on('pageerror', error => errors.push(error.message));
  await crossPage.goto(base);
  await crossPage.getByRole('button', { name: 'Create a page', exact: true }).click();
  await crossPage.getByRole('textbox', { name: 'Page name', exact: true }).fill('Planning source Work');
  await crossPage.getByRole('textbox', { name: 'Where should we begin?', exact: true })
    .fill('Prepare the release evidence and the planning hypothesis for later use.');
  await crossPage.getByRole('button', { name: 'Create page', exact: true }).click();
  await crossPage.getByRole('heading', { name: 'Planning source Work', exact: true }).waitFor();
  const sourceId = decodeURIComponent(new URL(crossPage.url()).pathname.split('/').pop());
  const sourcePath = '/api/pages/' + sourceId;
  const original = await wait(() => get(sourcePath), value => value.page.status === 'idle'
    && value.artifacts.length === 2 && value.messages.some(m => m.content ===
      'Use the release evidence as the basis of the next planning brief. [Synthetic fixture]'), 'original wrong recommendation and two files');
  const originalResult = original.messages.find(m => m.role === 'assistant' && m.content ===
    'Use the release evidence as the basis of the next planning brief. [Synthetic fixture]');
  const correction = 'That is the wrong source for planning. Treat the planning hypothesis as unverified and use it instead of release evidence.';
  await crossPage.getByRole('textbox', { name: 'Message Planning source Work', exact: true }).fill(correction);
  await crossPage.getByRole('button', { name: 'Send message', exact: true }).click();
  await crossPage.getByText('Correction retained. [Synthetic fixture]', { exact: true }).waitFor();
  const learnedSource = await wait(() => get(sourcePath), value => value.page.status === 'idle'
    && value.messages.some(m => m.role === 'user' && m.content === correction), 'ordinary correction settled');
  const feedback = learnedSource.messages.find(m => m.role === 'user' && m.content === correction);
  const journal = await wait(() => get(sourcePath + '/posture'), value => value.experiences.length === 1,
    'native posture.remember saves the correction');
  const lesson = journal.experiences[0];
  assert.equal(lesson.lesson, 'For a planning brief, choose planning-hypothesis.md, not release-evidence.md. Keep the hypothesis unverified.');
  assert.ok(originalResult.id && feedback.id && originalResult.id !== feedback.id);
  const before = await get('/__autonomous/status');
  assert.deepEqual(before.departures, []);
  const worldId = (await get('/api/pulse/observation')).workspaceId;
  const hypothesisFile = join(crossDirectory, 'workspace', 'planning-hypothesis.md');
  const originalBytes = await readFile(hypothesisFile);
  const originalTime = (await stat(hypothesisFile, { bigint: true })).mtimeNs;
  await crossPage.goto(base);
  await stop(server);
  server = start(crossDirectory, false, false, null, true);
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'cross-Work restart');
  await crossPage.reload();
  assert.equal((await get('/api/pulse/observation')).workspaceId, worldId);
  assert.equal((await get(sourcePath + '/posture')).experiences[0].id, lesson.id);
  assert.equal((await get('/__autonomous/status')).requests, 0);
  await crossPage.getByRole('button', { name: 'Activity', exact: true }).click();
  await crossPage.getByRole('spinbutton', { name: 'Requests per week', exact: true }).fill('30');
  await crossPage.getByRole('button', { name: 'Start autonomous practice', exact: true }).click();
  let crossHome;
  try {
    crossHome = await wait(() => get('/api/pages/home'), value => value.page.status === 'idle'
      && value.messages.some(m => m.activation === 'work_report' && m.reportedArtifact?.path === 'planning-brief.md'),
      'new autonomous Work delivers the planning brief');
  } catch (error) {
    console.error(JSON.stringify({ trace: await get('/__autonomous/status'),
      usage: await get('/api/pulse/weekly-usage'), pages: await get('/api/bootstrap') }));
    throw error;
  }
  const crossReport = crossHome.messages.find(m => m.activation === 'work_report' &&
    m.reportedArtifact?.path === 'planning-brief.md');
  assert.notEqual(crossReport.sourcePageId, sourceId);
  assert.equal(crossReport.inputArtifact.pageId, sourceId);
  assert.equal(crossReport.inputArtifact.path, 'planning-hypothesis.md');
  assert.equal(crossReport.inputArtifact.sha256, createHash('sha256').update(originalBytes).digest('hex'));
  const newWork = await get('/api/pages/' + crossReport.sourcePageId);
  assert.equal(newWork.page.title, 'Autonomous planning brief');
  assert.equal(newWork.messages.filter(m => m.role === 'user').length, 0);
  const trace = await get('/__autonomous/status');
  assert.equal(trace.departures.length, 1);
  assert.equal(trace.departures[0].source, 'self');
  assert.deepEqual([...trace.userRoots].sort(), [...before.userRoots].sort());
  assert.ok(trace.requestTrace.some(r => r.context.startsWith('work:') && r.kind === 'expert' && r.experienceCount > 0));
  assert.ok(trace.requestTrace.some(r => r.context.startsWith('work:') && r.admittedAdvice));
  const crossUsage = await wait(() => get('/api/pulse/weekly-usage'), value =>
    value.usage.consumed === trace.requests && value.usage.states.completed === trace.requests, 'cross-Work request accounting');
  assert.ok(crossUsage.usage.consumed > 0 && crossUsage.usage.consumed <= 30);
  await crossPage.getByRole('button', { name: 'Pause autonomous practice', exact: true }).click();
  await crossPage.getByText('Autonomous model requests are disabled.', { exact: true }).waitFor();
  await crossPage.getByRole('button', { name: 'Close dialog', exact: true }).click();
  await crossPage.goto(base);
  const crossArticle = crossPage.locator('#message-' + crossReport.id);
  const downloadCross = async (label, expected, digest, article = crossArticle) => {
    const card = article.locator('[aria-label="' + label + '"]');
    await card.getByRole('button', { name: 'Open verified file', exact: true }).click();
    const [download] = await Promise.all([crossPage.waitForEvent('download'),
      card.getByRole('button', { name: 'Download file', exact: true }).click()]);
    const bytes = await readFile(await download.path());
    assert.equal(bytes.toString('utf8'), expected);
    assert.equal(createHash('sha256').update(bytes).digest('hex'), digest);
    await card.getByRole('button', { name: 'Close file preview', exact: true }).click();
  };
  await downloadCross('File delivered from Work', '# Planning brief\n' + originalBytes.toString('utf8'),
    crossReport.reportedArtifact.sha256);
  await downloadCross('Verified source file read for this result', originalBytes.toString('utf8'),
    crossReport.inputArtifact.sha256);
  await crossArticle.locator('.source-line a.session-link').click();
  await crossPage.getByRole('heading', { name: 'Autonomous planning brief', exact: true }).waitFor();
  const finalPath = join(crossDirectory, 'workspace', 'planning-brief.md');
  const finalTime = (await stat(finalPath, { bigint: true })).mtimeNs;
  await stop(server);
  server = start(crossDirectory, false, false, null, true);
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'cross-Work paused restart');
  await crossPage.goto(base);
  await downloadCross('File delivered from Work', '# Planning brief\n' + originalBytes.toString('utf8'),
    crossReport.reportedArtifact.sha256);
  await crossPage.screenshot({ path: join(output, 'cross-work-correction.png') });
  assert.equal((await stat(hypothesisFile, { bigint: true })).mtimeNs, originalTime);
  assert.equal((await stat(finalPath, { bigint: true })).mtimeNs, finalTime);
  assert.equal((await get('/__autonomous/status')).requests, 0);
  assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, crossUsage.usage.consumed);
  checks.push('ordinary user correction becomes native experience; after restart a new SELF Work chooses the pinned hypothesis and returns a distinct downloadable file');
  // Refine that very lesson from the receiving autonomous Work, not its origin.
  await crossArticle.locator('.source-line a.session-link').click();
  await crossPage.getByRole('heading', { name: 'Autonomous planning brief', exact: true }).waitFor();
  const secondCorrection = 'The planning assumptions are now settled. For the next brief use verified release evidence, not the old hypothesis. Internal review detail: meeting moved.';
  await crossPage.getByRole('textbox', { name: 'Message Autonomous planning brief', exact: true }).fill(secondCorrection);
  await crossPage.getByRole('button', { name: 'Send message', exact: true }).click();
  await crossPage.getByText('Updated the shared lesson. [Synthetic fixture]', { exact: true }).waitFor();
  const revisedJournal = await wait(() => get(sourcePath + '/posture'), value =>
    value.experiences.length === 1 && value.experiences[0].revision === lesson.revision + 1,
    'receiving Work correction commits the original lesson revision');
  assert.equal(revisedJournal.experiences[0].id, lesson.id);
  assert.equal(revisedJournal.experiences[0].lesson,
    'When the planning assumptions are settled, choose verified release-evidence.md for the next brief.');
  await stop(server);
  server = start(crossDirectory, false, false, null, true);
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'revised lesson restart');
  await crossPage.goto(base);
  await crossPage.getByRole('button', { name: 'Create a page', exact: true }).click();
  await crossPage.getByRole('textbox', { name: 'Page name', exact: true }).fill('Next planning brief');
  await crossPage.getByRole('textbox', { name: 'Where should we begin?', exact: true })
    .fill('Prepare the next brief now that the assumptions are settled, using the earlier Planning source Work.');
  await crossPage.getByRole('button', { name: 'Create page', exact: true }).click();
  await crossPage.getByRole('heading', { name: 'Next planning brief', exact: true }).waitFor();
  const nextId = decodeURIComponent(new URL(crossPage.url()).pathname.split('/').pop());
  assert.notEqual(nextId, crossReport.sourcePageId);
  const nextHome = await wait(() => get('/api/pages/home'), value =>
    value.messages.some(m => m.activation === 'work_report' && m.reportedArtifact?.path === 'next-brief.md'),
    'new Work delivers a revised brief');
  const nextReport = nextHome.messages.find(m => m.activation === 'work_report' &&
    m.reportedArtifact?.path === 'next-brief.md');
  assert.equal(nextReport.sourcePageId, nextId);
  assert.equal(nextReport.inputArtifact.pageId, sourceId);
  assert.equal(nextReport.inputArtifact.path, 'release-evidence.md');
  const releaseBytes = await readFile(join(crossDirectory, 'workspace', 'release-evidence.md'));
  assert.equal(nextReport.inputArtifact.sha256, createHash('sha256').update(releaseBytes).digest('hex'));
  await crossPage.goto(base);
  const nextArticle = crossPage.locator('#message-' + nextReport.id);
  await downloadCross('File delivered from Work', '# Planning brief\n' + releaseBytes.toString('utf8'),
    nextReport.reportedArtifact.sha256, nextArticle);
  await downloadCross('File delivered from Work', '# Planning brief\n' + originalBytes.toString('utf8'),
    crossReport.reportedArtifact.sha256);
  assert.equal((await stat(finalPath, { bigint: true })).mtimeNs, finalTime);
  checks.push('a correction in the receiving SELF Work revises the original shared lesson; a fresh Work after restart reads a different pinned source and delivers a separate file without changing history');
  await crossPage.close();
  await stop(server);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ passed: checks.length, checks, output,
    modelEvidence: 'explicit synthetic HTTP decisions; production World/Kernel/SQLite/files/accounting' }));
} finally {
  await browser?.close();
  await stop(server);
  await rm(directory, { recursive: true, force: true });
}

// Exercise the live same-Work intervention in its own isolated browser World.
await import('./inflight_reentry_flow.mjs');

// Exercise rephrasing, exact-match precedence and set conditioning in separate Worlds.
for (const shared of ['0', '1', '2', '3']) {
  await new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [join(root, 'tests/browser/native_activity_flow.mjs')], {
      env: { ...process.env, PER_PULSE_SHARED_ACTIVITY_EXPERIENCE: shared },
      stdio: 'inherit',
    });
    child.once('error', reject);
    child.once('exit', (code, signal) => {
      if (code === 0) resolve();
      else reject(new Error('Native activity journey failed (shared=' + shared +
        ', exit=' + code + ', signal=' + signal + ')'));
    });
  });
}
