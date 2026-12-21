/** A source-bound user journey: native RIM choice, actual browser consent,
 * later Work choice, withdrawal, immutable historical source and return.
 * Explicit synthetic HTTP model transport, never a learning-quality result.
 * Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const directory = await mkdtemp(join(tmpdir(), 'per-pulse-rim-browser-'));
const screenshots = process.env.PER_PULSE_RIM_SCREENSHOTS;
const socket = createServer();
await new Promise(done => socket.listen(0, '127.0.0.1', done));
const port = socket.address().port;
await new Promise(done => socket.close(done));
const base = 'http://127.0.0.1:' + port;
let serverLog = '';
let server;
let browser;
const checks = [];
const errors = [];
const start = () => {
  const child = spawn(process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'), [
    join(root, 'tests/browser/rim_feedback_server.py'),
    '--data-dir', directory, '--port', String(port),
  ], { cwd: root, stdio: ['ignore', 'pipe', 'pipe'] });
  child.stdout.on('data', chunk => { serverLog += chunk; });
  child.stderr.on('data', chunk => { serverLog += chunk; });
  return child;
};
const stop = async child => {
  if (!child || child.exitCode !== null || child.signalCode !== null) return;
  child.kill('SIGTERM');
  const force = setTimeout(() => child.kill('SIGKILL'), 10000);
  await new Promise(done => child.once('exit', done));
  clearTimeout(force);
};
const wait = async (fn, label, timeout = 35000) => {
  const until = Date.now() + timeout;
  while (Date.now() < until) {
    try { if (await fn()) return; } catch {}
    await new Promise(done => setTimeout(done, 90));
  }
  throw new Error('Timed out: ' + label + '\n' + serverLog.slice(-7000));
};
const get = async path => {
  const response = await fetch(base + path);
  if (!response.ok) throw new Error(path + ': HTTP ' + response.status + ' ' + await response.text());
  return response.json();
};
const choices = id => get('/api/pages/' + id + '/team/choices');
const feedback = (id, record) => get('/api/pages/' + id + '/team/choices/' + record + '/feedback');

server = start();
try {
  await wait(async () => (await fetch(base + '/api/health')).ok, 'seeded native host', 50000);
  const { works, provider } = await get('/__rim/fixture');
  assert.equal(provider, 'explicit synthetic HTTP transport');
  const source = (await choices(works.source)).choices;
  assert.equal(source.length, 1);
  assert.equal(source[0].recordId, works.record);
  assert.equal(source[0].outcome, 'adopted');
  assert.ok(source[0].resultMessageId);
  assert.equal((await feedback(works.source, works.record)).revision, 0);
  checks.push('original Work owns a completed native adaptive result and an immutable human rating');

  browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
    args: process.env.PLAYWRIGHT_CHROMIUM_ARGS
      ? JSON.parse(process.env.PLAYWRIGHT_CHROMIUM_ARGS) : undefined,
  });
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on('pageerror', error => errors.push(error.message));
  const openDecisions = async () => {
    await page.getByRole('button', { name: 'How this page chose collaborators', exact: true }).click();
    await page.locator('.collaborator-choice').first().waitFor();
  };
  const openFeedback = async () => {
    await page.getByRole('button', { name: 'Guidance from this result', exact: true }).first().click();
    await page.locator('.collaborator-feedback textarea').first().waitFor();
  };
  const editor = () => page.locator('.collaborator-feedback').first();
  const submit = async () => {
    await editor().getByRole('button', { name: 'Review and save guidance', exact: true }).click();
    await editor().getByRole('button', { name: 'Confirm', exact: true }).click();
  };
  const sendChoice = async id => {
    await page.goto(base + '/page/' + id);
    await page.locator('.composer textarea').fill('Select one collaborator with prior work outcomes');
    await page.getByRole('button', { name: 'Send message', exact: true }).click();
    await wait(async () => {
      const result = (await choices(id)).choices;
      return result.length === 1 && Boolean(result[0].resultMessageId);
    }, 'native choice delivered for ' + id);
    return (await choices(id)).choices[0];
  };

  await page.goto(base + '/page/' + works.source);
  await openDecisions();
  await openFeedback();
  await editor().getByText('No guidance saved.').waitFor();
  await editor().locator('textarea').fill('Check recorded cache timing before proposing a fix.');
  await submit();
  await editor().getByText('Saved for this page only.').waitFor();
  assert.equal((await feedback(works.source, works.record)).current.scope, 'work');
  checks.push('actual browser saves Work-only guidance that keeps this rated result local');

  const before = await sendChoice(works.baseline);
  assert.deepEqual(before.evidence, []);
  checks.push('a Work-only note keeps the rated result out of a different native Work');

  await page.goto(base + '/page/' + works.source);
  await openDecisions();
  await openFeedback();
  await editor().getByText('Saved for this page only.').waitFor();
  await editor().locator('select').selectOption('collaborator');
  await editor().getByRole('button', { name: 'Review and save guidance', exact: true }).click();
  await editor().getByText('Share this note with the same collaborator in other pages?', { exact: false }).waitFor();
  assert.equal((await feedback(works.source, works.record)).revision, 1,
    'review step must not mutate native consent');
  await editor().getByRole('button', { name: 'Confirm', exact: true }).click();
  await editor().getByText('Saved for this collaborator across pages.').waitFor();
  const sharedNote = await feedback(works.source, works.record);
  assert.equal(sharedNote.revision, 2);
  assert.equal(sharedNote.current.scope, 'collaborator');
  assert.equal(sharedNote.current.withdrawn, false);
  checks.push('second confirmation grants exact collaborator scope through real native CAS');

  const later = await sendChoice(works.shared);
  assert.equal(later.evidence.length, 1);
  assert.equal(later.evidence[0].recordId, works.record);
  assert.equal(later.evidence[0].sourceWorkId, works.source);
  assert.ok(later.evidence[0].sourceMessageId);
  await openDecisions();
  await page.locator('.collaborator-choice details summary').click();
  await page.getByText('Previously rated: used', { exact: true }).waitFor();
  const sourceLink = page.locator('.collaborator-choice details a.session-link').first();
  await sourceLink.waitFor();
  assert.match(await sourceLink.innerText(), /Original collaborator outcome/);
  await page.locator('.composer textarea').fill('Leave my later Work draft in place.');
  await sourceLink.click();
  await page.getByRole('heading', { name: 'Original collaborator outcome', exact: true }).waitFor();
  checks.push('another completed Work visibly links native selection to rated source and returns there');

  // A source return must work with the same editor in Chinese, not merely
  // leave translated strings in the locale bundle.
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.locator('#interface-language').selectOption('zh-CN');
  await page.getByRole('button', { name: '关闭对话框', exact: true }).click();
  await page.getByRole('button', { name: '查看这项工作的协作者选择', exact: true }).click();
  await page.getByRole('button', { name: '这份成果留下的协作经验', exact: true }).click();
  await editor().getByText('已允许同一协作者跨工作使用。', { exact: true }).waitFor();
  await page.getByRole('button', { name: '设置', exact: true }).click();
  await page.locator('#interface-language').selectOption('en');
  await page.getByRole('button', { name: 'Close dialog', exact: true }).click();
  await editor().getByText('Saved for this collaborator across pages.').waitFor();
  checks.push('same source-bound guidance survives Chinese and English user navigation');

  // The receiving Work must finish an actual approved file operation, not
  // stop at a collaborator-selection panel. This is a separate scripted
  // model call, not an unprompted provider-learning experiment.
  await page.goto(base + '/page/' + works.shared);
  const artifactsBefore = (await get('/api/pages/' + works.shared + '/artifacts')).artifacts.length;
  await page.locator('.composer textarea').fill('BUILD_RIM_APPROVED_ARTIFACT');
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  await page.getByText('Your approval is needed', { exact: true }).waitFor({ timeout: 20000 });
  assert.equal((await get('/api/pages/' + works.shared + '/artifacts')).artifacts.length,
    artifactsBefore, 'unapproved model proposal must not create an artifact');
  await page.getByRole('button', { name: 'Allow once', exact: true }).click();
  await page.getByRole('button', { name: /rim-choice-followup/ }).waitFor({ timeout: 20000 });
  await wait(async () => (await get('/api/pages/' + works.shared + '/artifacts')).artifacts.length > artifactsBefore,
    'real native file result recorded in receiving Work');
  await page.getByRole('button', { name: /rim-choice-followup/ }).click();
  await page.getByText(/A real approval-gated Work artifact from a scripted model fixture/).waitFor();
  checks.push('later source-influenced Work can produce a real file only after its own approval');

  // Return an actual selected file-turn result to Home, retaining the exact
  // originating message, then navigate back to that Work's original position.
  const fileResult = page.locator('.message-assistant')
    .filter({ hasText: 'Approved file work completed in the receiving Work.' }).last();
  await fileResult.getByRole('button', { name: 'Bring to Home', exact: true }).click();
  const returnDialog = page.getByRole('dialog', { name: 'Bring this back to Home.', exact: true });
  await returnDialog.waitFor();
  await returnDialog.getByRole('button', { name: 'Bring to Home', exact: true }).click();
  await page.getByRole('heading', { name: 'A place to keep going.', exact: true }).waitFor();
  const returnedResult = page.locator('.message-user')
    .filter({ hasText: 'Approved file work completed in the receiving Work.' }).last();
  const returnSource = returnedResult.locator('.source-line a.session-link');
  await returnSource.waitFor();
  assert.match(await returnSource.getAttribute('href'), /#message-/);
  await returnSource.click();
  await page.getByRole('heading', { name: 'After explicit sharing', exact: true }).waitFor();
  assert.ok(new URL(page.url()).pathname.endsWith('/' + works.shared));
  await page.locator('.composer textarea').fill('Leave my later Work draft in place.');
  checks.push('approved Work artifact returns through Home with original message source and draft continuity');

  await page.goto(base + '/page/' + works.source);
  await openDecisions();
  await openFeedback();
  await editor().getByRole('button', { name: 'Withdraw guidance', exact: true }).click();
  await editor().getByText('Withdraw this guidance from future use?', { exact: false }).waitFor();
  await editor().getByRole('button', { name: 'Confirm', exact: true }).click();
  await editor().getByText('This guidance has been withdrawn for future use.').waitFor();
  const revoked = await feedback(works.source, works.record);
  assert.equal(revoked.revision, 3);
  assert.equal(revoked.current.withdrawn, true);
  checks.push('withdrawal is an operator-confirmed native revision');

  const future = await sendChoice(works.withdrawn);
  assert.deepEqual(future.evidence, []);
  assert.equal((await choices(works.shared)).choices[0].evidence[0].recordId, works.record);
  await page.goto(base + '/page/' + works.shared);
  assert.equal(await page.locator('.composer textarea').inputValue(), 'Leave my later Work draft in place.');
  await openDecisions();
  await page.locator('.collaborator-choice details summary').click();
  await page.getByText('Previously rated: used', { exact: true }).waitFor();
  checks.push('revoke excludes only future Work, preserving past choice evidence and the receiving draft');

  if (screenshots) {
    await mkdir(screenshots, { recursive: true });
    await page.screenshot({ path: join(screenshots, 'prior-choice-with-original-evidence.png') });
  }
  await stop(server);
  server = start();
  await wait(async () => (await fetch(base + '/api/health')).ok, 'native host restart');
  assert.equal((await feedback(works.source, works.record)).current.withdrawn, true);
  assert.equal((await choices(works.shared)).choices[0].evidence[0].recordId, works.record);
  assert.deepEqual((await choices(works.withdrawn)).choices[0].evidence, []);
  checks.push('single World SQLite restart retains withdrawal and prior historical choice');

  // A direct consultation with no previously delivered guidance must
  // expose its own result and editor without first asking for adaptive choice.
  const sendOrdinary = async id => {
    await page.goto(base + '/page/' + id);
    await page.locator('.composer textarea').fill('Consult this already-known collaborator on the new Work.');
    await page.getByRole('button', { name: 'Send message', exact: true }).click();
    await wait(async () => {
      const result = (await choices(id)).guidedConsultations;
      return result.length === 1 && Boolean(result[0].resultMessageId);
    }, 'ordinary result delivered for ' + id);
    return (await choices(id)).guidedConsultations[0];
  };
  const plain = await sendOrdinary(works.plain);
  assert.deepEqual(plain.guidance, []);
  assert.deepEqual((await choices(works.plain)).choices, []);
  await openDecisions();
  await page.getByText(/^Consultation with /).waitFor();
  assert.equal(await page.getByText(/^Original guidance \(/).count(), 0);
  await openFeedback();
  await editor().getByText('No guidance saved.', { exact: false }).waitFor();
  const correction = 'Distinguish observed cold-start timing from an estimate.';
  await editor().locator('textarea').fill(correction);
  await editor().locator('select').selectOption('collaborator');
  await editor().getByRole('button', { name: 'Review and save guidance', exact: true }).click();
  await editor().getByText('Share this note with the same collaborator in other pages?', { exact: false }).waitFor();
  assert.equal((await feedback(works.plain, plain.recordId)).revision, 0);
  await editor().getByRole('button', { name: 'Confirm', exact: true }).click();
  await editor().getByText('Saved for this collaborator across pages.').waitFor();

  await stop(server);
  server = start();
  await wait(async () => (await fetch(base + '/api/health')).ok, 'restart after ordinary guidance');
  assert.equal((await feedback(works.plain, plain.recordId)).current.content, correction);
  const receiving = await sendOrdinary(works.receiving);
  assert.deepEqual(receiving.guidance, [{
    sourceWorkId: works.plain, sourceRecordId: plain.recordId,
    sourceMessageId: plain.resultMessageId, revision: 1, content: correction,
  }]);
  await openDecisions();
  await page.locator('.collaborator-choice details summary').click();
  await page.getByText(correction, { exact: true }).waitFor();
  const ordinarySource = page.locator('.collaborator-choice details a.session-link').first();
  await ordinarySource.waitFor();
  await ordinarySource.click();
  await page.getByRole('heading', { name: 'First ordinary consultation', exact: true }).waitFor();
  assert.ok(new URL(page.url()).pathname.endsWith('/' + works.plain));
  checks.push('first ordinary result can receive explicit guidance in its Work, survive restart and guide a later ordinary consultation with a returnable source');

  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ passed: checks.length, checks, works,
    provider: 'explicit synthetic HTTP; actual World/Kernel/SQLite and rendered browser' }));
} catch (error) {
  console.error(error.stack, '\nSERVER:\n', serverLog.slice(-12000));
  process.exitCode = 1;
} finally {
  await browser?.close();
  await stop(server);
  await rm(directory, { recursive: true, force: true });
}
