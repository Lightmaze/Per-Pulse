// Real local server and persistence. The only model is an explicit HTTP fixture.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { mkdtemp, rm, readFile, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const root = resolve(import.meta.dirname, '../..');
const directory = await mkdtemp(join(tmpdir(), 'per-pulse-direction-'));
const socket = createServer();
await new Promise(done => socket.listen(0, '127.0.0.1', done));
const port = socket.address().port;
await new Promise(done => socket.close(done));
const base = 'http://127.0.0.1:' + port;
const screenshots = process.env.PER_PULSE_QA_OUTPUT;
if (screenshots) await mkdir(screenshots, {recursive:true});
const sleep = ms => new Promise(done => setTimeout(done, ms));
let server, browser;
const errors = [];
const start = async () => {
  server = spawn(process.env.PER_PULSE_PYTHON || join(root, '.venv/bin/python'), [
    'tests/browser/direction_server.py', '--data-dir', directory, '--port', String(port),
  ], { cwd: root, stdio: 'inherit' });
  for (let i = 0; i < 180; i++) {
    try { if ((await fetch(base + '/api/bootstrap')).ok) return; } catch {}
    await sleep(100);
  }
  throw Error('Server did not start');
};
const stop = async () => {
  if (server?.exitCode === null && !server.signalCode) {
    server.kill('SIGTERM');
    await new Promise(done => server.once('exit', done));
  }
};
try {
  await start();
  browser = await chromium.launch({headless:true, executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE, args:['--no-sandbox']});
  const page = await browser.newPage({viewport:{width:1440,height:940},locale:'en-US'});
  page.setDefaultTimeout(10000);
  page.on('pageerror', e => errors.push(e.message));
  const shot = async name => {
    if (screenshots) await page.screenshot({path:join(screenshots, name + '.png')});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  };
  const button = (name, surface = page) => surface.getByRole('button', {name, exact:true});
  const send = async text => {
    const n = await page.locator('.message-assistant').count();
    await page.locator('.composer textarea').fill(text);
    await page.locator('.composer textarea').press('Enter');
    await page.locator('.message-assistant').nth(n).waitFor();
  };
  const home = async () => {
    await page.locator('.main-nav a').first().click();
    await page.locator('.message-user').first().waitFor();
  };
  const create = async (title, task) => {
    await button('Create a page').click();
    await page.getByLabel('Page name', {exact:true}).fill(title);
    await page.getByLabel('Where should we begin?', {exact:true}).fill(task);
    await button('Create page').click();
    await page.getByRole('heading', {level:1, name:title}).waitFor();
    await page.locator('.message-assistant').last().waitFor();
    await home();
  };
  await page.goto(base);
  await page.locator('.composer').waitFor();
  await page.locator('.first-step').waitFor();
  await shot('first');
  await button('Draft a short opening with me').click();
  assert.match(await page.locator('.composer textarea').inputValue(), /sound/);
  assert.equal(await page.locator('.message-user').count(), 0);
  await send('Can we turn the winter walk into a short field guide?');
  await create('The winter atlas', 'Write the opening.');
  await create('Sound sketches', 'Score the walk.');
  const text = 'Leave the train out. Begin on the ice.';
  await send(text);
  await page.locator('.message-user .set-direction').last().click();
  assert.equal(await page.locator('#direction-text').inputValue(), text);
  for (const name of ['The winter atlas', 'Sound sketches']) await page.getByLabel(name, {exact:true}).check();
  await button('Save direction').click();
  await page.locator('.desk .direction-statement').waitFor();
  await page.locator('.composer textarea').fill('A note to revisit later');
  await button('Change direction').click();
  await page.locator('#direction-text').fill('Start on the ice. Let the silence do the work.');
  await button('Save direction').click();
  await page.locator('.desk-heading').getByText('v2').waitFor();
  await stop();
  await start();
  await page.reload();
  await page.locator('.desk-heading').getByText('v2').waitFor();
  assert.equal(await page.locator('.composer textarea').inputValue(), 'A note to revisit later');
  for (const name of ['The winter atlas', 'Sound sketches']) {
    await page.locator('.linked-pages').getByText(name, {exact:true}).click();
    await page.getByRole('heading', {name, exact:true}).waitFor();
    await page.locator('.message-assistant').waitFor();
    assert.equal(await page.locator('.message-assistant').count(), 1);
    await send('Try another pass.');
    assert.match(await page.locator('.message-assistant').last().innerText(), /ice/);
    await home();
  }
  await page.locator('.revisions li').nth(1).waitFor();
  await shot('workspace');
  await button('Overview').click();
  await page.locator('.room-row').nth(2).waitFor();
  await shot('overview');
  await page.locator('.room-tools input').fill('atlas');
  assert.equal(await page.locator('.room-row').count(), 1);
  await button('Results').click();
  await page.locator('.result-sheet').nth(2).waitFor();
  await page.getByLabel('Use excerpt').nth(0).check();
  await page.getByLabel('Use excerpt').nth(1).check();
  await shot('shelf');
  await button('Add to Home draft').click();
  const assembled = await page.locator('.composer textarea').inputValue();
  assert.match(assembled, /^A note to revisit later/);
  assert.match(assembled, /Three soft footsteps/);
  assert.match(assembled, /hairline crack/);
  assert.doesNotMatch(assembled, /#message-/);
  await page.reload();
  await page.locator('.composer textarea').waitFor();
  assert.equal(await page.locator('.composer textarea').inputValue(), assembled);
  assert.equal(await page.locator('.message-user').count(), 2);
  await button('Compare results').first().click();
  const comparison = page.locator('.direction-compare');
  await comparison.getByText(/Three soft footsteps/).waitFor();
  assert.match(await comparison.innerText(), /hairline crack/);
  assert.match(await comparison.innerText(), /train pulls/);
  await shot('comparison');
  await comparison.getByRole('button', {name:/Open reply/}).last().click();
  await page.locator('.message-assistant[data-target]:focus').waitFor();
  await home();
  const download = page.waitForEvent('download');
  await page.locator('.brief-download').click();
  assert.match(await readFile(await (await download).path(), 'utf8'), /#message-/);
  await page.setViewportSize({width:390,height:844});
  await button('Results').click();
  await page.locator('.result-sheet').nth(2).waitFor();
  const sound = page.locator('.result-sheet').filter({hasText:'Three soft footsteps'});
  assert.equal(await page.locator('.gather').count(), 0);
  await sound.getByLabel('Use excerpt').check();
  await sound.getByText(/Open reply/).click();
  await page.locator('.message-assistant[data-target]:focus').waitFor();
  await page.goBack();
  await page.locator('.result-sheet').nth(2).waitFor();
  assert.equal(await sound.getByLabel('Use excerpt').isChecked(), true);
  await button('Chat').click();
  await page.locator('.compact-direction').click();
  await page.locator('.desk-sheet .revisions li').nth(1).waitFor();
  await shot('phone-direction');
  await button('Use this version', page.locator('.desk-sheet')).click();
  assert.equal(await page.locator('#direction-text').inputValue(), text);
  await button('Save direction').click();
  await page.locator('.compact-direction').getByText(/v3/).waitFor();
  await page.locator('.compact-direction').click();
  await page.locator('.desk-sheet .revisions li').first().getByText(/Original message/).click();
  await page.locator('.message-user[data-target]:focus').waitFor();
  assert.match(await page.locator('.message-user[data-target]:focus').innerText(), /train out/);
  await page.evaluate(() => localStorage.setItem('per-pulse.ui.language.v1','zh-CN'));
  await page.goto(base);
  await page.locator('.compact-direction').getByText(/当前方向/).waitFor();
  await page.locator('.workspace-main').evaluate(el => el.scrollTop = 0);
  await shot('phone-home');
  await button('总览').click();
  await shot('phone-overview');
  await button('成果').click();
  await page.locator('.result-sheet').nth(2).waitFor();
  await shot('phone-results');
  await button('对话').click();
  await page.locator('.composer textarea').press('Enter');
  const sources = page.locator('.message-user').nth(2).locator('a[href*="#message-"]');
  await sources.nth(1).waitFor();
  await page.reload();
  await sources.filter({hasText:'Sound sketches'}).click();
  await page.locator('.message-assistant[data-target]:focus').waitFor();
  assert.match(await page.locator('.message-assistant[data-target]:focus').innerText(), /Three soft footsteps/);
  assert.deepEqual(errors, []);
  console.log('PASS · 2 Works · restart · compare · gather · read and return · download · restore v3 · 390px zh-CN · post and reopen exact sources');
} finally {
  await browser?.close();
  await stop();
  await rm(directory,{recursive:true,force:true});
}
