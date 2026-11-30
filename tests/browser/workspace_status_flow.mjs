/** Native Work completion remains visible after navigating to idle Home.
 * Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
 * Provider replies are explicitly synthetic; approval and file effects are real.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { mkdir, mkdtemp, readFile, rm, stat } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { once } from 'node:events';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const screenshots = process.env.PER_PULSE_STATUS_SCREENSHOTS;
if (screenshots) await mkdir(screenshots, { recursive: true });
const socket = createServer();
await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
const port = socket.address().port;
await new Promise(resolve => socket.close(resolve));
const base = 'http://127.0.0.1:' + port;
const directory = await mkdtemp(join(tmpdir(), 'per-pulse-status-'));
let browser, page, server, serverLog = '', releaseHome = () => {};
const startServer = () => {
  const child = spawn(process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'), [join(root, 'tests/browser/fixture_server.py')], {
    cwd: root, env: { ...process.env, PER_PULSE_QA_PORT: String(port), PER_PULSE_QA_DATA_DIR: directory },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.on('data', data => { serverLog += data; });
  child.stderr.on('data', data => { serverLog += data; });
  return child;
};
const stopServer = async child => {
  if (!child || child.exitCode !== null || child.signalCode !== null) return;
  const stopped = once(child, 'exit');
  child.kill('SIGTERM');
  const force = setTimeout(() => child.kill('SIGKILL'), 10000);
  try { await stopped; } finally { clearTimeout(force); }
};
server = startServer();
const wait = async (fn, label) => {
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    try { if (await fn()) return; } catch {}
    await new Promise(resolve => setTimeout(resolve, 80));
  }
  throw new Error('Timed out: ' + label + '\n' + serverLog);
};
const data = path => fetch(base + path).then(r => { assert.ok(r.ok, path); return r.json(); });
try {
  await wait(async () => (await fetch(base + '/api/health')).ok, 'service ready');
  browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
    args: process.env.PLAYWRIGHT_CHROMIUM_ARGS ? JSON.parse(process.env.PLAYWRIGHT_CHROMIUM_ARGS) : undefined });
  page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base);
  await page.getByRole('button', { name: 'Create a page', exact: true }).click();
  await page.getByRole('textbox', { name: 'Page name', exact: true }).fill('Work finishing elsewhere');
  await page.getByRole('textbox', { name: 'Where should we begin?', exact: true }).fill('WRITE_SLOW SLOW_AFTER_APPROVAL');
  await page.getByRole('button', { name: 'Create page', exact: true }).click();
  await page.getByRole('heading', { name: 'Work finishing elsewhere', exact: true }).waitFor();
  const workId = new URL(page.url()).pathname.split('/').pop();
  await page.getByRole('button', { name: 'Allow once', exact: true }).click();
  await wait(async () => (await data('/__fixture/status')).entered, 'held provider after actual file approval');
  const link = page.locator('aside.sidebar a[href="/page/' + workId + '"]');
  await link.locator('.working-dot').waitFor();
  const heldHome = new Promise(resolve => { releaseHome = resolve; });
  await page.route('**/api/pages/home', async route => {
    const response = await route.fetch();
    await heldHome;
    try { await route.fulfill({ response }); } catch { /* Browser closed during a failed check. */ }
  });
  await page.locator('aside.sidebar').getByRole('link', { name: 'Home', exact: true }).click();
  const home = page.getByRole('textbox', { name: 'Message Home', exact: true });
  await home.fill('Keep writing at Home while the other Work finishes.');
  assert.equal(await home.evaluate(el => el === document.activeElement), true);
  releaseHome();
  const before = await data('/__fixture/status');
  await link.locator('.working-dot').waitFor();
  await data('/__fixture/release');
  await wait(async () => (await data('/api/pages/' + workId)).page.status === 'idle', 'native Work completion');
  if (process.env.PER_PULSE_STATUS_OBSERVE === '1') {
    await page.waitForTimeout(4500);
    console.log(JSON.stringify({ observationOnly: true, nativeStatus: (await data('/api/pages/' + workId)).page.status,
      visibleWorkingMarkers: await link.locator('.working-dot').count(), accessibleName: await link.ariaSnapshot() }));
  } else {
    await wait(async () => await link.locator('.working-dot').count() === 0, 'inactive Work marker reflects native completion');
    assert.equal(new URL(page.url()).pathname, '/');
    assert.equal(await home.inputValue(), 'Keep writing at Home while the other Work finishes.');
    assert.equal(await home.evaluate(el => el === document.activeElement), true);
    assert.equal((await data('/__fixture/status')).requests, before.requests);
    // One real failure and FIVE simultaneous native approval holds. With
    // parked human decisions, the fifth user Work must reach its own original
    // Kernel action without approving or cancelling any of the first four.
    const failed = await fetch(base + '/api/pages', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: 'Failed review', instruction: 'FAIL_FOR_REVIEW', sourcePageId: 'home' }),
    });
    assert.ok(failed.ok, 'create native failed Work');
    const failedId = (await failed.json()).page.id;
    await wait(async () => (await data('/api/pages/' + failedId)).page.status === 'error',
      'native Work failure retained for Home');
    const pending = [];
    for (let i = 0; i < 5; i += 1) {
      const title = 'Pending review ' + i;
      const created = await fetch(base + '/api/pages', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title, instruction: 'WRITE_PENDING_REVIEW_' + i, sourcePageId: 'home' }),
      });
      assert.ok(created.ok, 'create native pending Work ' + i);
      const body = await created.json();
      const id = body.page.id;
      // Attention includes actions whose durable approval is still being
      // admitted. Wait for the original actionable decision, not just the
      // summary badge, and retain the exact observation used for the check.
      let execution;
      try {
        await wait(async () => {
          const view = await data('/api/pages/' + id);
          execution = view.execution;
          return view.page.status === 'needs_attention'
            && execution.pendingActions.length === 1
            && execution.pendingActions[0].canResolve;
        }, 'native decision becomes actionable in ' + title);
      } catch (error) {
        throw new Error(`${error.message}\nLast approval observation: ${JSON.stringify({
          status: execution?.status, turnId: execution?.turnId,
          recoveryRequired: execution?.recoveryRequired,
          actions: execution?.pendingActions.map(({ actionId, canResolve, blockedReason }) =>
            ({ actionId, canResolve, blockedReason })),
        })}`, { cause: error });
      }
      assert.equal(execution.pendingActions.length, 1);
      assert.ok(execution.pendingActions[0].canResolve);
      pending.push({ id, title, turnId: execution.turnId, actionId: execution.pendingActions[0].actionId });
    }
    const reviewSection = page.locator('section.home-continuations').filter({
      has: page.getByRole('heading', { name: 'Pages needing attention', exact: true }),
    });
    const reveal = reviewSection.getByRole('button', { name: 'Show all 6 pages needing attention' });
    await reveal.waitFor({ timeout: 35000 });
    assert.equal(await reviewSection.getByRole('button', { name: /^Open Pending review / }).count(), 3);
    await reveal.click();
    assert.equal(await reviewSection.getByRole('button', { name: /^Open Pending review / }).count(), 5);
    assert.equal(await reviewSection.getByRole('button', { name: 'Open Failed review' }).count(), 1);
    // A Work outside the default top three opens at its real pending
    // approval. The Home draft remains untouched, with no approval at Home.
    await reviewSection.getByRole('button', { name: 'Open Pending review 0', exact: true }).click();
    await page.getByRole('heading', { name: 'Pending review 0', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Allow once', exact: true }).waitFor();
    await page.locator('button.return-to-thread').click();
    await home.waitFor();
    assert.equal(await home.inputValue(), 'Keep writing at Home while the other Work finishes.');
    for (const item of pending) {
      assert.equal((await data('/api/pages/' + item.id)).page.status, 'needs_attention',
        'opening and returning from a different Work cannot resolve ' + item.title);
    }
    assert.equal((await data('/api/pages/' + failedId)).page.status, 'error');
    await page.unroute('**/api/pages/home');
    const identity = await data('/api/bootstrap');
    const assertHeld = async items => {
      for (const item of items) {
        const view = await data('/api/pages/' + item.id);
        assert.equal(view.page.status, 'needs_attention', item.title);
        assert.equal(view.execution.turnId, item.turnId);
        assert.equal(view.execution.pendingActions[0].actionId, item.actionId);
        assert.ok(view.execution.pendingActions[0].canResolve);
      }
    };
    const fixtureFiles = async () => (await data('/__fixture/status')).files.filter(name => name.startsWith('pending-review-'));
    const checkFile = async (id, index, originalAction) => {
      const name = 'pending-review-' + index + '.txt';
      const records = (await data('/api/pages/' + id + '/artifacts')).artifacts.filter(item => item.path === name);
      assert.equal(records.length, 1, 'one original artifact for ' + name);
      const artifact = records[0];
      assert.equal(artifact.pageId, id);
      if (originalAction) assert.equal(artifact.actionId, originalAction);
      const response = await fetch(base + '/api/pages/' + id + '/artifacts/' + artifact.id + '/download');
      assert.ok(response.ok);
      const expected = 'Confirmed review ' + index + '.\n';
      assert.equal(await response.text(), expected);
      assert.equal(await readFile(join(directory, 'workspace', name), 'utf8'), expected);
      return artifact;
    };
    // A real Home task, not just a retained draft, must finish while five
    // independent Works still await their own user decisions.
    assert.deepEqual(await fixtureFiles(), []);
    await home.fill('WRITE_PENDING_REVIEW_5 — finish my current Home note.');
    await page.getByRole('button', { name: 'Send message', exact: true }).click();
    await page.getByRole('button', { name: 'Allow once', exact: true }).waitFor();
    await assertHeld(pending);
    assert.deepEqual(await fixtureFiles(), []);
    await page.getByRole('button', { name: 'Allow once', exact: true }).click();
    await wait(async () => (await data('/api/pages/home')).page.status === 'idle'
      && (await data('/api/pages/home/artifacts')).artifacts.some(item => item.path === 'pending-review-5.txt'),
      'foreground Home delivers a file while five other decisions remain held');
    const homeArtifact = await checkFile('home', 5);
    await assertHeld(pending);
    assert.deepEqual(await fixtureFiles(), ['pending-review-5.txt']);

    // Return to the oldest Work and resolve its own original action, then
    // carry the completed message back to Home with its original source.
    await page.locator('aside.sidebar a[href="/page/' + pending[0].id + '"]').click();
    await page.getByRole('heading', { name: pending[0].title, exact: true }).waitFor();
    await page.getByRole('button', { name: 'Allow once', exact: true }).click();
    await wait(async () => (await data('/api/pages/' + pending[0].id)).page.status === 'idle',
      'late approval finishes the original Work');
    const oldArtifact = await checkFile(pending[0].id, 0, pending[0].actionId);
    const resultText = 'Synthetic model fixture: this page has finished its turn.';
    const result = page.locator('.message-assistant').filter({ hasText: resultText }).last();
    await result.waitFor();
    const messageId = await result.getAttribute('data-message-id');
    assert.ok(messageId);
    await result.getByRole('button', { name: 'Bring to Home', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Bring this back to Home.', exact: true });
    const returnText = resultText + ' WORKSPACE_STATUS_RETURN';
    await dialog.getByRole('textbox', { name: 'What would you like to bring back?', exact: true }).fill(returnText);
    await dialog.getByRole('button', { name: 'Bring to Home', exact: true }).click();
    await home.waitFor();
    await wait(async () => (await data('/__fixture/status')).returnEntered,
      'the selected result starts its own real Home turn');
    const source = page.locator('.message').filter({ hasText: resultText })
      .locator('.source-line a[href*="/page/' + pending[0].id + '#message-"]');
    await source.waitFor();
    assert.ok((await source.getAttribute('href')).endsWith('#message-' + messageId));
    await source.click();
    await result.waitFor();
    assert.equal(new URL(page.url()).hash, '#message-' + messageId);
    await assertHeld(pending.slice(1));
    assert.deepEqual(await fixtureFiles(), ['pending-review-0.txt', 'pending-review-5.txt']);

    // The visible source is the person's admitted Home input, not proof
    // that its model turn has finished. Exercise the navigation while that
    // turn is deliberately held, then establish durable completion before
    // checking that a *settled* turn is not replayed on a clean restart.
    const beforeReturn = await data('/api/pages/home');
    const returnInput = beforeReturn.messages.find(item =>
      item.role === 'user' && item.content === returnText);
    assert.ok(returnInput, 'the original selected Home input is retained');
    assert.equal(returnInput.sourcePageId, pending[0].id);
    assert.equal(returnInput.sourceMessageId, messageId);
    const beforeIndex = beforeReturn.messages.findIndex(item => item.id === returnInput.id);
    assert.ok(!beforeReturn.messages.slice(beforeIndex + 1).some(item =>
      item.role === 'assistant' && item.status === 'settled'),
      'opening the original source does not imply the held Home turn settled');
    await data('/__fixture/release-return');
    let returnAnswer;
    await wait(async () => {
      const view = await data('/api/pages/home');
      const index = view.messages.findIndex(item => item.id === returnInput.id);
      returnAnswer = index >= 0 && view.messages.slice(index + 1).find(item =>
        item.role === 'assistant' && item.status === 'settled');
      return view.page.status === 'idle' && Boolean(returnAnswer);
    }, 'the returned Home input actually finishes before clean restart');
    const settledTrace = (await data('/__fixture/status')).requestTrace;
    assert.equal(settledTrace.filter(item => item.workspaceStatusReturn).length, 1,
      'exactly one physical model request consumes the selected Home result');
    await assertHeld(pending.slice(1));

    // A clean OS process restart keeps both completed works and their
    // immutable receipts, but does not automatically apply undecided actions.
    const homeFile = join(directory, 'workspace', 'pending-review-5.txt');
    const oldFile = join(directory, 'workspace', 'pending-review-0.txt');
    const written = [await stat(homeFile), await stat(oldFile)];
    await stopServer(server);
    assert.notEqual(server.signalCode, 'SIGKILL', 'clean shutdown must not require a forced kill');
    server = startServer();
    await wait(async () => (await fetch(base + '/api/health')).ok, 'immediate clean restart of the same World');
    const reopened = await data('/api/bootstrap');
    assert.equal(reopened.workspaceId, identity.workspaceId);
    assert.notEqual(reopened.serviceInstanceId, identity.serviceInstanceId);
    const restartStatus = await data('/__fixture/status');
    assert.equal(restartStatus.requests, 0,
      'restart does not replay settled model requests: ' + JSON.stringify(restartStatus.requestTrace));
    const reopenedHome = await data('/api/pages/home');
    assert.ok(reopenedHome.messages.some(item => item.id === returnInput.id
      && item.sourcePageId === pending[0].id && item.sourceMessageId === messageId));
    assert.ok(reopenedHome.messages.some(item => item.id === returnAnswer.id
      && item.role === 'assistant' && item.status === 'settled'));
    for (const item of pending.slice(1)) {
      const view = await data('/api/pages/' + item.id);
      assert.equal(view.execution.turnId, item.turnId);
      assert.ok(!view.execution.pendingActions.some(action => action.canResolve));
    }
    assert.equal((await checkFile('home', 5)).id, homeArtifact.id);
    assert.equal((await checkFile(pending[0].id, 0, pending[0].actionId)).id, oldArtifact.id);
    assert.equal((await stat(homeFile)).mtimeMs, written[0].mtimeMs);
    assert.equal((await stat(oldFile)).mtimeMs, written[1].mtimeMs);
    await page.reload();
    await result.waitFor();
    await page.locator('aside.sidebar').getByRole('link', { name: 'Home', exact: true }).click();
    await home.waitFor();
    const reopenedStatus = await data('/__fixture/status');
    assert.equal(reopenedStatus.requests, 0,
      'read-only source navigation after restart sends no model requests: ' + JSON.stringify(reopenedStatus.requestTrace));
    await home.fill('Continue my Home work after reopening the same workspace.');
    await page.getByRole('button', { name: 'Send message', exact: true }).click();
    await wait(async () => {
      const view = await data('/api/pages/home');
      const messages = view.messages;
      const index = messages.findIndex(item => item.content === 'Continue my Home work after reopening the same workspace.');
      return index >= 0 && messages.slice(index + 1).some(item => item.role === 'assistant' && item.status === 'settled');
    }, 'fresh Home work after restart');
    assert.deepEqual(await fixtureFiles(), ['pending-review-0.txt', 'pending-review-5.txt']);
    assert.equal((await stat(homeFile)).mtimeMs, written[0].mtimeMs);
    assert.equal((await stat(oldFile)).mtimeMs, written[1].mtimeMs);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ checks: ['native Work completion clears its sidebar marker while Home is idle',
      'five original approvals remain pending while sixth attention item is a real failed Work',
      'read-only status refresh retains Home route, draft and focus and makes no model request',
      'new Home file completes under five held decisions',
      'late scoped approval delivers another file and returns its original source while the admitted Home turn is held',
      'the returned Home input settles exactly once before restart and its original answer survives',
      'clean restart retains both exact artifacts without replaying undecided actions, and new Home work finishes'], errors }));
  }
  if (screenshots) await page.screenshot({ path: join(screenshots, 'work-completed-from-home.png') });
} catch (error) {
  if (screenshots && page) await page.screenshot({ path: join(screenshots, 'workspace-status-failure.png') }).catch(() => {});
  throw error;
} finally {
  releaseHome();
  if (server?.exitCode === null && server?.signalCode === null) {
    await data('/__fixture/release-return').catch(() => {});
  }
  await browser?.close();
  await stopServer(server);
  await rm(directory, { recursive: true, force: true });
}
