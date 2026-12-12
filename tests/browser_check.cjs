// Optional browser qualification. Install Playwright outside the source tree.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.OI_PLAYWRIGHT_PATH || 'playwright');

(async () => {
  const url = process.env.OI_TEST_URL;
  const output = process.env.OI_TEST_ARTIFACT_DIR;
  if (!url || !output) throw new Error('Set OI_TEST_URL and OI_TEST_ARTIFACT_DIR');
  fs.mkdirSync(output, {recursive: true, mode: 0o700});
  const browser = await chromium.launch({executablePath: process.env.OI_CHROMIUM || '/usr/bin/chromium', headless: true});
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const results = [];
  async function waitState(predicate, timeout = 60000) {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      const response = await page.request.get(url + '/api/state');
      const state = await response.json();
      if (predicate(state)) return state;
      await new Promise(resolve => setTimeout(resolve, 200));
    }
    throw new Error('Timed out waiting for controller state');
  }
  try {
    for (const viewport of [{width: 1440, height: 810}, {width: 405, height: 720}]) {
      await page.setViewportSize(viewport);
      await page.goto(url);
      await page.waitForSelector('#teams .agent-tile', {state: 'attached'});
      await page.waitForFunction(() => !document.querySelector('#projects-toggle').hidden);
      if (await page.locator('#assembly-dialog').isVisible()) await page.locator('#assembly-close').click();
      const board = await (await page.request.get(url + '/api/fleet-board')).json();
      assert.ok(board.agents.length > 0);
      assert.equal(await page.locator('#teams .agent-tile').count(), board.agents.length);
      const measure = await page.evaluate(() => ({
        overflow: document.documentElement.scrollWidth > innerWidth,
        composer: document.querySelector('#chat-form').getBoundingClientRect().toJSON(),
        height: innerHeight,
      }));
      assert.equal(measure.overflow, false);
      assert.ok(measure.composer.bottom <= measure.height);
      await page.screenshot({path: path.join(output, `layout-${viewport.width}x${viewport.height}.png`)});
      if (!await page.locator('#fleet-panel').isVisible()) await page.getByRole('button', {name: 'Fleet', exact: true}).click();
      assert.equal(await page.locator('#fleet-panel').isVisible(), true);
      const tile = page.locator('#teams .agent-tile').first();
      await tile.focus();
      await page.keyboard.press('Enter');
      assert.equal(await page.locator('#agent-card').isVisible(), true);
      assert.equal(await page.locator('#agent-card-name').innerText(), board.agents[0].name);
      assert.equal(await tile.getAttribute('title'), board.agents[0].name);
      await page.locator('#agent-card-close').click();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      await page.screenshot({path: path.join(output, `fleet-${viewport.width}x${viewport.height}.png`)});
      await page.locator('#fleet-close').click();
      results.push({viewport, horizontalOverflow: false, composerVisible: true});
    }
    await page.locator('#fleet-toggle').click();
    await page.locator('#fleet-orders > .view-link').click();
    await page.locator('#new-order').click();
    await page.locator('[name=objective]').fill('Browser qualification only: check the work-order lifecycle');
    await page.locator('[name=scope]').fill('This test state directory only; no agents or file changes');
    await page.locator('[name=acceptance]').fill('Order can be queued and cancelled with durable events');
    await page.locator('#order-submit').click();
    await page.waitForFunction(() => !document.querySelector('#order-dialog').open);
    await page.getByRole('button', {name: 'Cancel order', exact: true}).first().click();
    await page.waitForFunction(() => document.querySelector('#orders').textContent.includes('cancelled'));
    await page.locator('#fleet-orders dialog[open] .panel-heading button').click();
    await page.locator('#fleet-close').click();
    if (process.env.OI_LIVE_CODEX_TEST === '1') {
      await Promise.all([page.waitForResponse(r => r.url().endsWith('/api/connect') && r.request().method() === 'POST'), page.locator('#connect').click()]);
      let state = await waitState(s => ['ready', 'error'].includes(s.director.status));
      assert.equal(state.director.status, 'ready', state.director.error);
      const previousMessages = state.messages.length;
      await page.locator('#prompt').fill('Connection qualification only. Reply with exactly OI_READY. Do not use tools.');
      await Promise.all([page.waitForResponse(r => r.url().endsWith('/api/chat') && r.request().method() === 'POST'), page.locator('#send').click()]);
      state = await waitState(s => s.director.status === 'error' || (s.director.status === 'ready' && s.messages.length > previousMessages), 180000);
      assert.equal(state.director.status, 'ready', state.director.error);
      assert.ok(state.messages.some(m => m.role === 'assistant' && m.text.trim() === 'OI_READY'));
      results.push({liveCodexReply: 'OI_READY', directorSubagents: state.director.subagents, teamDispatch: state.capabilities.team_dispatch});
      await page.screenshot({path: path.join(output, 'live-codex-reply.png')});
    }
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify({passed: true, results}, null, 2));
    console.log(JSON.stringify({passed: true, results}));
  } catch (error) {
    await page.screenshot({path: path.join(output, 'failure.png')});
    throw error;
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
