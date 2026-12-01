/** Native SELF -> web observation -> file/report -> source -> restart/recall.
 * Model and website HTTP are explicit synthetic fixtures. TLS is tested separately.
 * Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, mkdir, rm, writeFile, readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const directory = await mkdtemp(join(tmpdir(), 'per-pulse-web-reading-'));
const output = process.env.PER_PULSE_WEB_SCREENSHOTS || await mkdtemp(join(tmpdir(), 'per-pulse-web-screenshots-'));
await mkdir(output, { recursive: true });
const socket = createServer();
await new Promise(done => socket.listen(0, '127.0.0.1', done));
const port = socket.address().port;
await new Promise(done => socket.close(done));
const base = `http://127.0.0.1:${port}`, sourceUrl = 'https://reading.example/field-notes';
let serverLog = '', browser, page;
const checks = [], errors = [];
const installedPython = process.env.PER_PULSE_INSTALLED_PYTHON;
const start = () => {
  const environment = { ...process.env };
  if (installedPython) {
    delete environment.PYTHONPATH;
    delete environment.PYTHONHOME;
    for (const key of Object.keys(environment)) if (key.startsWith('P_PULSE_')) delete environment[key];
  } else environment.PYTHONPATH = join(root, 'src');
  const child = spawn(installedPython || process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'), [
    join(root, 'tests/browser/web_read_server.py'), '--data-dir', directory, '--port', String(port),
    ...(installedPython ? ['--installed'] : []),
  ], { cwd: installedPython ? directory : root, env: environment, stdio: ['ignore', 'pipe', 'pipe'] });
  child.stderr.on('data', data => { serverLog += data; });
  return child;
};
const stop = async child => {
  if (child.exitCode !== null || child.signalCode !== null) return;
  const exited = new Promise(done => child.once('exit', done));
  child.kill('SIGTERM');
  const force = setTimeout(() => child.kill('SIGKILL'), 10000);
  await exited; clearTimeout(force);
};
const get = async path => { const response = await fetch(base + path); assert.ok(response.ok); return response.json(); };
const wait = async (read, ready, label) => {
  const end = Date.now() + 30000;
  while (Date.now() < end) {
    try { const value = await read(); if (ready(value)) return value; } catch {}
    await new Promise(done => setTimeout(done, 80));
  }
  throw new Error(`Timed out: ${label}\n${serverLog}`);
};
let server = start();
try {
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'native server');
  browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
    args: process.env.PLAYWRIGHT_CHROMIUM_ARGS ? JSON.parse(process.env.PLAYWRIGHT_CHROMIUM_ARGS) : undefined });
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  await context.route(sourceUrl, route => route.fulfill({ contentType: 'text/html',
    body: '<h1>Explicit synthetic website fixture</h1><p>Original field observation: café 山川 🌍.</p>' }));
  page = await context.newPage(); page.on('pageerror', error => errors.push(error.message));
  await page.goto(base);
  await page.getByRole('button', { name: 'Activity', exact: true }).click();
  await page.getByRole('spinbutton', { name: 'Requests per week', exact: true }).fill('20');
  await page.getByRole('button', { name: 'Start autonomous practice', exact: true }).click();
  const bootstrap = await wait(() => get('/api/bootstrap'), value => value.pages.some(p => p.title === 'Reading expedition'), 'native Work');
  const work = bootstrap.pages.find(p => p.title === 'Reading expedition').id;
  const view = await wait(() => get('/api/pages/' + work), value => value.page.status === 'idle' && value.artifacts.length === 1, 'saved sourced file');
  const source = view.execution.webSources.items[0];
  assert.equal(source.url, sourceUrl); assert.equal(source.truncated, true);
  const home = await wait(() => get('/api/pages/home'), value => value.messages.some(m => m.sourcePageId === work), 'Home report');
  const status = await get('/__web/status');
  assert.equal(status.installed, Boolean(installedPython));
  const usage = await wait(() => get('/api/pulse/weekly-usage'), value => value.usage.consumed === status.requests
    && value.usage.states.completed === status.requests, 'all model requests accounted');
  assert.equal(status.webRequests, 1);
  checks.push('one global enable reaches native SELF, Work, a partial web observation, a real file and a sourced Home report under weekly accounting');
  await page.getByRole('button', { name: 'Pause autonomous practice', exact: true }).click();
  // Closing Activity must not trap the user behind a pending native weekly update.
  // The native operation continues, so verify its outcome before navigating.
  await page.getByRole('button', { name: 'Close dialog', exact: true }).click();
  await page.locator('.pulse-activity-dialog').waitFor({ state: 'detached' });
  await wait(() => get('/api/pulse/weekly-usage'),
    value => value.usage.enabled === false, 'autonomous practice paused');
  const report = home.messages.find(m => m.sourcePageId === work);
  await page.locator('#message-' + report.id).locator('.source-line a.session-link').click();
  await page.getByRole('heading', { name: 'Reading expedition', exact: true }).waitFor();
  // More than the old 128-action global scan, through ordinary foreground turns.
  for (let batch = 0; batch < 6; batch++) {
    const task = 'READ_HISTORY_BATCH:' + batch;
    await page.getByRole('textbox', { name: /^Message / }).fill(task);
    await page.getByRole('button', { name: 'Send message', exact: true }).click();
    await page.getByText('Read 22 retained notes. ' + task, { exact: true }).waitFor({ timeout: 60000 });
    await wait(() => get('/api/pages/' + work), value => value.page.status === 'idle'
      && value.messages.at(-1).content === 'Read 22 retained notes. ' + task, 'later read batch settled');
  }
  const longView = await get('/api/pages/' + work);
  assert.deepEqual(longView.execution.webSources.items, [source]);
  assert.equal(longView.execution.webSources.truncated, false);
  assert.equal((await get('/__web/status')).webRequests, 1);
  checks.push('132 later native file reads leave the original web observation discoverable without refetch');
  await page.locator('.web-sources summary').click();
  await page.getByText("Only part of this page's text was read.", { exact: true }).waitFor();
  const link = page.locator('.web-sources a');
  assert.equal(await link.getAttribute('href'), sourceUrl);
  assert.equal(await link.getAttribute('rel'), 'noopener noreferrer');
  const popupPromise = context.waitForEvent('page'); await link.click();
  const popup = await popupPromise; await popup.waitForLoadState();
  assert.equal(popup.url(), sourceUrl); await popup.close();
  await page.getByRole('button', { name: 'View saved text', exact: true }).click();
  const saved = page.locator('.web-observation-text');
  await saved.waitFor();
  assert.match(await saved.textContent(), /Original field observation: café 山川 🌍/);
  const originalReceipt = await get('/api/pages/' + work + '/execution/web/' + source.actionId);
  assert.equal(await saved.textContent(), originalReceipt.content);
  assert.equal(originalReceipt.source.url, sourceUrl);
  assert.equal(originalReceipt.textEnd - originalReceipt.textStart, [...originalReceipt.content].length);
  assert.equal((await get('/__web/status')).webRequests, 1);
  const savedFind = page.getByRole('searchbox', { name: 'Find exact text in this saved observation' });
  const savedExcerpt = page.getByRole('textbox', { name: 'Exact original passage' });
  await savedFind.fill('café 山川 🌍');
  await page.getByRole('button', { name: 'Find next match' }).click();
  assert.equal(await saved.locator('mark').textContent(), 'café 山川 🌍');
  await page.getByRole('button', { name: 'Use passage around match' }).click();
  // React updates the controlled textarea asynchronously. Wait for the exact
  // source slice instead of sampling a stale value after the click.
  await page.waitForFunction(content => {
    const value = document.querySelector('.web-observation-example textarea')?.value;
    return Boolean(value && value.includes('Original field observation: café 山川 🌍.')
      && content.includes(value));
  }, originalReceipt.content);
  const searchedPassage = await savedExcerpt.inputValue();
  assert.ok(searchedPassage.includes('Original field observation: café 山川 🌍.'),
    'finding a retained source can stage an exact contextual passage for later Work');
  assert.ok(originalReceipt.content.includes(searchedPassage),
    'the staged context must be one exact contiguous piece of the retained source: '
    + JSON.stringify({ expectedLength: originalReceipt.content.length, excerptLength: searchedPassage.length,
      expectedHead: originalReceipt.content.slice(0, 260),
      excerptHead: searchedPassage.slice(0, 260),
      index: originalReceipt.content.indexOf(searchedPassage) }));
  await savedFind.fill('absent evidence term');
  await page.getByRole('button', { name: 'Find next match' }).click();
  await page.locator('.web-observation-find [role="status"]').getByText('No match in the saved observation.').waitFor();
  await savedFind.fill('');
  await savedExcerpt.fill('');
  assert.equal((await get('/__web/status')).webRequests, 1, 'finding saved text must not re-fetch live source');
  checks.push('find exact retained evidence, stage its context for another Work, and report local misses without re-fetch');
  const selectedWebPassage = 'Original field observation: café 山川 🌍.';
  const useSelection = page.getByRole('button', { name: 'Use selected passage', exact: true });
  const excerptEditor = page.getByRole('textbox', { name: 'Exact original passage' });
  await useSelection.click();
  await page.getByText('Select text within the saved observation above, then choose Use selected passage.', { exact: true }).waitFor();
  assert.equal(await excerptEditor.inputValue(), '', 'no selection cannot create an attributed excerpt');
  await saved.evaluate((element, passage) => {
    const original = element.firstChild;
    const start = element.textContent.indexOf(passage);
    if (!original || start < 0) throw new Error('Expected exact saved passage');
    const selection = window.getSelection();
    const range = document.createRange();
    range.setStart(original, start);
    range.setEnd(original, start + passage.length);
    selection.removeAllRanges();
    selection.addRange(range);
  }, selectedWebPassage);
  await useSelection.click();
  assert.equal(await excerptEditor.inputValue(), selectedWebPassage);
  await excerptEditor.fill('Manual edit');
  await page.locator('.web-observation-example h4').evaluate(element => {
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(element);
    selection.removeAllRanges();
    selection.addRange(range);
  });
  await useSelection.click();
  assert.equal(await excerptEditor.inputValue(), 'Manual edit',
    'a selection outside the saved observation cannot overwrite a manual excerpt');
  await excerptEditor.fill(searchedPassage);
  await page.getByRole('textbox', { name: 'What should later work notice? (optional)' })
    .fill('Compare this observed version with the later task.');
  // Hold the actual POST so a slow save cannot make an edited passage look persisted.
  let saveEntered;
  let releaseSave;
  const saveIntercepted = new Promise(resolve => { saveEntered = resolve; });
  const savedResponseHeld = new Promise(resolve => { releaseSave = resolve; });
  const savePattern = '**/api/pages/*/posture/web-examples';
  await page.route(savePattern, async route => {
    saveEntered();
    await savedResponseHeld;
    await route.continue();
  });
  await page.getByRole('button', { name: 'Keep this passage' }).click();
  try {
    await saveIntercepted;
    assert.equal(await page.getByRole('textbox', { name: 'Exact original passage' }).isDisabled(), true);
    assert.equal(await page.getByRole('textbox', { name: 'What should later work notice? (optional)' }).isDisabled(), true);
    assert.equal(await page.getByRole('button', { name: 'Continue in a new Work' }).count(), 0);
  } finally {
    releaseSave();
  }
  await page.getByText('Saved for your later Works.', { exact: false }).waitFor();
  await page.unroute(savePattern);
  assert.equal(await page.getByRole('textbox', { name: 'Exact original passage' }).isEnabled(), true);
  const retained = (await get('/api/pages/' + work + '/posture')).experiences.find(
    item => item.sourceKind === 'web' && item.excerpt === searchedPassage);
  assert.ok(retained);
  assert.equal(retained.source.web_receipt_id, source.actionId);
  assert.equal(retained.source.capture_kind, 'operator_selected_web_example');
  assert.equal((await get('/__web/status')).webRequests, 1);
  checks.push('the user retains an exact passage from the observed webpage in native Posture without new model or website requests');
  await page.getByRole('button', { name: 'Review saved experience', exact: true }).click();
  await page.getByRole('dialog', { name: 'Lessons and examples' }).waitFor();
  await page.getByRole('button', { name: 'Close dialog', exact: true }).click();
  await page.getByRole('button', { name: 'Continue in a new Work', exact: true }).click();
  await page.getByText('This saved experience will accompany the new Work as attributed material', { exact: false }).waitFor();
  await page.locator('#new-page-title').fill('Follow-up comparison');
  await page.locator('#new-page-focus').fill('Use the retained field observation for a new task: compare a second field note.');
  await page.getByRole('button', { name: 'Create page', exact: true }).click();
  await page.getByRole('heading', { name: 'Follow-up comparison', exact: true }).waitFor();
  const followup = await wait(() => get('/api/bootstrap'),
    value => value.pages.some(p => p.title === 'Follow-up comparison'), 'follow-up Work');
  const followupId = followup.pages.find(p => p.title === 'Follow-up comparison').id;
  const followupView = await wait(() => get('/api/pages/' + followupId),
    value => value.messages.some(m => m.content === 'The follow-up Work completed a separate field-note comparison.'),
    'follow-up Work finished');
  assert.equal(followupView.page.sourcePageId, work);
  assert.equal(followupView.page.sourceMessageId, null, 'source Work has no invented source message');
  const firstInput = followupView.messages.find(m => m.role === 'user');
  assert.ok(firstInput.content.includes('WEB_EXPERIENCE_JSON'));
  assert.ok(firstInput.content.includes(retained.id));
  // The originating experience is embedded as JSON in the new Work user input:
  // literal LF characters in a saved passage are serialized as \\n.
  const serializedPassage = JSON.stringify(searchedPassage).slice(1, -1);
  assert.ok(firstInput.content.includes(serializedPassage),
    'the full verbatim example, including JSON-escaped line breaks, reaches the later Work');
  assert.ok(firstInput.content.includes('Compare this observed version with the later task.'));
  assert.ok(firstInput.content.includes('My request for this Work:'));
  assert.ok(!firstInput.content.includes(sourceUrl), 'do not copy the source Work private URL');
  assert.ok((await get('/api/pages/' + followupId + '/posture')).experiences.some(item => item.id === retained.id));
  assert.equal((await get('/__web/status')).webRequests, 1, 'new Work reuses retained experience without refetching');
  await page.getByText('The follow-up Work completed a separate field-note comparison.', { exact: true }).waitFor();
  await page.locator('.message-assistant').last().getByRole('button', { name: 'Bring to Home', exact: true }).click();
  await page.getByRole('dialog', { name: 'Bring this back to Home.' }).waitFor();
  await page.getByRole('dialog').getByRole('button', { name: 'Bring to Home', exact: true }).click();
  const returned = await wait(() => get('/api/pages/home'), value => value.messages.some(
    m => m.sourcePageId === followupId && m.content.includes('The follow-up Work completed a separate field-note comparison.')),
    'follow-up result returns to Home');
  assert.ok(returned.messages.some(m => m.sourcePageId === followupId));
  checks.push('a saved observation opens its experience view and a user-authored later Work, then returns its sourced result to Home');
  await page.goto(base + '/page/' + work);
  await page.getByRole('heading', { name: 'Reading expedition', exact: true }).waitFor();
  await page.screenshot({ path: join(output, 'web-source-desktop.png') });
  checks.push('the browser opens the exact retained webpage text and source version alongside the original HTTPS link, without a second network read');
  const draft = 'Keep this reading draft.';
  await page.getByRole('textbox', { name: /^Message / }).fill(draft);
  await page.goto('about:blank'); await stop(server); server = start();
  await wait(() => fetch(base + '/api/health'), value => value.ok, 'restart');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(base + '/page/' + work);
  const composer = page.getByRole('textbox', { name: /^Message / }); await composer.waitFor();
  assert.equal(await composer.inputValue(), draft);
  assert.deepEqual((await get('/api/pages/' + work)).execution.webSources.items, [source]);
  assert.equal((await get('/__web/status')).requests, 0);
  assert.equal((await get('/__web/status')).webRequests, 0);
  await composer.fill('Recall the original webpage from saved history.');
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  await wait(() => get('/api/pages/' + work), value => value.messages.at(-1).content === 'Recovered the original saved webpage observation.', 'history recall');
  await page.getByText('Recovered the original saved webpage observation.', { exact: true }).waitFor();
  assert.equal((await get('/__web/status')).webRequests, 0);
  assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, usage.usage.consumed);
  await page.locator('.web-sources summary').click();
  await page.getByRole('button', { name: 'View saved text', exact: true }).click();
  await page.locator('.web-observation-text').waitFor();
  assert.equal(await page.locator('.web-observation-text').textContent(), originalReceipt.content);
  assert.equal((await get('/__web/status')).webRequests, 0);
  assert.ok((await get('/api/pages/' + work + '/posture')).experiences.some(
    item => item.id === retained.id && item.excerpt === searchedPassage));
  await page.locator('.web-sources').scrollIntoViewIfNeeded();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.screenshot({ path: join(output, 'web-source-mobile.png') });
  checks.push('restart preserves the source and unsent draft; mobile recall reads the original history without refetching or autonomous spending');
  // A saved passage remains usable as a source after restart, without saving it again.
  const savedAfterRestart = (await get('/api/pages/' + work + '/posture')).experiences.filter(
    item => item.sourceKind === 'web' && item.excerpt === searchedPassage);
  assert.equal(savedAfterRestart.length, 1);
  await page.locator('.nav-toggle').click();
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'View this page’s experience', exact: true }).click();
  await page.getByRole('dialog', { name: 'Lessons and examples' }).waitFor();
  await page.getByRole('button', { name: 'Start a Work from this saved experience', exact: true }).click();
  await page.getByText('This saved experience will accompany the new Work as attributed material', { exact: false }).waitFor();
  await page.locator('#new-page-title').fill('Resumed field comparison');
  await page.locator('#new-page-focus').fill('Use the retained field observation for a new task: compare a third field note.');
  await page.getByRole('button', { name: 'Create page', exact: true }).click();
  const resumed = await wait(() => get('/api/bootstrap'),
    value => value.pages.some(p => p.title === 'Resumed field comparison'), 'continued Work after restart');
  const resumedId = resumed.pages.find(p => p.title === 'Resumed field comparison').id;
  const resumedView = await wait(() => get('/api/pages/' + resumedId),
    value => value.messages.some(m => m.content === 'The follow-up Work completed a separate field-note comparison.'),
    'resumed Work result');
  assert.equal(resumedView.page.sourcePageId, work);
  const resumedInput = resumedView.messages.find(m => m.role === 'user');
  assert.ok(resumedInput.content.includes(retained.id));
  assert.ok(resumedInput.content.includes(serializedPassage),
    'restart must preserve the full JSON-serialized original passage');
  assert.ok(resumedInput.content.includes('Compare this observed version with the later task.'));
  assert.ok(!resumedInput.content.includes(sourceUrl));
  assert.equal((await get('/api/pages/' + work + '/posture')).experiences.filter(
    item => item.id === retained.id).length, 1, 'continuation does not save a duplicate experience');
  assert.equal((await get('/__web/status')).webRequests, 0, 'restart continuation does not refetch webpage');
  checks.push('saved web experiences can start a new native Work after restart without resaving or refetching');
  // Verify the post-restart Work produces a new file using the exact retained
  // passage and a real later read, then returns it via the native report path.
  const comparisonPath = 'retained-field-comparison.txt';
  const comparison = await wait(() => get('/api/pages/home'), value => value.messages.some(
    m => m.sourcePageId === resumedId && m.reportedArtifact?.path === comparisonPath),
    'post-restart comparison file reported to Home');
  const comparisonReport = comparison.messages.find(
    m => m.sourcePageId === resumedId && m.reportedArtifact?.path === comparisonPath);
  const expectedComparison = 'Saved observation (' + retained.id + '):\n' + searchedPassage
    + '\n\nLater field note:\nA later field note.\n';
  await page.goto(base + '/');
  const comparisonArticle = page.locator('#message-' + comparisonReport.id);
  await comparisonArticle.getByRole('button', { name: 'Open verified file' }).click();
  const comparisonDownloadEvent = page.waitForEvent('download');
  await comparisonArticle.getByRole('button', { name: 'Download file', exact: true }).click();
  const comparisonDownload = await comparisonDownloadEvent;
  assert.equal(comparisonDownload.suggestedFilename(), comparisonPath);
  const comparisonBytes = await readFile(await comparisonDownload.path());
  assert.equal(comparisonBytes.toString('utf8'), expectedComparison);
  assert.equal(createHash('sha256').update(comparisonBytes).digest('hex'),
    comparisonReport.reportedArtifact.sha256);
  assert.equal((await get('/__web/status')).webRequests, 0);
  checks.push('a restarted Work reads a later note, writes a comparison from the retained passage, and returns verified bytes to Home without refetch');
  await page.goto(base + '/page/' + work);
  await page.getByRole('heading', { name: 'Reading expedition', exact: true }).waitFor();
  // Page status summarizes every visible causal event, including unrelated
  // queued inputs; it is not the settlement contract of this exact Send.
  // Bind each browser submission to its native message and a new Kernel turn.
  const sendAndSettle = async (task, reply) => {
    const before = await get('/api/pages/' + work);
    const previousIds = new Set(before.messages.map(m => m.id));
    const previousTurn = before.execution.turnId;
    let latest = before, messageId, admissionStatus;
    try {
      await composer.fill(task);
      const send = page.getByRole('button', { name: 'Send message', exact: true });
      await send.waitFor({ state: 'visible' });
      const admitted = page.waitForResponse(response => response.request().method() === 'POST'
        && response.url() === base + '/api/pages/' + work + '/messages');
      await send.click();
      const admission = await admitted;
      admissionStatus = admission.status();
      assert.equal(admissionStatus, 202, 'the original Work must admit this exact Send');
      const receipt = await admission.json();
      messageId = receipt.messageId;
      assert.ok(messageId && !previousIds.has(messageId), 'Send must create a new native input');
      const settled = await wait(async () => {
        latest = await get('/api/pages/' + work);
        return latest;
      }, value => value.execution.status === 'idle'
        && value.execution.turnId && value.execution.turnId !== previousTurn
        && !value.execution.recoveryRequired && value.execution.pendingActions.length === 0
        && value.messages.some(m => m.id === messageId && m.role === 'user'
          && m.status === 'settled' && m.content === task)
        && value.messages.some(m => !previousIds.has(m.id) && m.role === 'assistant'
          && m.status === 'settled' && m.content === reply), 'settle exact original Work input: ' + task);
      assert.equal(settled.messages.filter(m => m.id === messageId).length, 1);
      assert.equal(settled.messages.filter(m => !previousIds.has(m.id) && m.role === 'assistant'
        && m.content === reply).length, 1);
      assert.deepEqual(settled.execution.webSources.items, [source]);
      assert.equal((await get('/__web/status')).webRequests, 0);
      // The durable reply must also be visible to the person, not just the API.
      const result = settled.messages.find(m => !previousIds.has(m.id) && m.role === 'assistant'
        && m.content === reply);
      await page.locator('#message-' + result.id).getByText(reply, { exact: true }).waitFor();
      return settled;
    } catch (error) {
      // Capture the first failed Send, even if the second Send is never reached.
      // Do not retry or replay the user's message.
      try { latest = await get('/api/pages/' + work); } catch {}
      console.error('Original Work Send observation:', JSON.stringify({
        task, messageId, admissionStatus, previousTurn, page: latest?.page,
        execution: latest?.execution && {
          turnId: latest.execution.turnId, status: latest.execution.status,
          failureCode: latest.execution.failureCode, recoveryRequired: latest.execution.recoveryRequired,
          pendingActions: latest.execution.pendingActions.map(a => ({ actionId: a.actionId, toolName: a.toolName }))
        },
        unsettledMessages: latest?.messages.filter(m => m.status !== 'settled').map(m => ({
          id: m.id, role: m.role, status: m.status, content: m.content.slice(0, 200)
        })),
        recentMessages: latest?.messages.slice(-8).map(m => ({
          id: m.id, role: m.role, status: m.status, content: m.content.slice(0, 300)
        })), fixture: await get('/__web/status')
      }));
      throw error;
    }
  };
  const recallReply = 'Recovered the original saved webpage observation.';
  const settledInvalid = await sendAndSettle('Read an unsupported webpage.',
    'This URL uses HTTP. Try a public HTTPS text page.');
  assert.equal(settledInvalid.messages.filter(m => m.content === recallReply).length, 1);
  const continued = await sendAndSettle('Recall the original webpage from saved history.', recallReply);
  assert.equal(continued.messages.filter(m => m.content === recallReply).length, 2);
  checks.push('an unreadable URL has a useful visible reason; the existing source survives and the next message can continue');
  // Ordinary Home-created Work: no selected experience or quoted passage in
  // the user's request. The native pre-action contribution must change the
  // fixture executor's actual source selection, not merely its final reply.
  await page.setViewportSize({ width: 1280, height: 900 });
  const ordinaryComparison = async (title, task, path, expectedBytes) => {
    await page.goto(base + '/');
    await page.getByRole('button', { name: 'Create a page', exact: true }).click();
    await page.getByRole('textbox', { name: 'Page name', exact: true }).fill(title);
    await page.getByRole('textbox', { name: 'Where should we begin?', exact: true }).fill(task);
    await page.getByRole('button', { name: 'Create page', exact: true }).click();
    await page.getByRole('heading', { name: title, exact: true }).waitFor();
    const id = decodeURIComponent(new URL(page.url()).pathname.split('/').pop());
    const settled = await wait(() => get('/api/pages/' + id), value =>
      value.execution.status === 'idle' && value.messages.some(m =>
        m.role === 'assistant' && m.status === 'settled'
          && m.content === 'Completed the ordinary field-note comparison.'),
      'ordinary comparison settles: ' + title);
    const input = settled.messages.find(m => m.role === 'user');
    assert.equal(input.content, task);
    assert.ok(!input.content.includes(retained.id) && !input.content.includes('WEB_EXPERIENCE_JSON'));
    const delivered = await wait(() => get('/api/pages/home'), value => value.messages.some(
      m => m.sourcePageId === id && m.reportedArtifact?.path === path), 'ordinary comparison report');
    const result = delivered.messages.find(m => m.sourcePageId === id && m.reportedArtifact?.path === path);
    await page.goto(base + '/');
    const article = page.locator('#message-' + result.id);
    await article.getByRole('button', { name: 'Open verified file' }).click();
    const downloading = page.waitForEvent('download');
    await article.getByRole('button', { name: 'Download file', exact: true }).click();
    const download = await downloading;
    assert.equal(download.suggestedFilename(), path);
    const bytes = await readFile(await download.path());
    assert.equal(bytes.toString('utf8'), expectedBytes);
    assert.equal(createHash('sha256').update(bytes).digest('hex'), result.reportedArtifact.sha256);
    assert.equal((await get('/__web/status')).webRequests, 0);
    assert.equal((await get('/api/pulse/weekly-usage')).usage.enabled, false);
    assert.equal((await get('/api/pulse/weekly-usage')).usage.consumed, usage.usage.consumed);
    return id;
  };
  const sharedId = await ordinaryComparison('Ordinary field comparison',
    'Compare the field observation with the later local note for the shared review.',
    'ordinary-field-comparison.txt', expectedComparison);
  assert.ok((await get('/api/pages/' + sharedId + '/posture')).experiences.some(
    item => item.id === retained.id));
  checks.push('ordinary Work uses a shared web passage through pre-action computation, chooses the later file, and delivers exact bytes while Pulse remains paused');
  // Change only the native experience's transfer scope, keeping the original
  // observation and prior output. A new Work must not receive that passage.
  const currentRetained = (await get('/api/pages/' + work + '/posture')).experiences.find(
    item => item.id === retained.id);
  const restrict = await fetch(base + '/api/pages/' + work + '/posture/experiences/' + retained.id, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ expectedRevision: currentRetained.revision, changes: { scope: 'context' } }),
  });
  assert.equal(restrict.status, 200);
  const localId = await ordinaryComparison('Local-only field comparison',
    'Compare the field observation with the later local note for the local-only review.',
    'local-only-comparison.txt', 'No shared observation available.\n\nLater field note:\nAn unverified draft field note.\n');
  assert.ok(!(await get('/api/pages/' + localId + '/posture')).experiences.some(
    item => item.id === retained.id));
  assert.ok((await get('/api/pages/' + work + '/posture')).experiences.some(
    item => item.id === retained.id && item.scope === 'context' && item.excerpt === searchedPassage));
  checks.push('local-only transfer scope preserves the original observation but excludes it from a later Work and its actual file');
  // A second, real native Work follows a public PDF source rather than making
  // the person download and reattach it. Only model and website HTTP are fixtures.
  const pdfFixtureResponse = await fetch(base + '/__web/read-pdf', { method: 'POST' });
  assert.ok(pdfFixtureResponse.ok);
  const pdfCreateResponse = await fetch(base + '/api/pages', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: 'Public PDF paper',
      instruction: 'Read ' + sourceUrl + ' as a public PDF, preserve page markers and save a sourced result.' }),
  });
  assert.ok(pdfCreateResponse.ok);
  const pdfWork = (await pdfCreateResponse.json()).page.id;
  const pdfView = await wait(() => get('/api/pages/' + pdfWork), value => value.page.status === 'idle'
    && value.artifacts.length > 0 && value.execution.webSources.items.length === 1, 'public PDF Work');
  const pdfSource = pdfView.execution.webSources.items[0];
  assert.equal(pdfSource.url, sourceUrl);
  assert.equal(pdfSource.truncated, false);
  const pdfReceipt = await get('/api/pages/' + pdfWork + '/execution/web/' + pdfSource.actionId);
  // The browser endpoint intentionally returns a verified, normalized UI
  // source, not the raw Kernel metadata (covered by the native PDF tests).
  assert.equal(pdfReceipt.source.actionId, pdfSource.actionId);
  assert.equal(pdfReceipt.source.url, sourceUrl);
  assert.equal(pdfReceipt.textEnd - pdfReceipt.textStart, [...pdfReceipt.content].length);
  assert.match(pdfReceipt.content, /\[Page 1\][\s\S]*\[Page 2\]/);
  await page.goto(base + '/page/' + pdfWork);
  await page.getByRole('heading', { name: 'Public PDF paper', exact: true }).waitFor();
  await page.locator('.web-sources summary').click();
  await page.getByRole('button', { name: 'View saved text', exact: true }).click();
  const pdfSaved = page.locator('.web-observation-text');
  await pdfSaved.waitFor();
  assert.equal(await pdfSaved.textContent(), pdfReceipt.content);
  assert.equal(await page.locator('.web-sources a').first().getAttribute('href'), sourceUrl);
  checks.push('browser opens the page-attributed public PDF originally read by a native Work, with exact source history and file effect');

  // A separate Work searches source text beyond its first 24 KiB while keeping
  // the exact returned passage in the existing native source viewer.
  const findReady = await fetch(base + '/__web/find-evidence', { method: 'POST' });
  assert.ok(findReady.ok);
  const findCreate = await fetch(base + '/api/pages', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: 'Public evidence search',
      instruction: 'Locate the critical correction in the public source and save a sourced result.' }),
  });
  assert.ok(findCreate.ok);
  const findWork = (await findCreate.json()).page.id;
  const foundView = await wait(() => get('/api/pages/' + findWork), value =>
    value.page.status === 'idle' && value.artifacts.length > 0
    && value.execution.webSources.items.length === 1, 'late public evidence Work');
  const foundSource = foundView.execution.webSources.items[0];
  assert.equal(foundSource.url, sourceUrl);
  assert.equal(foundSource.truncated, true);
  const foundReceipt = await get('/api/pages/' + findWork + '/execution/web/' + foundSource.actionId);
  assert.ok(foundReceipt.textStart > 24 * 1024);
  assert.match(foundReceipt.content, /Critical correction: validate the primary source/);
  assert.equal(foundReceipt.textEnd - foundReceipt.textStart, [...foundReceipt.content].length);
  await page.goto(base + '/page/' + findWork);
  await page.getByRole('heading', { name: 'Public evidence search', exact: true }).waitFor();
  await page.locator('.web-sources summary').click();
  await page.getByRole('button', { name: 'View saved text', exact: true }).click();
  const foundSaved = page.locator('.web-observation-text');
  await foundSaved.waitFor();
  assert.equal(await foundSaved.textContent(), foundReceipt.content);
  // The browser journey restarted the service before the PDF and find Works;
  // both post-restart reads are counted, not the earlier pre-restart request.
  assert.equal((await get('/__web/status')).webRequests, 2);
  checks.push('a native Work finds and saves a late public-source passage beyond 24 KiB, and the browser displays the exact sourced excerpt');
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ passed: checks.length, checks, installed: Boolean(installedPython), provider: 'synthetic model and website HTTP', output }));
} catch (error) {
  await writeFile(join(output, 'web-server.log'), serverLog);
  if (page) await page.screenshot({ path: join(output, 'web-failure.png') }).catch(() => {});
  throw error;
} finally {
  await browser?.close(); await stop(server); await rm(directory, { recursive: true, force: true });
}
