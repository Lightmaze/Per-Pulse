/** Actual disconnected material-to-Work journey; no model responses are invented.
 * Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
 */
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtemp, mkdir, readdir, readFile, writeFile, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const directory = await mkdtemp(join(tmpdir(), 'per-pulse-materials-'));
const screenshots = process.env.PER_PULSE_MATERIAL_SCREENSHOTS;
const socket = createServer();
await new Promise(done => socket.listen(0, '127.0.0.1', done));
const port = socket.address().port;
await new Promise(done => socket.close(done));
const base = 'http://127.0.0.1:' + port;
const checks = [];
const errors = [];
let serverLog = '';
let browser;
const env = { ...process.env };
for (const key of ['P_PULSE_CHAT_ENDPOINT', 'P_PULSE_CHAT_MODEL', 'P_PULSE_API_KEY', 'P_PULSE_CREDENTIAL_ENV']) delete env[key];
const start = () => {
  const child = spawn(process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'), [
    '-m', 'per_pulse.cli', '--data-dir', directory, '--port', String(port),
  ], { cwd: root, env, stdio: ['ignore', 'pipe', 'pipe'] });
  child.stdout.on('data', data => { serverLog += data; });
  child.stderr.on('data', data => { serverLog += data; });
  return child;
};
const stop = async child => {
  if (!child || child.exitCode !== null || child.signalCode !== null) return;
  child.kill('SIGTERM');
  const force = setTimeout(() => child.kill('SIGKILL'), 9000);
  await new Promise(done => child.once('exit', done));
  clearTimeout(force);
};
const wait = async (fn, label, timeout = 20000) => {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    try { if (await fn()) return; } catch { /* Wait for the actual state. */ }
    await new Promise(done => setTimeout(done, 80));
  }
  throw new Error('Timed out: ' + label + '\n' + serverLog);
};
const ready = () => wait(async () => (await fetch(base + '/api/health')).ok, 'service ready');
const files = () => readdir(join(directory, 'workspace/uploads')).catch(() => []);
let server = start();

