/** File changes apply without an approval prompt, and Undo puts the file back.
 * Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
 * Model replies are a synthetic HTTP fixture; file effects, checkpoints, World, Kernel and SQLite are real.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { mkdir, readFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const screenshots = process.env.PER_PULSE_UNDO_SCREENSHOTS;
if (screenshots) await mkdir(screenshots, { recursive: true });
const socket = createServer();
await new Promise(done => socket.listen(0, '127.0.0.1', done));
const port = socket.address().port;
await new Promise(done => socket.close(done));
const base = 'http://127.0.0.1:' + port;
let browser, serverLog = '';
const server = spawn(process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'), [join(root, 'tests/browser/undo_server.py')], {
  cwd: root, env: { ...process.env, PER_PULSE_QA_PORT: String(port) }, stdio: ['ignore', 'pipe', 'pipe'],
});
server.stdout.on('data', chunk => { serverLog += chunk; });
server.stderr.on('data', chunk => { serverLog += chunk; });
const wait = async (fn, label, timeout = 20000) => {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    try { if (await fn()) return; } catch {}
    await new Promise(done => setTimeout(done, 80));
  }
  throw new Error('Timed out: ' + label + '\n' + serverLog);
};
const json = (path, init) => fetch(base + path, init).then(r => { assert.ok(r.ok, path); return r.json(); });
const checks = [];
try {
  await wait(async () => (await fetch(base + '/api/health')).ok, 'service ready');
  browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
    args: process.env.PLAYWRIGHT_CHROMIUM_ARGS ? JSON.parse(process.env.PLAYWRIGHT_CHROMIUM_ARGS) : undefined });
  // A true browser context keeps both tabs in the same browser-local storage scope.
  // browser.newPage() creates an owned context that forbids context.newPage().
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const create = async (title, instruction) => {
    await page.getByRole('button', { name: 'Create a page', exact: true }).click();
    await page.getByRole('textbox', { name: 'Page name', exact: true }).fill(title);
    await page.getByRole('textbox', { name: 'Where should we begin?', exact: true }).fill(instruction);
    await page.getByRole('button', { name: 'Create page', exact: true }).click();
    await page.getByRole('heading', { name: title, exact: true }).waitFor();
  };
  await page.goto(base);

  await create('Review draft', 'REVIEW_DRAFT');
  await page.locator('.composer textarea').fill('Keep this review draft.');
  await create('Launch plan', 'REVISE_PLAN');
  const files = page.getByRole('region', { name: 'Files from this page', exact: true });
  await files.getByRole('button', { name: /^plan\.md/ }).waitFor();
  assert.equal(await page.getByRole('button', { name: 'Allow once', exact: true }).count(), 0, 'no approval prompt');
  assert.match((await json('/__undo/files'))['plan.md'], /Monday/);
  checks.push('a file change inside the workspace applies without an approval prompt');

  if (screenshots) await page.screenshot({ path: join(screenshots, 'undo-before.png') });
  const receiverId = (await json('/api/bootstrap')).pages.find(item => item.title === 'Review draft')?.id;
  assert.ok(receiverId, 'real receiving Work exists');
  const beforeReceiver = (await json('/api/pages/' + receiverId)).messages.map(message => message.id);
  // The other Work was visited in this tab, so the UI has an older in-memory
  // copy. A second tab edits its unsent text before this file handoff.
  // Attaching a verified artifact must not silently resurrect the old draft.
  const receiverEditor = await page.context().newPage();
  await receiverEditor.goto(base + '/page/' + receiverId);
  await receiverEditor.getByRole('textbox', { name: 'Message Review draft', exact: true })
    .fill('Updated review draft from another tab.');
  await receiverEditor.close();
  await files.getByRole('button', { name: /^plan\.md/ }).click();
  await files.getByRole('button', { name: 'Add the full file to another page’s draft', exact: true }).click();
  await page.getByRole('dialog', { name: 'Add the full file to another page’s draft' })
    .getByRole('option', { name: 'Review draft' }).click();
  await page.getByRole('heading', { name: 'Review draft', exact: true }).waitFor();
  const receivingDraft = await page.locator('.composer textarea').inputValue();
  assert.match(receivingDraft, /Updated review draft from another tab\./);
  assert.doesNotMatch(receivingDraft, /Keep this review draft\./);
  assert.match(receivingDraft, /Verified file from Launch plan: plan\.md/);
  await page.locator('.composer-materials').getByText('plan.md', { exact: true }).waitFor();
  assert.deepEqual((await json('/api/pages/' + receiverId)).messages.map(message => message.id), beforeReceiver,
    'attaching a verified file must not silently run the receiving Work');
  checks.push('a verified file enters another Work without replacing the newer unsent draft from another tab');
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  await wait(async () => (await json('/api/pages/' + receiverId)).messages.some(message =>
    message.role === 'user' && message.content.includes('Verified file from Launch plan: plan.md')
      && message.materials?.some(material => material.name === 'plan.md')), 'receiving Work gets native file material');
  checks.push('the receiving Work explicitly sends the complete file with its original source');
  await page.locator('nav.page-nav').getByRole('link', { name: 'Launch plan', exact: true }).click();
  await page.getByRole('heading', { name: 'Launch plan', exact: true }).waitFor();
  // Continue this same Work with a second native file, so an Undo response
  // can arrive after the person has deliberately opened a different result.
  await page.locator('.composer textarea').fill('WRITE_NOTES');
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  const notesButton = files.getByRole('button', { name: /^notes\.md/ });
  const planButton = files.getByRole('button', { name: /^plan\.md/ });
  await notesButton.waitFor();
  const launchId = (await json('/api/bootstrap')).pages.find(item => item.title === 'Launch plan').id;
  const launch = await json('/api/pages/' + launchId);
  const plan = launch.artifacts.find(item => item.path === 'plan.md');
  const notes = launch.artifacts.find(item => item.path === 'notes.md');
  assert.ok(plan && notes);
  const notesRow = files.locator('li').filter({ has: page.getByRole('button', { name: /^notes\.md/ }) });
  const planRow = files.locator('li').filter({ has: page.getByRole('button', { name: /^plan\.md/ }) });
  // Match the native client's encoded identifiers exactly. A missed route
  // must fail the journey with a useful message, not consume the CI job.
  const artifactUrl = (artifact, operation) => base + '/api/pages/' +
    encodeURIComponent(launchId) + '/artifacts/' + encodeURIComponent(artifact.id) + '/' + operation;
  // Keep interception patterns stable across the whole journey. Removing the
  // last one-shot route and immediately installing another can race with
  // Chromium's interception update while the workspace is polling.
  const undoUrl = artifactUrl(notes, 'undo');
  const downloadUrl = artifactUrl(plan, 'download');
  const observationUrl = base + '/api/pages/' + encodeURIComponent(launchId);
  const gates = new Map();
  const routeFailures = [];
  const canceled = request => request.failure()?.errorText === 'net::ERR_ABORTED';
  const seenRequests = new Map();
  page.on('request', request => {
    const url = request.url();
    if (url === undoUrl || url === downloadUrl || url === observationUrl)
      seenRequests.set(url, (seenRequests.get(url) ?? 0) + 1);
  });
  for (const url of [undoUrl, downloadUrl, observationUrl]) {
    await page.route(url, async route => {
      const handler = gates.get(url);
      try {
        if (handler) await handler(route);
        else await route.continue();
      } catch (error) {
        if (!canceled(route.request())) routeFailures.push(error);
      }
    });
  }
  const holdResponse = (url, { allowAbort = false } = {}) => {
    let release;
    const gate = new Promise(done => { release = done; });
    let started = false, finished = false, status, failure, deliveryFailure;
    const previousRequests = seenRequests.get(url) ?? 0;
    const handler = async route => {
      gates.delete(url);
      started = true;
      try {
        const response = await route.fetch({ timeout: 15000 });
        const body = await response.body();
        status = response.status();
        await gate;
        // Buffer the exact upstream response before the gate. Do not hide a
        // failed Undo delivery; only the intentionally canceled download may
        // lose its route, and the caller independently checks requestfailed.
        try { await route.fulfill({ response, body }); }
        catch (error) { deliveryFailure = error; }
      } catch (error) { failure = error; }
      finally { finished = true; }
    };
    assert.ok(!gates.has(url), 'response is already gated: ' + url);
    gates.set(url, handler);
    let released = false;
    return {
      observed: async () => {
        try {
          await wait(() => status !== undefined || failure, 'intercept native response: ' + url);
        } catch (error) {
          console.error('Gate diagnostic:', { url, requested: (seenRequests.get(url) ?? 0) - previousRequests, started });
          throw error;
        }
        if (failure) throw failure;
        return status;
      },
      release: async () => {
        if (released) return;
        released = true;
        release();
        if (started) await wait(() => finished, 'release native response: ' + url);
        if (gates.get(url) === handler) gates.delete(url);
        if (failure) throw failure;
        if (deliveryFailure && !allowAbort) throw deliveryFailure;
      },
    };
  };
  await notesButton.click();
  await notesRow.getByText('Review notes.', { exact: true }).waitFor();
  const heldUndo = holdResponse(undoUrl);
  const deliveredUndo = page.waitForResponse(response => response.url() === undoUrl &&
    response.request().method() === 'POST', { timeout: 30000 }).then(async response => ({
      status: response.status(), receipt: await response.json(),
    }), error => ({ error })).catch(error => ({ error }));
  // Hold the next page observation separately from the real Undo response.
  // The completed effect must be visible and other Undo actions available
  // without depending on a page-wide refresh.
  let releaseObservation, observationStarted = false, activeObservations = 0;
  const observationGate = new Promise(done => { releaseObservation = done; });
  const holdObservation = async route => {
    // Buffer native observations before holding their delivery. The workspace
    // may abort a superseded poll while the gate is closed.
    const request = route.request();
    activeObservations++;
    try {
      const response = await route.fetch({ timeout: 15000 });
      const body = await response.body();
      observationStarted = true;
      await observationGate;
      await route.fulfill({ response, body });
    } catch (error) {
      // Only an actual canceled browser request may lose its response.
      if (!canceled(request)) routeFailures.push(error);
    } finally {
      activeObservations--;
    }
  };
  const planUndo = planRow.getByRole('button', { name: 'Undo', exact: true });
  try {
    await notesRow.getByRole('button', { name: 'Undo', exact: true }).click();
    assert.equal(await heldUndo.observed(), 200);
    assert.equal((await json('/__undo/files'))['notes.md'], null, 'Undo already committed in the native World');
    await planButton.click();
    await planRow.getByText('Ship on Monday after the review.', { exact: true }).waitFor();
    gates.set(observationUrl, holdObservation);
  } finally { await heldUndo.release(); }
  try {
    const delivery = await deliveredUndo;
    if (delivery.error) throw delivery.error;
    assert.equal(delivery.status, 200);
    assert.equal(delivery.receipt.artifact.id, notes.id);
    assert.equal(delivery.receipt.artifact.undone, true, 'the browser received the real Undo receipt');
    await wait(async () => (await json('/api/pages/' + launchId)).artifacts.some(item =>
      item.id === notes.id && item.undone), 'native page projection records Undo');
    try {
      await files.getByRole('button', { name: /^notes\.md Undone/ }).waitFor({ timeout: 10000 });
    } catch (error) {
      console.error('Native Undo committed and delivered; current file panel:', await files.innerText());
      if (screenshots) await page.screenshot({ path: join(screenshots, 'undo-late-receipt-failure.png') });
      throw error;
    }
    await wait(() => observationStarted, 'page refresh is waiting independently of Undo');
    await wait(() => planUndo.isEnabled(), 'late Undo finished while page refresh is held');
    assert.equal(await planButton.getAttribute('aria-expanded'), 'true');
    await planRow.getByText('Ship on Monday after the review.', { exact: true }).waitFor();
    checks.push('a delayed successful Undo closes only its own preview and leaves the next Work result open before page refresh');
  } finally {
    gates.delete(observationUrl);
    releaseObservation();
    // Drain held responses without changing the browser's interception
    // patterns. New observations pass through the same permanent route.
    await wait(() => activeObservations === 0, 'drain held native observations');
    if (routeFailures.length) throw routeFailures[0];
  }

  // A successful Undo also closes its own preview. A real response already
  // obtained for its pending download must not start a late browser save.
  const heldDownload = holdResponse(downloadUrl, { allowAbort: true });
  let downloads = 0;
  const countDownload = () => downloads++;
  page.on('download', countDownload);
  try {
    await planRow.getByRole('button', { name: 'Download file', exact: true }).click();
    assert.equal(await heldDownload.observed(), 200);
    const aborted = page.waitForEvent('requestfailed', {
      predicate: request => request.url() === downloadUrl, timeout: 10000,
    }).then(request => request.failure()?.errorText, () => null);
    await planUndo.click();
    await files.getByRole('button', { name: /^plan\.md Undone/ }).waitFor();
    await wait(async () => await planButton.getAttribute('aria-expanded') === 'false', 'undone preview closed');
    await heldDownload.release();
    assert.equal(await aborted, 'net::ERR_ABORTED', 'closing the undone preview aborts its pending transfer');
  } finally {
    await heldDownload.release();
  }
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  assert.equal(downloads, 0, 'the old response never starts a browser download');
  checks.push('Undo cancels an in-flight verified download before the browser saves an undone version');
  await files.getByRole('button', { name: /^plan\.md Undone/ }).waitFor();
  assert.equal(await files.getByRole('button', { name: 'Undo', exact: true }).count(), 0);
  assert.equal((await json('/__undo/files'))['plan.md'], '# Launch plan\n\nShip on Friday.\n');
  checks.push('Undo puts the file back and marks the change as undone');
  if (screenshots) await page.screenshot({ path: join(screenshots, 'undo-after.png') });

  await create('Summary', 'WRITE_SUMMARY');
  const summaryButton = files.getByRole('button', { name: /^summary\.md/ });
  await summaryButton.waitFor();
  await summaryButton.click();
  await files.getByText('A short summary.', { exact: true }).waitFor();
  const nextDownload = page.waitForEvent('download');
  await files.getByRole('button', { name: 'Download file', exact: true }).click();
  const saved = await nextDownload;
  assert.equal(saved.suggestedFilename(), 'summary.md');
  assert.equal(await readFile(await saved.path(), 'utf8'), 'A short summary.\n');
  assert.equal(downloads, 1, 'only the later verified result downloads');
  page.off('download', countDownload);
  const received = (await json('/api/pages/' + receiverId)).messages.find(message =>
    message.role === 'user' && message.materials?.some(material => material.name === 'plan.md'));
  assert.ok(received?.materials.some(material => material.name === 'plan.md'), 'the receiving Work retains its historical material receipt');
  checks.push('a later Work downloads its own exact new file and the earlier receiving Work retains its material receipt');
  await json('/__undo/edit-summary', { method: 'POST' });
  await files.getByRole('button', { name: 'Undo', exact: true }).click();
  await files.getByRole('alert').getByText('This file changed after this change. Undo the later change first.', { exact: true }).waitFor();
  assert.equal((await json('/__undo/files'))['summary.md'], 'Edited by hand.\n');
  checks.push('Undo leaves a later edit alone and says why');

  // Three ordinary Works produce independent native effects on one file.
  // The last file has the original bytes but a different action identity.
  const versions = [
    ['Shared original', 'IDENTITY_CREATE', 'Shared result.\n'],
    ['Shared revision', 'IDENTITY_CHANGE', 'Later result.\n'],
    ['Shared final', 'IDENTITY_RECREATE', 'Shared result.\n'],
  ];
  const effects = [];
  const identityButton = files.getByRole('button', { name: /^identity\.md/ });
  const identityRow = files.locator('li').filter({ has: page.getByRole('button', { name: /^identity\.md/ }) });
  const visitIdentity = async (title) => {
    await page.locator('nav.page-nav').getByRole('link', { name: title, exact: true }).click();
    await page.getByRole('heading', { name: title, exact: true }).waitFor();
    await identityButton.waitFor();
  };
  for (const [title, instruction, content] of versions) {
    await create(title, instruction);
    await identityButton.waitFor();
    const workId = (await json('/api/bootstrap')).pages.find(item => item.title === title)?.id;
    assert.ok(workId);
    const artifact = (await json('/api/pages/' + workId)).artifacts.find(item => item.path === 'identity.md');
    assert.ok(artifact && !artifact.undone);
    assert.equal((await json('/__undo/files'))['identity.md'], content);
    effects.push({ title, workId, id: artifact.id });
  }
  assert.equal(new Set(effects.map(effect => effect.id)).size, 3);
  await visitIdentity(effects[0].title);
  await page.reload();
  await page.getByRole('heading', { name: effects[0].title, exact: true }).waitFor();
  await identityButton.click();
  const staleUndo = page.waitForResponse(response =>
    response.url() === base + '/api/pages/' + encodeURIComponent(effects[0].workId) +
      '/artifacts/' + encodeURIComponent(effects[0].id) + '/undo' &&
    response.request().method() === 'POST');
  await identityRow.getByRole('button', { name: 'Undo', exact: true }).click();
  assert.equal((await staleUndo).status(), 409);
  await files.getByRole('alert').getByText('This file changed after this change. Undo the later change first.', { exact: true }).waitFor();
  assert.equal((await json('/__undo/files'))['identity.md'], versions[2][2]);
  assert.equal((await json('/api/pages/' + effects[0].workId)).artifacts.find(item => item.id === effects[0].id).undone, false);
  checks.push('an old Work cannot Undo a later independent effect even when their file bytes match');

  await visitIdentity(effects[2].title);
  await identityButton.click();
  const finalDownload = page.waitForEvent('download');
  await identityRow.getByRole('button', { name: 'Download file', exact: true }).click();
  const finalFile = await finalDownload;
  assert.equal(await readFile(await finalFile.path(), 'utf8'), versions[2][2]);
  checks.push('the later Work still downloads its original exact result after the rejected Undo');
  // The native action chain can still be reversed one effect at a time.
  for (let index = effects.length - 1; index >= 0; index--) {
    const effect = effects[index];
    if (index !== effects.length - 1) {
      await visitIdentity(effect.title);
      await page.reload();
      await page.getByRole('heading', { name: effect.title, exact: true }).waitFor();
      await identityButton.click();
    }
    await identityRow.getByRole('button', { name: 'Undo', exact: true }).click();
    await files.getByRole('button', { name: /^identity\.md Undone/ }).waitFor();
    assert.equal((await json('/__undo/files'))['identity.md'], index ? versions[index - 1][2] : null);
    assert.equal((await json('/api/pages/' + effect.workId)).artifacts.find(item => item.id === effect.id).undone, true);
  }
  checks.push('the three independent effects can be undone in reverse order through their own Works after reload');

  await page.setViewportSize({ width: 390, height: 844 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  assert.ok(overflow <= 1, 'no horizontal scroll on a phone');
  if (screenshots) await page.screenshot({ path: join(screenshots, 'undo-mobile.png'), fullPage: true });
  checks.push('the file list with Undo fits a phone screen');

  assert.deepEqual(routeFailures, []);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ passed: checks.length, checks, provider: 'explicit synthetic HTTP fixture' }));
} finally {
  await browser?.close();
  server.kill('SIGTERM');
}
