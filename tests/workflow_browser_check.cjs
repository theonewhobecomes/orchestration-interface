// Explicit live qualification; generated artifacts remain in private test state.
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
        composerBottom: document.querySelector('#chat-form').getBoundingClientRect().bottom,
        height: innerHeight,
      }));
      assert.equal(measure.overflow, false);
      assert.ok(measure.composerBottom <= measure.height);
      await page.screenshot({path: path.join(output, `chat-${viewport.width}.png`)});
      await page.locator('#try-run').click();
      await page.locator('[name=max_agents]').fill('2');
      await page.screenshot({path: path.join(output, `prepare-${viewport.width}.png`)});
      const prepared = page.waitForResponse(r => r.url().endsWith('/api/runs/assess') && r.request().method() === 'POST');
      await page.locator('#run-assess').click();
      const response = await prepared;
      assert.equal(response.status(), 201, await response.text());
      const proposal = await response.json();
      assert.equal(proposal.max_agents, 2);
      assert.equal(proposal.selected_concurrency, 2);
      assert.ok(proposal.estimate.low > 0);
      assert.ok(proposal.estimate.high >= proposal.estimate.low);
      await page.locator('#run-start').waitFor({state: 'visible'});
      await page.screenshot({path: path.join(output, `proposal-${viewport.width}.png`)});
      const state = await (await page.request.get(url + '/api/state')).json();
      assert.equal(state.workflow.active, null);
      assert.equal(state.workflow.runs.length, 0);
      results.push({viewport, layout: 'passed', proposal_id: proposal.id});
      if (viewport.width === 1440) await page.locator('#run-close').click();
    }
    if (process.env.OI_LIVE_WORKFLOW_TEST === '1') {
      const started = page.waitForResponse(r => r.url().endsWith('/api/runs/start') && r.request().method() === 'POST');
      await page.locator('#run-start').click();
      const response = await started;
      assert.equal(response.status(), 202, await response.text());
      const run = await response.json();
      const terminal = new Set(['completed', 'escalated', 'stopped', 'timed_out', 'failed', 'uncertain']);
      let final, lastPhase = '', captured = false, peak = 0;
      const end = Date.now() + 240000;
      while (Date.now() < end) {
        const state = await (await page.request.get(url + '/api/state')).json();
        final = state.workflow.runs.find(r => r.id === run.id);
        if (!final) throw new Error('Run disappeared');
        const active = final.agents.filter(a => ['starting', 'running'].includes(a.status)).length;
        peak = Math.max(peak, active);
        assert.ok(active <= final.max_agents);
        if (final.phase !== lastPhase) {
          console.log(JSON.stringify({phase: final.phase, active, sessions: final.agents.length}));
          lastPhase = final.phase;
        }
        if (!captured && active > 0) {
          await page.waitForSelector('#run-region .run-card');
          await page.screenshot({path: path.join(output, 'active-mobile.png')});
          captured = true;
        }
        if (terminal.has(final.status)) {
          fs.writeFileSync(path.join(output, 'live-run.json'), JSON.stringify({run: final, lessons: state.workflow.lessons}, null, 2));
          assert.equal(final.status, 'completed', final.error || final.summary);
          assert.equal(final.artifacts.length, 3);
          assert.ok(state.workflow.lessons.some(l => l.run_id === run.id));
          break;
        }
        await new Promise(resolve => setTimeout(resolve, 500));
      }
      assert.equal(final.status, 'completed', 'Workflow did not complete within qualification timeout');
      for (const artifact of final.artifacts) {
        const response = await page.request.get(`${url}/api/artifacts?run_id=${encodeURIComponent(run.id)}&name=${encodeURIComponent(artifact.name)}`);
        assert.equal(response.status(), 200);
        assert.match(response.headers()['content-disposition'], /^attachment;/);
        assert.equal((await response.body()).length, artifact.size);
      }
      await page.waitForFunction(() => document.querySelector('#run-region').textContent.includes('Ready to inspect'));
      await page.screenshot({path: path.join(output, 'finished-mobile.png')});
      await page.setViewportSize({width: 1440, height: 810});
      await page.screenshot({path: path.join(output, 'finished-desktop.png')});
      results.push({run_id: final.id, status: final.status, peak_active: peak, roles: final.agents.map(a => a.role), artifacts: final.artifacts});
    }
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(output, 'results.json'), JSON.stringify({passed: true, results}, null, 2));
    console.log(JSON.stringify({passed: true, results}));
  } catch (error) {
    await page.screenshot({path: path.join(output, 'failure.png')});
    throw error;
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