try {
  await ready();
  assert.equal((await fetch(base + '/api/health').then(r => r.json())).providerConfigured, false);
  browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: 'en-US' });
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base);
  await page.locator('.composer textarea').waitFor();
  const create = async title => {
    await page.getByRole('button', { name: 'Create a page', exact: true }).click();
    await page.getByRole('textbox', { name: 'Page name', exact: true }).fill(title);
    await page.getByRole('textbox', { name: 'Where should we begin?', exact: true }).fill('Use a source, then keep the selected finding.');
    await page.getByRole('button', { name: 'Create page', exact: true }).click();
    await page.getByRole('heading', { name: title, exact: true }).waitFor();
    return new URL(page.url()).pathname.split('/').pop();
  };
  const open = async () => {
    await page.getByRole('button', { name: 'Materials', exact: true }).click();
    await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor();
    await wait(async () => !(await page.getByRole('button', { name: 'Refresh', exact: true }).isDisabled()), 'material listing');
  };
  const close = () => page.getByRole('button', { name: 'Close dialog', exact: true }).click();
  const shot = async name => {
    if (screenshots) { await mkdir(screenshots, { recursive: true }); await page.screenshot({ path: join(screenshots, name + '.png'), fullPage: true }); }
  };
  const firstId = await create('Field notes');
  // Ordinary dotfiles are user materials. The UI should not silently hide
  // them or offer internal Git metadata as source files.
  await writeFile(join(directory, 'workspace', '.env'), 'EXAMPLE_KEY=not-a-credential\n');
  await writeFile(join(directory, 'workspace', '.gitignore'), 'dist/\n');
  await mkdir(join(directory, 'workspace', '.git'), { recursive: true });
  await open();
  // The Refresh control can be enabled before the asynchronous directory
  // response has populated the list. Observe the actual file rather than
  // sampling a transient empty render.
  const gitignore = page.locator('.material-list button').filter({ hasText: '.gitignore' });
  await gitignore.waitFor({ state: 'visible' });
  assert.equal(await gitignore.count(), 1);
  assert.equal(await page.locator('.material-list').getByRole('button', { name: '.git/', exact: true }).count(), 0);
  await page.locator('.material-list button').filter({ hasText: '.env' }).click();
  // Plain-text dotfiles open directly as source; only Markdown/CSV have a Source toggle.
  await page.locator('.material-preview > h3').waitFor();
  assert.equal(await page.locator('.material-preview > h3').innerText(), '.env');
  assert.equal(await page.locator('.material-preview pre').innerText(), 'EXAMPLE_KEY=not-a-credential\n');
  await close();
  checks.push('User dotfiles are visible, previewable source materials without exposing Git internals');
  // A real >200-file folder is browsable and previewable without bypassing
  // the native scoped file API or treating the first listing as the whole directory.
  const longFolder = join(directory, 'workspace', 'many-notes');
  await mkdir(longFolder);
  for (let index = 0; index < 225; index++) {
    await writeFile(join(longFolder, `note-${String(index).padStart(4, '0')}.txt`),
      `Source note ${index}\n`);
  }
  await open();
  const materialDialog = page.getByRole('dialog', { name: 'Materials', exact: true });
  await materialDialog.getByRole('button', { name: 'many-notes/', exact: true }).click();
  const more = materialDialog.getByRole('button', { name: 'Load more files', exact: true });
  await more.waitFor();
  const firstNames = await materialDialog.locator('.material-list button').allTextContents();
  assert.equal(firstNames.length, 200);
  const missingName = Array.from({ length: 225 }, (_, index) =>
    `note-${String(index).padStart(4, '0')}.txt`).find(name =>
    !firstNames.some(text => text.includes(name)));
  assert.ok(missingName, 'some source must be after the first directory page');

  // A new file arriving during pagination must not force a fresh browse.
  // Refresh remains available for entries inserted before our position.
  await writeFile(join(longFolder, 'new-entry.txt'), 'Newer source\n');
  await more.click();
  await materialDialog.getByText(
    'This folder changed. Continued after the last file; refresh to see earlier additions.',
    { exact: true },
  ).waitFor();
  assert.ok(await materialDialog.locator('.material-list button').count() >= 225,
    'Existing directory pages remain available without forcing a full restart');
  await materialDialog.locator('.material-list button').filter({ hasText: missingName }).waitFor();
  await materialDialog.locator('.material-list button').filter({ hasText: missingName }).click();
  assert.equal(await materialDialog.locator('.material-preview > h3').innerText(), missingName);
  assert.ok((await materialDialog.locator('.material-preview pre').innerText()).startsWith('Source note '));
  await close();
  await rm(longFolder, { recursive: true, force: true });
  checks.push('Directory continuation survives a new file, retains the previous listing and opens a later original source');
  const composer = page.locator('.composer textarea');
  await composer.fill('Keep my question and its page link.');
  await composer.evaluate(el => el.setSelectionRange('Keep my '.length, 'Keep my question'.length));
  await page.getByRole('button', { name: 'Link a page', exact: true }).click();
  await page.getByRole('option', { name: /^Home\b/ }).click();
  await wait(async () => composer.evaluate(el => document.activeElement === el), 'composer receives focus after page link');
  assert.equal(await composer.inputValue(), 'Keep my Home and its page link.');
  assert.equal(await composer.evaluate(el => el.selectionStart), 'Keep my Home'.length);
  assert.equal(await composer.evaluate(el => el.selectionEnd), 'Keep my Home'.length);
  await page.keyboard.type(' follow-up');
  const before = await composer.inputValue();
  assert.equal(before, 'Keep my Home follow-up and its page link.');
  const source = '# Field notes\n\nA useful source stays available in the next Work.\n\n<script>window.materialExecuted = true</script>\n';
  const filename = 'A deliberately long field-note title about sources and continued work ' + 'long-name-'.repeat(8) + '.md';
  await open();
  await page.getByLabel('Choose a file', { exact: true }).setInputFiles({ name: filename, mimeType: 'text/markdown', buffer: Buffer.from(source) });
  assert.equal((await files()).length, 0, 'Selecting a file must not upload it');
  await page.getByRole('button', { name: 'Upload file', exact: true }).click();
  await page.getByRole('button', { name: 'Add to draft', exact: true }).waitFor();
  await wait(async () => page.locator('.material-preview > h3').evaluate(el => document.activeElement === el), 'preview receives focus');
  await page.locator('.markdown-document').getByRole('heading', { name: 'Field notes', exact: true }).waitFor();
  await page.getByRole('button', { name: 'Source', exact: true }).click();
  assert.equal(await page.locator('.material-preview pre').innerText(), source);
  assert.equal(await page.evaluate(() => window.materialExecuted), undefined, 'Material text is never executed as HTML');
  const [storedName] = await files();
  const path = 'uploads/' + storedName;
  assert.equal(await readFile(join(directory, 'workspace', path), 'utf8'), source);
  await page.getByRole('button', { name: 'Read', exact: true }).click();
  await shot('materials-desktop');
  await page.getByRole('button', { name: 'Add to draft', exact: true }).click();
  assert.equal(await page.locator('.composer textarea').inputValue(), before);
  await page.getByRole('button', { name: `Remove ${filename} from this message`, exact: true }).waitFor();
  assert.equal(await page.locator('.reference-count').innerText(), '1');
  await wait(async () => page.locator('.composer textarea').evaluate(el => document.activeElement === el), 'composer receives focus after native attachment');
  await page.keyboard.press('End');
  await page.keyboard.type(' Continue with the source.');
  const continued = before + ' Continue with the source.';
  assert.equal(await composer.inputValue(), continued);
  await page.reload();
  await page.locator('.composer textarea').waitFor();
  await page.getByRole('button', { name: `Remove ${filename} from this message`, exact: true }).waitFor();
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  await wait(async () => (await fetch(base + '/api/pages/' + firstId).then(r => r.json())).messages.some(m => m.content.includes(path)), 'native saved source reference');
  const first = await fetch(base + '/api/pages/' + firstId).then(r => r.json());
  assert.ok(first.messages.at(-1).content.includes(continued), 'Keyboard continuation reaches the explicitly sent native message');
  assert.equal(first.messages.at(-1).references[0].targetPageId, 'home');
  assert.equal(first.messages.at(-1).role, 'user');
  assert.equal(first.messages.at(-1).materials[0].sha256, createHash('sha256').update(source).digest('hex'));
  assert.equal(first.messages.at(-1).materials[0].path, path);
  assert.equal(first.provider.configured, false);
  checks.push('Explicit upload, escaped preview, native versioned attachment, existing draft and page link survive reload and send');

  await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Home', exact: true }).click();
  const secondId = await create('Another reading');
  await page.locator('.composer textarea').fill('A different question about the same source.');
  await open();
  await page.locator('.material-list').getByRole('button', { name: 'uploads/', exact: true }).click();
  await page.locator('.material-list button').filter({ hasText: storedName }).click();
  await page.getByRole('button', { name: 'Add to draft', exact: true }).click();
  await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
  await wait(async () => await page.locator('.composer-materials li').count() === 1, 'second Work source attached');
  assert.ok((await page.locator('.composer textarea').inputValue()).startsWith('A different question about the same source.'));
  assert.equal((await files()).length, 1, 'The second Work reuses the file without uploading again');
  assert.equal(await page.getByText(continued, { exact: true }).count(), 0);
  const reused = (await fetch(base + '/api/pages/' + secondId + '/materials').then(r => r.json())).materials[0];
  const sourceReceipt = first.messages.at(-1).materials[0];
  assert.equal(reused.originPageId, firstId);
  assert.equal(reused.originMaterialId, sourceReceipt.id);
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  await wait(async () => (await fetch(base + '/api/pages/' + secondId).then(r => r.json())).messages.some(m =>
    m.materials?.some(item => item.id === reused.id)), 'second Work source input');
  const second = await fetch(base + '/api/pages/' + secondId).then(r => r.json());
  const secondMessage = second.messages.find(m => m.materials?.some(item => item.id === reused.id));
  await page.locator('[data-message-id="' + secondMessage.id + '"]').getByRole('button', { name: filename, exact: true }).click();
  await page.getByText('Original upload: Field notes', { exact: true }).waitFor();
  // Keep a real download of the reused source pending while following its
  // original upload. The original must remain independently downloadable.
  const reusedDownloadUrl = '**/api/pages/' + secondId + '/materials/' + reused.id + '/download';
  let releaseReused, observeReused, finishReused;
  const reusedGate = new Promise(resolve => { releaseReused = resolve; });
  const reusedObserved = new Promise(resolve => { observeReused = resolve; });
  const reusedFinished = new Promise(resolve => { finishReused = resolve; });
  const holdReusedDownload = async route => {
    try {
      const response = await route.fetch();
      observeReused(response.status());
      await reusedGate;
      await route.fulfill({ response }).catch(() => {});
    } finally { finishReused(); }
  };
  await page.route(reusedDownloadUrl, holdReusedDownload);
  let sourceDownloadCount = 0;
  const countSourceDownload = () => sourceDownloadCount++;
  page.on('download', countSourceDownload);
  const sourceDialog = page.getByRole('dialog', { name: 'Source files', exact: true });
  await sourceDialog.getByRole('button', { name: 'Download original', exact: true }).click();
  try {
    assert.equal(await reusedObserved, 200);
    const originalRead = page.waitForResponse(response =>
    response.url().endsWith('/api/pages/' + firstId + '/materials/' + sourceReceipt.id) && response.status() === 200);
    await page.getByRole('button', { name: 'Open original material from its source page', exact: true }).click();
    await originalRead;
    // The source inspector is titled "Source files"; the separate workspace
    // picker is titled "Materials". Keep the exact source dialog visible
    // throughout this native original-read transition.
    await page.getByRole('dialog', { name: 'Source files', exact: true }).waitFor({ state: 'visible' });
    await page.getByRole('button', { name: 'Open original material from its source page', exact: true }).waitFor({ state: 'detached' });
    await page.getByRole('dialog', { name: 'Source files', exact: true }).getByRole('heading', { name: filename, exact: true }).waitFor();
    assert.equal(new URL(page.url()).pathname.split('/').pop(), secondId, 'Inspecting the original source does not steal the active Work');
    assert.equal((await page.getByRole('dialog', { name: 'Source files', exact: true }).getByRole('region', { name: 'Source file preview' }).textContent()).includes('A useful source stays available'), true);
    const originalDownload = page.waitForEvent('download');
    await sourceDialog.getByRole('button', { name: 'Download original', exact: true }).click();
    const savedOriginal = await originalDownload;
    assert.equal(savedOriginal.suggestedFilename(), filename);
    assert.equal(await readFile(await savedOriginal.path(), 'utf8'), source);
    assert.equal(sourceDownloadCount, 1);
  } finally {
    releaseReused();
    await reusedFinished;
    await page.unroute(reusedDownloadUrl, holdReusedDownload);
  }
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(sourceDownloadCount, 1, 'The canceled reused-source response cannot start another download');
  page.off('download', countSourceDownload);
  await close();
  assert.equal((await fetch(base + '/api/pages/' + secondId).then(r => r.json())).messages.find(m => m.id === secondMessage.id).materials[0].sha256, sourceReceipt.sha256);
  checks.push('A second Work follows the verified original upload while its reused-source download is pending, saves the exact original bytes, and stays in the current Work');

  await open();
  const picker = page.getByLabel('Choose a file', { exact: true });
  await picker.setInputFiles({ name: 'empty.txt', mimeType: 'text/plain', buffer: Buffer.alloc(0) });
  await page.getByRole('button', { name: 'Upload file', exact: true }).click();
  await page.getByRole('alert').filter({ hasText: 'This file is empty.' }).waitFor();
  await picker.setInputFiles({ name: 'large.txt', mimeType: 'text/plain', buffer: Buffer.alloc(1024 * 1024 + 1, 97) });
  await page.getByRole('button', { name: 'Upload file', exact: true }).click();
  await page.getByRole('alert').filter({ hasText: 'Choose text of at most 1 MiB' }).waitFor();
  await picker.setInputFiles({ name: 'binary.txt', mimeType: 'text/plain', buffer: Buffer.from([97, 0, 98]) });
  await page.getByRole('button', { name: 'Upload file', exact: true }).click();
  await page.getByRole('alert').filter({ hasText: 'UTF-8 text' }).waitFor();
  assert.equal((await files()).length, 1);
  await close();
  checks.push('Empty, oversized and binary files show specific errors without creating files');

  // Leave a read pending, dismiss it and navigate before its response arrives.
  let release;
  let held;
  const gate = new Promise(done => { release = done; });
  const pending = new Promise(done => { held = done; });
  const pattern = '**/api/workspace/files/content?*';
  await page.route(pattern, async route => {
    const response = await route.fetch();
    held(); await gate;
    await route.fulfill({ response }).catch(() => {});
  });
  await open();
  await page.locator('.material-list').getByRole('button', { name: 'uploads/', exact: true }).click();
  await page.locator('.material-list button').filter({ hasText: storedName }).click();
  await pending;
  await page.keyboard.press('Escape');
  await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Field notes', exact: true }).click();
  await page.locator('.composer textarea').fill('This draft must stay in the first Work.');
  release();
  await page.unroute(pattern);
  assert.equal(await page.getByRole('dialog').count(), 0);
  assert.equal(await page.locator('.composer textarea').inputValue(), 'This draft must stay in the first Work.');
  checks.push('A late file read cannot reopen the dialog or change another Work draft');

  // A native reference can finish on the server while its response is held.
  // Dismissing that dialog must not steal focus or attach to either draft.
  await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Another reading', exact: true }).click();
  await page.getByRole('heading', { name: 'Another reading', exact: true }).waitFor();
  const canceledDraft = 'A new question, not yet sent.';
  await composer.fill(canceledDraft);
  await open();
  await page.locator('.material-list').getByRole('button', { name: 'uploads/', exact: true }).click();
  await page.locator('.material-list button').filter({ hasText: storedName }).click();
  const attachPattern = '**/api/pages/' + secondId + '/materials/reference';
  let releaseAttach, observeAttach, completeAttach;
  const attachGate = new Promise(done => { releaseAttach = done; });
  const attachObserved = new Promise(done => { observeAttach = done; });
  const attachCompleted = new Promise(done => { completeAttach = done; });
  await page.route(attachPattern, async route => {
    try {
      const response = await route.fetch();
      observeAttach({ status: response.status(), body: await response.json() });
      await attachGate;
      await route.fulfill({ response }).catch(() => {});
    } finally { completeAttach(); }
  });
  try {
    await page.getByRole('button', { name: 'Add to draft', exact: true }).click();
    const confirmed = await attachObserved;
    // The native reference endpoint returns 201 even for an idempotent reuse.
    assert.equal(confirmed.status, 201);
    assert.equal(confirmed.body.repeated, true);
    assert.deepEqual(confirmed.body.material, reused);
    await page.keyboard.press('Escape');
    await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
    await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Field notes', exact: true }).click();
    await page.getByRole('heading', { name: 'Field notes', exact: true }).waitFor();
    await composer.waitFor();
    await page.getByRole('button', { name: 'Materials', exact: true }).focus();
  } finally {
    releaseAttach();
  }
  await attachCompleted;
  await page.unroute(attachPattern);
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await composer.inputValue(), 'This draft must stay in the first Work.');
  assert.equal(await page.locator('.composer-materials li').count(), 0);
  assert.equal(await page.getByRole('button', { name: 'Materials', exact: true }).evaluate(el => document.activeElement === el), true);
  await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Another reading', exact: true }).click();
  await page.getByRole('heading', { name: 'Another reading', exact: true }).waitFor();
  assert.equal(await composer.inputValue(), canceledDraft);
  assert.equal(await page.locator('.composer-materials li').count(), 0);
  assert.deepEqual((await fetch(base + '/api/pages/' + secondId + '/materials').then(r => r.json())).materials, [reused]);
  assert.equal((await files()).length, 1);
  await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Field notes', exact: true }).click();
  await page.getByRole('heading', { name: 'Field notes', exact: true }).waitFor();
  assert.equal(await composer.inputValue(), 'This draft must stay in the first Work.');
  checks.push('Late confirmed reference retains the native source but does not attach to either draft or steal focus');

  const oldIdentity = await fetch(base + '/api/bootstrap').then(r => r.json());
  await stop(server);
  server = start();
  await ready();
  // The same World after a restart keeps serving its files; another World does not.
  const sameWorld = await fetch(base + '/api/workspace/files', { headers: {
    'X-Per-Pulse-World': oldIdentity.workspaceId, 'X-Per-Pulse-Service-Instance': oldIdentity.serviceInstanceId,
  } });
  assert.equal(sameWorld.status, 200);
  const otherWorld = await fetch(base + '/api/workspace/files', { headers: { 'X-Per-Pulse-World': 'another-world' } });
  assert.equal(otherWorld.status, 409);
  await page.reload();
  await page.locator('.composer textarea').waitFor();
  assert.equal(await page.locator('.composer textarea').inputValue(), 'This draft must stay in the first Work.');
  await page.setViewportSize({ width: 375, height: 812 });
  await open();
  await page.locator('.material-list').getByRole('button', { name: 'uploads/', exact: true }).click();
  await page.locator('.material-list button').filter({ hasText: storedName }).click();
  await page.getByRole('button', { name: 'Add to draft', exact: true }).waitFor();
  await page.getByRole('button', { name: 'Source', exact: true }).click();
  assert.equal(await page.locator('.material-preview pre').innerText(), source);
  await page.getByRole('button', { name: 'Read', exact: true }).click();
  await page.locator('.markdown-document').getByRole('heading', { name: 'Field notes', exact: true }).waitFor();
  const bounds = await page.getByRole('dialog').boundingBox();
  assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= 375);
  assert.equal(await page.getByRole('dialog').evaluate(el => el.scrollWidth <= el.clientWidth), true, 'Long file names must wrap on a phone');
  const visiblePreview = await page.locator('.markdown-document').boundingBox();
  const closeButton = await page.getByRole('button', { name: 'Close dialog', exact: true }).boundingBox();
  assert.ok(visiblePreview.y + Math.min(visiblePreview.height, 160) < bounds.y + bounds.height,
    'Opening a material must reveal its content, not just focus a heading near the bottom edge');
  assert.ok(closeButton.y >= bounds.y && closeButton.y + closeButton.height <= bounds.y + bounds.height,
    'The dialog close control remains visible while the material body scrolls');
  await shot('materials-mobile');
  await page.keyboard.press('Escape');
  assert.equal(await page.getByRole('button', { name: 'Materials', exact: true }).evaluate(el => document.activeElement === el), true);
  await page.setViewportSize({ width: 1280, height: 900 });
  checks.push('Native file and draft survive service restart; phone layout and Escape focus work');

  await page.locator(`[data-message-id="${first.messages.at(-1).id}"]`).getByRole('button', { name: filename, exact: true }).click();
  const originalDialog = page.getByRole('dialog', { name: 'Source files', exact: true });
  const savedSource = page.waitForEvent('download');
  await originalDialog.getByRole('button', { name: 'Download original', exact: true }).click();
  const downloadedSource = await savedSource;
  assert.equal(downloadedSource.suggestedFilename(), filename);
  await downloadedSource.saveAs(join(directory, 'exported-source.md'));
  assert.equal(await readFile(join(directory, 'exported-source.md'), 'utf8'), source);
  assert.equal(await page.evaluate(() => window.materialExecuted), undefined);
  await close();
  assert.equal(await page.locator('.composer textarea').inputValue(), 'This draft must stay in the first Work.');
  checks.push('The original source downloads after a disconnected restart with its original name, exact bytes and retained draft');

  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.locator('#interface-language').selectOption('zh-CN');
  await page.getByRole('button', { name: '关闭对话框', exact: true }).click();
  await page.getByRole('button', { name: '材料', exact: true }).click();
  await page.getByRole('dialog', { name: '材料', exact: true }).waitFor();
  await page.getByText('工作区文件', { exact: true }).waitFor();
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: '设置', exact: true }).click();
  await page.locator('#interface-language').selectOption('en');
  await close();
  checks.push('Chinese controls use the same material flow without changing authored drafts');

  const finding = 'A useful source stays available in the next Work.';
  await page.locator('.composer textarea').fill(finding + '\nSource: ' + path);
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  await page.locator('.message').filter({ hasText: finding }).last().getByRole('button', { name: 'Bring to Home', exact: true }).click();
  await page.locator('#return-content').fill(finding);
  await page.getByRole('dialog').getByRole('button', { name: 'Bring to Home', exact: true }).click();
  await page.getByText(finding, { exact: true }).waitFor();
  const home = await fetch(base + '/api/pages/home').then(r => r.json());
  assert.equal(home.messages.at(-1).content, finding);
  assert.equal(home.messages.at(-1).sourcePageId, firstId);
  assert.ok(home.messages.at(-1).sourceMessageId);
  assert.equal(home.messages.some(m => m.content.includes('A different question')), false);
  const receiverAfterReturn = await fetch(base + '/api/pages/' + secondId).then(r => r.json());
  // Page creation already stored an opening instruction; the reused file adds
  // another message. Returning a selected finding Home must not rewrite or
  // append to either original receiver message.
  assert.deepEqual(
    receiverAfterReturn.messages.map(message => [message.id, message.content]),
    second.messages.map(message => [message.id, message.content]),
    'Bringing a finding Home must leave the receiving Work history unchanged',
  );
  checks.push('An authored selected finding returns Home with its exact original Work and message source');
  // Select a batch from the normal file picker, without relying on drop.
  // Native receipts join one unsent Work; they never invoke a model.
  await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Home', exact: true }).click();
  const batchId = await create('Batch sources');
  const batchText = 'Compare these three authored source files. Include the last source.';
  const batchFiles = [
    { name: 'Field A.md', mimeType: 'text/markdown', buffer: Buffer.from('A: original note\n') },
    { name: 'Field B.csv', mimeType: 'text/csv', buffer: Buffer.from('item,value\nB,2\n') },
    { name: 'Field C.json', mimeType: 'application/json', buffer: Buffer.from('{"case":"C"}\n') },
  ];
  await composer.fill('Compare these three authored source files.');
  await open();
  const fileCountBeforeBatch = (await files()).length;
  await page.getByLabel('Choose a file', { exact: true }).setInputFiles(batchFiles);
  assert.equal((await files()).length, fileCountBeforeBatch, 'Choosing multiple files must not upload or send');
  // Hold the second request to observe progress after a real confirmed first
  // receipt. The draft must show ongoing progress, not only generic "Working".
  let releaseSecondUpload;
  const secondUploadReleased = new Promise(resolve => { releaseSecondUpload = resolve; });
  const uploadPattern = '**/api/pages/*/materials*';
  const holdSecondUpload = async route => {
    if (route.request().method() === 'POST'
        && new URL(route.request().url()).searchParams.get('name') === 'Field B.csv') {
      await secondUploadReleased;
    }
    await route.continue();
  };
  await page.route(uploadPattern, holdSecondUpload);
  await page.getByRole('button', { name: 'Upload and attach 3 files', exact: true }).click();
  try {
    await page.getByText('1 of 3 files attached to your draft. Nothing has been sent.', { exact: true }).waitFor();
    assert.equal(await page.locator('.composer-materials li').count(), 1);
  } finally {
    releaseSecondUpload();
  }
  // The held route must finish before it is unregistered. Unrouting while
  // route.continue() is still pending can auto-handle the route a second time.
  await wait(async () => await page.locator('.composer-materials li').count() === 3,
    'all three picker files attached', 45000);
  await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
  await page.unroute(uploadPattern, holdSecondUpload);
  await wait(async () => composer.evaluate(el => document.activeElement === el), 'composer receives focus after complete batch');
  await page.keyboard.press('End');
  await page.keyboard.type(' Include the last source.');
  assert.equal(await composer.inputValue(), batchText);
  await page.reload();
  for (const file of batchFiles) {
    await page.getByRole('button', { name: 'Inspect ' + file.name + ' before sending' }).waitFor();
  }
  assert.equal(await page.locator('.composer textarea').inputValue(), batchText);
  assert.equal((await files()).length, fileCountBeforeBatch + 3, 'All three source files persist in the workspace');
  // Hold the native Send response while the user starts their next message.
  // Its three already-sent sources must leave that next draft on success,
  // without losing the newer text or touching the saved original message.
  let releaseFirstSend;
  let firstSendEntered = false;
  const firstSendReleased = new Promise(resolve => { releaseFirstSend = resolve; });
  const holdFirstSend = async route => {
    if (route.request().method() === 'POST'
      && new URL(route.request().url()).pathname === '/api/pages/' + batchId + '/messages') {
      firstSendEntered = true;
      await firstSendReleased;
    }
    await route.continue();
  };
  await page.route('**/api/pages/*/messages', holdFirstSend);
  try {
    await page.getByRole('button', { name: 'Send message', exact: true }).click();
    await wait(async () => firstSendEntered, 'native Send intercepted before new draft edit', 20000);
    await page.locator('.composer textarea').fill('Keep five source files in this draft.');
    assert.equal(await page.locator('.composer-materials li').count(), 3,
      'The outgoing attachment list remains visible until Send is confirmed');
  } finally {
    releaseFirstSend();
  }
  await wait(async () => (await fetch(base + '/api/pages/' + batchId).then(r => r.json())).messages.some(m =>
    m.materials?.length === 3 && m.content.includes(batchText)), 'batch reaches native Work history on Send');
  await wait(async () => await page.locator('.composer-materials li').count() === 0,
    'confirmed sent sources detached from the next draft');
  await page.unroute('**/api/pages/*/messages', holdFirstSend);
  assert.equal(await page.locator('.composer textarea').inputValue(), 'Keep five source files in this draft.');
  const batch = await fetch(base + '/api/pages/' + batchId).then(r => r.json());
  const batchMessage = batch.messages.find(m => m.materials?.length === 3 && m.content.includes(batchText));
  assert.deepEqual(batchMessage.materials.map(m => m.name), batchFiles.map(f => f.name));
  for (const file of batchFiles) {
    const sourceMaterial = batchMessage.materials.find(m => m.name === file.name);
    assert.equal(sourceMaterial.sha256, createHash('sha256').update(file.buffer).digest('hex'));
  }
  assert.equal(batch.provider.configured, false, 'A batch can be prepared without a model');
  checks.push('Multi-select picker: three source-versioned uploads, draft survives reload, explicit Send records all files in one Work');

  // A second batch must stop at the five-file draft bound without discarding
  // any earlier verified attachment or silently uploading the sixth file.
  const four = Array.from({ length: 4 }, (_, i) => ({
    name: 'Capacity ' + (i + 1) + '.txt', mimeType: 'text/plain',
    buffer: Buffer.from('Material ' + (i + 1) + '\n'),
  }));
  await open();
  await page.getByLabel('Choose a file', { exact: true }).setInputFiles(four);
  await page.getByRole('button', { name: 'Upload and attach 4 files', exact: true }).click();
  await wait(async () => await page.locator('.composer-materials li').count() === 4,
    'four picker files attached before closing the dialog', 45000);
  await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
  // Keep a second dialog mounted with the four-file snapshot while the
  // first tab fills the fifth slot. The stale tab must not upload a sixth.
  const staleTab = await context.newPage();
  staleTab.on('pageerror', error => errors.push(error.message));
  await staleTab.goto(page.url());
  await wait(async () => await staleTab.locator('.composer-materials li').count() === 4, 'second tab has four sources');
  await staleTab.getByRole('button', { name: 'Materials', exact: true }).click();
  await staleTab.getByLabel('Choose a file', { exact: true }).setInputFiles([
    { name: 'Stale 6.txt', mimeType: 'text/plain', buffer: Buffer.from('Must not upload sixth\n') },
    { name: 'Stale 7.txt', mimeType: 'text/plain', buffer: Buffer.from('Must not upload seventh\n') },
  ]);
  const beforeCap = (await files()).length;
  await open();
  await page.getByLabel('Choose a file', { exact: true }).setInputFiles([
    { name: 'Capacity 5.txt', mimeType: 'text/plain', buffer: Buffer.from('Fifth\n') },
    { name: 'Capacity 6.txt', mimeType: 'text/plain', buffer: Buffer.from('Sixth\n') },
  ]);
  await page.getByRole('button', { name: 'Upload and attach 2 files', exact: true }).click();
  await page.getByText('1 of 2 files attached to your draft. Nothing has been sent.', { exact: true }).waitFor();
  await page.getByRole('alert').waitFor();
  assert.equal((await files()).length, beforeCap + 1, 'Over-capacity source was not uploaded');
  assert.equal(await page.locator('.composer-materials li').count(), 5);
  await close();
  await page.reload();
  // A reload renders the app shell before the asynchronous native bootstrap
  // restores the Composer. Wait for the actual persisted draft, as above.
  await wait(async () => await page.locator('.composer-materials li').count() === 5,
    'confirmed sources restored after partial batch reload');
  assert.equal(await page.locator('.composer-materials li').count(), 5, 'Confirmed sources survive a partial batch and reload');
  assert.equal(await page.locator('.composer textarea').inputValue(), 'Keep five source files in this draft.');
  checks.push('Partial picker batch: five-file bound, no sixth upload, all confirmed unsent attachments survive reload');

  let staleWrites = 0;
  await staleTab.route(uploadPattern, route => {
    if (route.request().method() === 'POST') staleWrites++;
    return route.continue();
  });
  await staleTab.getByRole('button', { name: 'Upload and attach 2 files', exact: true }).click();
  await staleTab.getByRole('alert').getByText('You can attach up to five files to one message.', { exact: true }).waitFor();
  assert.equal(staleWrites, 0, 'A stale tab must respect the latest draft capacity before native upload');
  assert.equal((await files()).length, beforeCap + 1);
  await staleTab.close();
  checks.push('Second open dialog reads current five-file capacity before making a native upload');

  // Exercise the actual picker, native committed receipt, two tabs sharing
  // browser storage, and a service restart. No model provider is configured.
  await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Home', exact: true }).click();
  const recoveryId = await create('Recover the original batch');
  const recoveryUrl = page.url();
  const recoveryText = 'Keep all three original sources after the interruption.';
  const recoveryFiles = ['One', 'Two', 'Three'].map(name => ({
    name: 'Recovery ' + name + '.txt', mimeType: 'text/plain', buffer: Buffer.from(name + ' original source\n'),
  }));
  await composer.fill(recoveryText);
  const physicalBefore = (await files()).length;
  const messagesBefore = (await fetch(base + '/api/pages/' + recoveryId).then(r => r.json())).messages.length;
  const peer = await context.newPage();
  peer.on('pageerror', error => errors.push(error.message));
  await peer.goto(recoveryUrl);
  await peer.getByRole('button', { name: 'Materials', exact: true }).click();
  await open();
  const recoveryPattern = '**/api/pages/' + recoveryId + '/materials?*';
  const postIds = [];
  let committed;
  let releaseLostResponse;
  const lostResponseGate = new Promise(resolve => { releaseLostResponse = resolve; });
  const loseSecond = async route => {
    if (route.request().method() !== 'POST') return route.continue();
    postIds.push(route.request().headers()['x-per-pulse-upload-id']);
    if (new URL(route.request().url()).searchParams.get('name') !== recoveryFiles[1].name) return route.continue();
    const actual = await route.fetch();
    assert.equal(actual.status(), 201);
    committed = (await actual.json()).material;
    await lostResponseGate;
    await route.abort('failed');
  };
  await page.route(recoveryPattern, loseSecond);
  await page.getByLabel('Choose a file', { exact: true }).setInputFiles(recoveryFiles);
  await page.getByRole('button', { name: 'Upload and attach 3 files', exact: true }).click();
  try {
    await wait(() => Boolean(committed), 'second upload committed before response loss');
    assert.equal(await page.locator('.composer-materials li').count(), 1);
    assert.equal((await files()).length, physicalBefore + 2);
    await peer.getByText('Unfinished attachment: Recovery Two.txt. Reselect this exact file to resume without creating another copy.', { exact: false }).waitFor();
    let peerWrites = 0;
    await peer.route(recoveryPattern, route => {
      if (route.request().method() === 'POST') peerWrites++;
      return route.continue();
    });
    await peer.getByRole('button', { name: 'Abandon recovery (keep any saved file)', exact: true }).click();
    await peer.getByRole('alert').getByText('Files are still being attached to this draft.', { exact: true }).waitFor();
    await peer.getByLabel('Choose a file', { exact: true }).setInputFiles(recoveryFiles[1]);
    await peer.getByRole('button', { name: 'Resume attachment', exact: true }).click();
    await peer.getByRole('alert').getByText('Files are still being attached to this draft.', { exact: true }).waitFor();
    assert.equal(peerWrites, 0, 'Neither abandoning nor reselecting can supersede the active native receipt');
    await peer.unroute(recoveryPattern);
  } finally { releaseLostResponse(); }
  await page.getByRole('alert').getByText('The attachment could not be confirmed. Open Materials to resume the original file or inspect the uploads folder.', { exact: true }).waitFor();
  await page.unroute(recoveryPattern, loseSecond);
  assert.equal(postIds.length, 2, 'Third file was not silently submitted');
  assert.equal(postIds[1], committed.id);
  assert.equal((await fetch(base + '/api/pages/' + recoveryId).then(r => r.json())).messages.length, messagesBefore);
  await peer.close();
  await close();
  await composer.fill(recoveryText + ' Keep this edit.');
  await stop(server);
  server = start(); await ready();
  await page.reload();
  await wait(async () => await page.locator('.composer-materials li').count() === 1, 'first confirmed source restored');
  assert.equal(await composer.inputValue(), recoveryText + ' Keep this edit.');
  // Resume in a fresh browser tab, not the originating JS context.
  const retryTab = await context.newPage();
  retryTab.on('pageerror', error => errors.push(error.message));
  await retryTab.goto(recoveryUrl);
  await retryTab.getByRole('button', { name: 'Materials', exact: true }).click();
  const retryIds = [];
  await retryTab.route(recoveryPattern, async route => {
    if (route.request().method() !== 'POST') return route.continue();
    retryIds.push(route.request().headers()['x-per-pulse-upload-id']);
    const actual = await route.fetch();
    const receipt = await actual.json();
    assert.equal(receipt.repeated, true);
    assert.deepEqual(receipt.material, committed);
    return route.fulfill({ response: actual });
  });
  for (const wrong of [{ ...recoveryFiles[1], buffer: Buffer.from('Wrong bytes\n') }, { ...recoveryFiles[1], name: 'Wrong name.txt' }]) {
    await retryTab.getByLabel('Choose a file', { exact: true }).setInputFiles(wrong);
    await retryTab.getByRole('button', { name: 'Resume attachment', exact: true }).click();
    await retryTab.getByRole('alert').getByText('Reselect the original unfinished file in Materials, or abandon its recovery before uploading a different file.', { exact: true }).waitFor();
    assert.equal(retryIds.length, 0, 'Wrong selection must not reach the native upload API');
  }
  await retryTab.getByLabel('Choose a file', { exact: true }).setInputFiles(recoveryFiles[1]);
  await retryTab.getByRole('button', { name: 'Resume attachment', exact: true }).click();
  await wait(async () => await retryTab.locator('.composer-materials li').count() === 2, 'original receipt attached after reload');
  await retryTab.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
  await retryTab.unroute(recoveryPattern);
  assert.deepEqual(retryIds, [committed.id]);
  assert.equal((await files()).length, physicalBefore + 2);
  await retryTab.close();
  await page.reload();
  await wait(async () => await page.locator('.composer-materials li').count() === 2, 'recovered source visible in original Work');
  await open();
  await page.getByLabel('Choose a file', { exact: true }).setInputFiles(recoveryFiles[2]);
  await page.getByRole('button', { name: 'Upload file', exact: true }).click();
  await page.getByRole('button', { name: 'Add to draft', exact: true }).click();
  // Add to draft settles only after the native reference request and draft save.
  // Observe completion rather than sampling React immediately after the click.
  await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
  await wait(async () => await page.locator('.composer-materials li').count() === 3, 'third source attached after native reference');
  assert.equal(await page.locator('.composer-materials li').count(), 3);
  assert.equal(await composer.inputValue(), recoveryText + ' Keep this edit.');
  assert.equal((await files()).length, physicalBefore + 3);
  const receipts = (await fetch(base + '/api/pages/' + recoveryId + '/materials').then(r => r.json())).materials;
  assert.equal(receipts.length, 3);
  for (const item of recoveryFiles) {
    const receipt = receipts.find(x => x.name === item.name);
    assert.equal(receipt.sha256, createHash('sha256').update(item.buffer).digest('hex'));
    assert.deepEqual(await readFile(join(directory, 'workspace', receipt.path)), item.buffer);
  }
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  const sentMessages = async () => (await fetch(base + '/api/pages/' + recoveryId).then(r => r.json())).messages.filter(m => m.content.includes(recoveryText));
  await wait(async () => (await sentMessages()).length === 1, 'single explicit send after recovery');
  const sentRecovery = (await sentMessages())[0];
  assert.equal(sentRecovery.materials.length, 3);
  assert.ok(sentRecovery.materials.some(x => x.id === committed.id));
  await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Home', exact: true }).click();
  const laterId = await create('Read the recovered source');
  await composer.fill('Read the original recovered source.');
  await open();
  await page.locator('.material-list').getByRole('button', { name: 'uploads/', exact: true }).click();
  await page.locator('.material-list button').filter({ hasText: committed.path.split('/').at(-1) }).click();
  await page.getByRole('button', { name: 'Add to draft', exact: true }).click();
  // The reference request and durable draft update are asynchronous.
  await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
  await wait(async () => await page.locator('.composer-materials li').count() === 1, 'later Work recovered source attached');
  const laterReceipts = (await fetch(base + '/api/pages/' + laterId + '/materials').then(r => r.json())).materials;
  assert.equal(laterReceipts.length, 1);
  const [laterMaterial] = laterReceipts;
  assert.equal(laterMaterial.originPageId, recoveryId);
  assert.equal(laterMaterial.originMaterialId, committed.id);
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  await wait(async () => (await fetch(base + '/api/pages/' + laterId).then(r => r.json())).messages.some(m => m.materials?.some(x => x.id === laterMaterial.id)), 'later Work source message');
  await page.getByRole('button', { name: recoveryFiles[1].name, exact: true }).click();
  await page.getByText('Original upload: Recover the original batch', { exact: true }).waitFor();
  const recoveredDownload = page.waitForEvent('download');
  await page.getByRole('dialog', { name: 'Source files', exact: true }).getByRole('button', { name: 'Download original', exact: true }).click();
  assert.deepEqual(await readFile(await (await recoveredDownload).path()), recoveryFiles[1].buffer);
  assert.equal((await files()).length, physicalBefore + 3);
  checks.push('Two tabs: committed response loss, locked abandonment, explicit same-ID restart recovery, one Send, later original-source download');

  await close();
  // Exercise both direct composer entry points, not a picker-only retry.
  // Browser events are synthetic; the upload, receipt, disk, draft, restart,
  // message and later source download are the actual native product path.
  const directSources = [
    { kind: 'paste', name: 'Recover clipboard note.txt', body: 'Original clipboard file.\n' },
    { kind: 'drop', name: 'Recover dropped note.txt', body: 'Original dropped file.\n' },
  ];
  const dispatchSource = (targetPage, kind, name, body) => targetPage.evaluate(({ kind, name, body }) => {
    const transfer = new DataTransfer();
    transfer.items.add(new File([body], name, { type: 'text/plain' }));
    const input = document.querySelector('.composer textarea');
    const options = { bubbles: true, cancelable: true };
    const event = kind === 'paste'
      ? new ClipboardEvent('paste', { ...options, clipboardData: transfer })
      : new DragEvent('drop', { ...options, dataTransfer: transfer });
    if (input.dispatchEvent(event)) throw new Error('The composer must consume the file event');
  }, { kind, name, body });
  for (const source of directSources) {
    await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Home', exact: true }).click();
    const title = 'Recover direct ' + source.kind;
    const id = await create(title);
    const url = page.url();
    const instruction = 'Keep the original ' + source.kind + ' file.';
    await composer.fill(instruction);
    const originalPhysical = (await files()).length;
    const beforeMessages = (await fetch(base + '/api/pages/' + id).then(r => r.json())).messages.length;
    const pattern = '**/api/pages/' + id + '/materials?*';
    const uploadIds = [];
    let receipt;
    const lose = async route => {
      if (route.request().method() !== 'POST') return route.continue();
      uploadIds.push(route.request().headers()['x-per-pulse-upload-id']);
      const actual = await route.fetch();
      assert.equal(actual.status(), 201);
      receipt = (await actual.json()).material;
      await route.abort('failed');
    };
    await page.route(pattern, lose);
    await dispatchSource(page, source.kind, source.name, source.body);
    await page.getByRole('status').getByText(
      'The attachment could not be confirmed. Open Materials to resume the original file or inspect the uploads folder.',
      { exact: true },
    ).waitFor();
    await page.unroute(pattern, lose);
    assert.ok(receipt, 'Native upload must commit before losing the browser response');
    assert.deepEqual(uploadIds, [receipt.id]);
    assert.equal((await files()).length, originalPhysical + 1);
    assert.equal(await page.locator('.composer-materials li').count(), 0);
    assert.equal((await fetch(base + '/api/pages/' + id).then(r => r.json())).messages.length, beforeMessages);
    await composer.fill(instruction + ' Keep my edit.');
    await stop(server);
    server = start(); await ready();
    // Reopen the original Work in a separate tab with no in-memory upload ID.
    const resumed = await context.newPage();
    resumed.on('pageerror', error => errors.push(error.message));
    try {
      await resumed.goto(url);
      const input = resumed.locator('.composer textarea');
      await wait(async () => await input.count() === 1 && await input.inputValue() === instruction + ' Keep my edit.',
        'direct recovery draft restored');
      const repeatedIds = [];
      const retry = async route => {
        if (route.request().method() !== 'POST') return route.continue();
        repeatedIds.push(route.request().headers()['x-per-pulse-upload-id']);
        const actual = await route.fetch();
        const payload = await actual.json();
        assert.equal(payload.repeated, true);
        assert.deepEqual(payload.material, receipt);
        return route.fulfill({ response: actual });
      };
      await resumed.route(pattern, retry);
      await dispatchSource(resumed, source.kind, source.name, source.body + 'wrong bytes');
      await resumed.getByRole('status').getByText(
        'Reselect the original unfinished file in Materials, or abandon its recovery before uploading a different file.',
        { exact: true },
      ).waitFor();
      assert.deepEqual(repeatedIds, [], 'A mismatched direct selection must not upload');
      await dispatchSource(resumed, source.kind, source.name, source.body);
      await wait(async () => await resumed.locator('.composer-materials li').count() === 1,
        'same direct source attached after restart');
      assert.deepEqual(repeatedIds, [receipt.id]);
      assert.equal((await files()).length, originalPhysical + 1);
      assert.equal(await input.inputValue(), instruction + ' Keep my edit.');
      assert.equal(receipt.sha256, createHash('sha256').update(source.body).digest('hex'));
      assert.equal(await readFile(join(directory, 'workspace', receipt.path), 'utf8'), source.body);
      await resumed.unroute(pattern, retry);
      await resumed.getByRole('button', { name: 'Send message', exact: true }).click();
      const messages = async () => (await fetch(base + '/api/pages/' + id).then(r => r.json())).messages.filter(m =>
        m.role === 'user' && m.content.includes(instruction));
      await wait(async () => (await messages()).length === 1, 'explicit direct-source Send');
      const [sent] = await messages();
      assert.equal(sent.materials.length, 1);
      assert.equal(sent.materials[0].id, receipt.id);
      assert.ok(sent.content.includes('Keep my edit.'));
    } finally { await resumed.close(); }
    await page.reload();
    await page.getByRole('heading', { name: title, exact: true }).waitFor();
    await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Home', exact: true }).click();
    const later = await create('Read direct ' + source.kind);
    await composer.fill('Read the original direct source.');
    await open();
    await page.locator('.material-list').getByRole('button', { name: 'uploads/', exact: true }).click();
    await page.locator('.material-list button').filter({ hasText: receipt.path.split('/').at(-1) }).click();
    await page.getByRole('button', { name: 'Add to draft', exact: true }).click();
    await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
    const [linked] = (await fetch(base + '/api/pages/' + later + '/materials').then(r => r.json())).materials;
    assert.equal(linked.originPageId, id);
    assert.equal(linked.originMaterialId, receipt.id);
    await page.getByRole('button', { name: 'Send message', exact: true }).click();
    await wait(async () => (await fetch(base + '/api/pages/' + later).then(r => r.json())).messages.some(m =>
      m.materials?.some(x => x.id === linked.id)), 'later direct-source input');
    await page.getByRole('button', { name: source.name, exact: true }).click();
    await page.getByText('Original upload: ' + title, { exact: true }).waitFor();
    const download = page.waitForEvent('download');
    await page.getByRole('dialog', { name: 'Source files', exact: true }).getByRole('button', { name: 'Download original', exact: true }).click();
    assert.equal(await readFile(await (await download).path(), 'utf8'), source.body);
    assert.equal((await files()).length, originalPhysical + 1);
    await close();
    checks.push('Direct ' + source.kind + ': committed response lost, wrong bytes refused, exact ID resumed in new tab after restart, one Send and original download');
  }


  // A user can recover an interrupted direct upload from the library rather
  // than reselecting local bytes. Exercise both durable failure boundaries.
  for (const failure of ['response loss', 'receipt insertion']) {
    await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Home', exact: true }).click();
    const title = 'Recover from library ' + failure;
    const id = await create(title);
    const first = { name: 'Library recovery ' + failure + '.txt', body: 'Original library source.\n' };
    const next = { name: 'Next source ' + failure + '.txt', body: 'A different later source.\n' };
    const instruction = 'Use both original sources after ' + failure + '.';
    await composer.fill(instruction);
    const before = await files();
    const pattern = '**/api/pages/' + id + '/materials?*';
    let originalId;
    const sql = statement => {
      const child = spawnSync(process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'),
        ['-c', 'import sqlite3, sys; db = sqlite3.connect(sys.argv[1]); db.executescript(sys.argv[2]); db.close()',
          join(directory, 'world.db'), statement], { encoding: 'utf8' });
      assert.equal(child.status, 0, child.stderr);
    };
    if (failure === 'receipt insertion') {
      sql("CREATE TRIGGER test_joint_interrupt BEFORE INSERT ON per_pulse_materials BEGIN SELECT RAISE(ABORT, 'test receipt interruption'); END;");
    }
    const interrupt = async route => {
      if (route.request().method() !== 'POST') return route.continue();
      originalId = route.request().headers()['x-per-pulse-upload-id'];
      const actual = await route.fetch();
      assert.equal(actual.status(), failure === 'response loss' ? 201 : 503);
      if (failure === 'response loss') return route.abort('failed');
      return route.fulfill({ response: actual });
    };
    try {
      await page.route(pattern, interrupt);
      await dispatchSource(page, 'paste', first.name, first.body);
      await page.getByRole('status').getByText(
        'The attachment could not be confirmed. Open Materials to resume the original file or inspect the uploads folder.',
        { exact: true },
      ).waitFor();
    } finally {
      await page.unroute(pattern, interrupt);
      if (failure === 'receipt insertion') sql('DROP TRIGGER test_joint_interrupt;');
    }
    assert.match(originalId, /^[a-f0-9]{32}$/);
    const published = (await files()).filter(name => !before.includes(name));
    assert.equal(published.length, 1);
    const beforeReceipts = (await fetch(base + '/api/pages/' + id + '/materials').then(r => r.json())).materials;
    assert.equal(beforeReceipts.length, failure === 'response loss' ? 1 : 0);
    await composer.fill(instruction + ' Keep my edit.');
    await stop(server);
    server = start(); await ready();
    await page.reload();
    await wait(async () => await composer.count() === 1 && await composer.inputValue() === instruction + ' Keep my edit.',
      'library recovery draft restored');

    // Before the original receipt exists, a different Work may use the
    // published bytes, but it cannot claim the unconfirmed upload as origin.
    let earlyWorkId, earlyReceipt;
    if (failure === 'receipt insertion') {
      assert.ok(!published[0].includes(originalId), 'The filename must not expose the upload ID');
      await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Home', exact: true }).click();
      earlyWorkId = await create('Use the source before confirmation');
      await open();
      await page.locator('.material-list').getByRole('button', { name: 'uploads/', exact: true }).click();
      await page.locator('.material-list button').filter({ hasText: published[0] }).click();
      await page.getByRole('button', { name: 'Add to draft', exact: true }).click();
      await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
      await wait(async () => await page.locator('.composer-materials li').count() === 1, 'unconfirmed source attached');
      const earlyList = (await fetch(base + '/api/pages/' + earlyWorkId + '/materials').then(r => r.json())).materials;
      assert.equal(earlyList.length, 1);
      [earlyReceipt] = earlyList;
      assert.notEqual(earlyReceipt.id, originalId);
      assert.equal(earlyReceipt.sha256, createHash('sha256').update(first.body).digest('hex'));
      assert.ok(!earlyReceipt.originPageId && !earlyReceipt.originMaterialId);
      assert.equal((await fetch(base + '/api/pages/' + id + '/materials').then(r => r.json())).materials.length, 0);
      await composer.fill('Use the available file before confirmation.');
      await page.getByRole('button', { name: 'Send message', exact: true }).click();
      await wait(async () => (await fetch(base + '/api/pages/' + earlyWorkId).then(r => r.json())).messages.some(m =>
        m.materials?.some(x => x.id === earlyReceipt.id)), 'early plain source reaches Work');
      assert.equal((await files()).length, before.length + 1);
      await page.getByLabel('Workspace navigation').getByRole('link', { name: title, exact: true }).click();
      await wait(async () => await composer.count() === 1 && await composer.inputValue() === instruction + ' Keep my edit.',
        'original pending draft survives the visit to another Work');
    }
    const uploadIds = [];
    const countUploads = route => {
      if (route.request().method() === 'POST') uploadIds.push(route.request().headers()['x-per-pulse-upload-id']);
      return route.continue();
    };
    await page.route(pattern, countUploads);
    await open();
    await page.getByText('Unfinished attachment: ' + first.name, { exact: false }).waitFor();
    await page.locator('.material-list').getByRole('button', { name: 'uploads/', exact: true }).click();
    await page.locator('.material-list button').filter({ hasText: published[0] }).click();
    await page.getByRole('button', { name: 'Add to draft', exact: true }).click();
    await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
    await wait(async () => await page.locator('.composer-materials li').count() === 1, 'original library receipt attached');
    assert.deepEqual(uploadIds, [], 'Library recovery must not replay an upload');
    const [original] = (await fetch(base + '/api/pages/' + id + '/materials').then(r => r.json())).materials;
    assert.equal(original.id, originalId);
    assert.equal(original.source, 'user_upload');
    assert.equal(original.path, 'uploads/' + published[0]);
    assert.equal(original.sha256, createHash('sha256').update(first.body).digest('hex'));
    assert.equal(await readFile(join(directory, 'workspace', original.path), 'utf8'), first.body);
    // Reopen the same Work after a browser reload: pending identity must not
    // survive a successfully saved native receipt.
    await page.reload();
    await wait(async () => await page.locator('.composer-materials li').count() === 1, 'library receipt draft persisted');
    await dispatchSource(page, 'drop', next.name, next.body);
    await wait(async () => await page.locator('.composer-materials li').count() === 2, 'different source attaches without abandonment');
    assert.equal(uploadIds.length, 1);
    assert.notEqual(uploadIds[0], originalId);
    assert.equal((await files()).length, before.length + 2);
    assert.equal(await composer.inputValue(), instruction + ' Keep my edit.');
    await page.unroute(pattern, countUploads);
    const receipts = (await fetch(base + '/api/pages/' + id + '/materials').then(r => r.json())).materials;
    assert.equal(receipts.length, 2);
    const second = receipts.find(x => x.id === uploadIds[0]);
    assert.equal(second.sha256, createHash('sha256').update(next.body).digest('hex'));
    await page.getByRole('button', { name: 'Send message', exact: true }).click();
    const messages = async () => (await fetch(base + '/api/pages/' + id).then(r => r.json())).messages.filter(m =>
      m.role === 'user' && m.content.includes(instruction));
    await wait(async () => (await messages()).length === 1, 'one explicit library recovery Send');
    assert.deepEqual((await messages())[0].materials.map(x => x.id).sort(), [original.id, second.id].sort());
    await stop(server);
    server = start(); await ready();
    await page.reload();
    await page.getByRole('heading', { name: title, exact: true }).waitFor();
    assert.equal((await messages()).length, 1);
    if (earlyWorkId) {
      // Explicit reselection acquires the now-verified origin without
      // rewriting the earlier receipt or the historical message.
      await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Use the source before confirmation', exact: true }).click();
      await open();
      await page.locator('.material-list').getByRole('button', { name: 'uploads/', exact: true }).click();
      await page.locator('.material-list button').filter({ hasText: published[0] }).click();
      await page.getByRole('button', { name: 'Add to draft', exact: true }).click();
      await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
      await wait(async () => await page.locator('.composer-materials li').count() === 1, 'verified source attached on explicit reselection');
      const revised = (await fetch(base + '/api/pages/' + earlyWorkId + '/materials').then(r => r.json())).materials;
      assert.equal(revised.length, 2);
      const sourced = revised.find(item => item.originMaterialId === originalId);
      assert.ok(sourced);
      assert.equal(sourced.originPageId, id);
      assert.equal(sourced.sha256, earlyReceipt.sha256);
      assert.notEqual(sourced.id, earlyReceipt.id);
      assert.deepEqual(revised.find(item => item.id === earlyReceipt.id), earlyReceipt);
      await composer.fill('Use the now-confirmed original.');
      await page.getByRole('button', { name: 'Send message', exact: true }).click();
      const readHistory = async () => (await fetch(base + '/api/pages/' + earlyWorkId).then(r => r.json())).messages;
      await wait(async () => (await readHistory()).some(m => m.materials?.some(x => x.id === sourced.id)), 'verified source reaches same Work');
      await stop(server);
      server = start(); await ready();
      await page.reload();
      await page.getByRole('heading', { name: 'Use the source before confirmation', exact: true }).waitFor();
      const history = await readHistory();
      assert.deepEqual(history.find(m => m.materials?.some(x => x.id === earlyReceipt.id)).materials, [earlyReceipt]);
      assert.deepEqual(history.find(m => m.materials?.some(x => x.id === sourced.id)).materials, [sourced]);
      await page.getByRole('button', { name: first.name, exact: true }).click();
      await page.getByText('Original upload: ' + title, { exact: true }).waitFor();
      const download = page.waitForEvent('download');
      await page.getByRole('dialog', { name: 'Source files', exact: true }).getByRole('button', { name: 'Download original', exact: true }).click();
      assert.equal(await readFile(await (await download).path(), 'utf8'), first.body);
      await close();
      assert.equal((await files()).length, before.length + 2);
      checks.push('An early receiving Work explicitly reselects the confirmed source; both receipts survive restart and original download without another upload');
    }
    await page.getByLabel('Workspace navigation').getByRole('link', { name: 'Home', exact: true }).click();
    const later = await create('Use both after ' + failure);
    await composer.fill('Use both verified originals.');
    for (const source of [original, second]) {
      await open();
      await page.locator('.material-list').getByRole('button', { name: 'uploads/', exact: true }).click();
      await page.locator('.material-list button').filter({ hasText: source.path.split('/').at(-1) }).click();
      await page.getByRole('button', { name: 'Add to draft', exact: true }).click();
      await page.getByRole('dialog', { name: 'Materials', exact: true }).waitFor({ state: 'detached' });
    }
    const linked = (await fetch(base + '/api/pages/' + later + '/materials').then(r => r.json())).materials;
    assert.equal(linked.length, 2);
    for (const source of [original, second]) {
      const item = linked.find(x => x.originMaterialId === source.id);
      assert.equal(item.originPageId, id);
      assert.equal(item.sha256, source.sha256);
    }
    await page.getByRole('button', { name: 'Send message', exact: true }).click();
    await wait(async () => (await fetch(base + '/api/pages/' + later).then(r => r.json())).messages.some(m =>
      m.role === 'user' && m.materials?.length === 2), 'later Work uses both sources');
    for (const source of [first, next]) {
      await page.getByRole('button', { name: source.name, exact: true }).click();
      await page.getByText('Original upload: ' + title, { exact: true }).waitFor();
      const download = page.waitForEvent('download');
      await page.getByRole('dialog', { name: 'Source files', exact: true }).getByRole('button', { name: 'Download original', exact: true }).click();
      assert.equal(await readFile(await (await download).path(), 'utf8'), source.body);
      await close();
    }
    assert.equal((await files()).length, before.length + 2);
    checks.push('Library recovery after ' + failure + ': exact native receipt, next distinct upload, one Send, restart and both later original downloads');
  }

  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ ok: true, checks, browserErrors: errors, provider: 'disconnected', source: 'synthetic authored material' }, null, 2));
} catch (error) {
  console.error(serverLog.slice(-7000));
  throw error;
} finally {
  if (browser) await browser.close();
  await stop(server);
  await rm(directory, { recursive: true, force: true });
}
