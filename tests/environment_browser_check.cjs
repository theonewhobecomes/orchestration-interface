// Disposable local environments only. No model, hosted write or existing service.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require(process.env.OI_PLAYWRIGHT_PATH || 'playwright');

(async () => {
  const out = process.env.OI_TEST_ARTIFACT_DIR;
  if (!out) throw Error('Set OI_TEST_ARTIFACT_DIR');
  fs.mkdirSync(out, {recursive: true, mode: 0o700});
  const base = fs.mkdtempSync(path.join(out, 'qa-'));
  const project = path.join(base, 'project'), state = path.join(base, 'state');
  fs.mkdirSync(project);
  const server = spawn('python3', ['-m', 'orchestration_interface', '--state-dir', state, 'serve', '--project', project, '--port', '0'], {stdio: ['ignore', 'pipe', 'inherit']});
  let browser, page, url;
  const noLive = process.env.OI_ENV_NO_LIVE === '1';
  const errors = [], mutations = [], checks = [];
  async function board() { return (await (await page.request.get(url + '/api/environments')).json()); }
  async function action(selector, endpoint) {
    const response = page.waitForResponse(r => r.url() === url + endpoint && r.request().method() === 'POST', {timeout: 180000});
    await page.locator(selector).click();
    const value = await response;
    assert.equal(value.status(), 200, await value.text());
    return await value.json();
  }
  async function ready(name) {
    const end = Date.now() + 180000;
    while (Date.now() < end) {
      const value = await board(), lane = value.lanes.find(row => row.name === name);
      if (lane?.url && ['running', 'ready'].includes(lane.status)) return value;
      if (lane?.error || value.last_error) throw Error(JSON.stringify({lane, error: value.last_error}));
      if (lane?.sha && ['stopped', 'failed', 'unhealthy', 'uncertain'].includes(lane.status)) throw Error(name + ' stopped or lost health before preview: ' + JSON.stringify(lane));
      await new Promise(resolve => setTimeout(resolve, 250));
    }
    throw Error(name + ' did not become ready');
  }
  try {
    const [line] = await once(server.stdout, 'data');
    url = String(line).match(/http:\/\/127\.0\.0\.1:\d+/)[0];
    browser = await chromium.launch({executablePath: process.env.OI_CHROMIUM || '/usr/bin/chromium', headless: true});
    page = await browser.newPage({viewport: {width: 1440, height: 900}});
    page.setDefaultTimeout(45000);
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => { if (request.url().startsWith(url + '/api/environments') && request.method() === 'POST') mutations.push({path: new URL(request.url()).pathname, payload: JSON.parse(request.postData())}); });
    await page.goto(url + '/#environments');
    await page.locator('#environments-dialog[open]').waitFor();
    await page.locator('.environment-lane').first().waitFor();
    assert.equal(await page.locator('#assembly-dialog').isVisible(), false, 'Environment deep link takes precedence on first use');
    assert.deepEqual(await page.locator('.environment-lane').evaluateAll(rows => rows.map(row => row.dataset.lane)), ['rapid-dev', 'rapid-test', 'stage', 'live']);
    const initial = await board();
    assert.equal(await page.locator('#environment-branch').inputValue(), initial.default_branch);
    assert.equal(mutations.length, 0, 'Opening must never start or approve work');
    await page.screenshot({path: path.join(out, 'initial-desktop.png')});

    await action('#environment-start-rapid-dev', '/api/environments/start');
    let current = await ready('rapid-dev');
    await page.locator('#environment-preview:not([hidden])').waitFor();
    await page.frameLocator('#environment-frame').locator('.app').waitFor();
    const dev = current.lanes.find(row => row.name === 'rapid-dev');
    assert.equal(mutations.length, 1, 'One dev click must cause one start action');
    assert.deepEqual(mutations[0].payload, {lane: 'rapid-dev', branch: initial.default_branch});
    assert.equal(new URL(dev.url).hostname, '127.0.0.1');
    assert.equal(new URL(dev.url).port, String(dev.port));
    assert.notEqual(new URL(dev.url).origin, url);
    assert.equal(await page.locator('#environment-frame').getAttribute('sandbox'), 'allow-scripts allow-same-origin allow-forms');
    checks.push('genuine one-click rapid-dev and cross-origin app iframe');
    await page.screenshot({path: path.join(out, 'preview-desktop.png')});

    await action('#environment-test-rapid-test', '/api/environments/test');
    current = await board();
    assert.equal(current.qualification_sha, dev.sha);
    await action('#environment-promote-stage', '/api/environments/promote');
    current = await ready('stage');
    const staged = current.lanes.find(row => row.name === 'stage');
    assert.equal(staged.sha, dev.sha);
    const liveCount = mutations.filter(row => row.payload.lane === 'live').length;
    await page.locator('#environment-promote-live').click();
    await page.locator('#environment-live-review:not([hidden])').waitFor();
    assert.equal(mutations.filter(row => row.payload.lane === 'live').length, liveCount);
    assert.match(await page.locator('#environment-live-scope').innerText(), new RegExp(staged.sha));
    await page.screenshot({path: path.join(out, 'live-confirm-desktop.png')});
    if (noLive) {
      await page.locator('#environment-live-cancel').click();
      current = await board();
      checks.push('genuine qualification and stage; live approval inspected but not submitted');
    } else {
      await action('#environment-live-confirm', '/api/environments/promote');
      current = await ready('live');
      assert.equal(current.lanes.find(row => row.name === 'live').sha, staged.sha);
      checks.push('genuine qualification, stage and separately confirmed local live');
    }

    for (const viewport of [{width: 390, height: 844}, {width: 405, height: 720}]) {
      await page.setViewportSize(viewport);
      await page.locator('#environment-preview-close').click();
      await page.locator('#environments-close').click();
      if (!await page.locator('#projects-panel').isVisible()) await page.locator('#projects-toggle').click();
      await page.locator('#environments-open').click();
      await page.locator('.environment-lane').first().waitFor();
      assert.equal(await page.locator('#environments-dialog').evaluate(element => element.scrollWidth > element.clientWidth), false);
      await page.screenshot({path: path.join(out, `lanes-${viewport.width}.png`)});
      await page.locator('#environment-preview-rapid-dev').click();
      await page.frameLocator('#environment-frame').locator('.app').waitFor();
      assert.equal(await page.locator('#environments-dialog').evaluate(element => element.scrollWidth > element.clientWidth), false);
      await page.screenshot({path: path.join(out, `preview-${viewport.width}.png`)});
    }
    checks.push('real desktop and 390/405 phone viewport layouts');

    await action('#environment-stop-rapid-dev', '/api/environments/stop');
    await page.waitForFunction(() => document.querySelector('#environment-preview').hidden);
    await action('#environment-start-rapid-dev', '/api/environments/start');
    current = await ready('rapid-dev');
    assert.deepEqual(mutations.filter(row => row.path.endsWith('/start')).at(-1).payload, {lane: 'rapid-dev', sha: dev.sha});
    checks.push('stop and restart only the previously accepted SHA');

    // All negative URLs come from controlled board responses; no foreign origin loads.
    let fixture = structuredClone(current);
    await page.route(url + '/api/environments', route => route.fulfill({json: fixture}));
    const liveDev = current.lanes.find(row => row.name === 'rapid-dev');
    for (const candidate of [
      {url: `http://localhost:${liveDev.port}/`, port: liveDev.port},
      {url: `https://127.0.0.1:${liveDev.port}/`, port: liveDev.port},
      {url: `http://user:pass@127.0.0.1:${liveDev.port}/`, port: liveDev.port},
      {url: `http://127.0.0.1:${liveDev.port + 1}/`, port: liveDev.port},
      {url: url + '/', port: Number(new URL(url).port)}
    ]) {
      fixture.lanes = current.lanes.map(row => row.name === 'rapid-dev' ? {...row, ...candidate} : row);
      await page.evaluate(() => window.oiEnvironments.open());
      assert.equal(await page.locator('#environment-preview-rapid-dev').isDisabled(), true);
      assert.equal(await page.locator('#environment-frame').getAttribute('src'), null);
    }
    fixture = structuredClone(current);
    fixture.lanes.find(row => row.name === 'rapid-dev').status = 'unhealthy';
    fixture.lanes.find(row => row.name === 'rapid-dev').healthy = false;
    fixture.lanes.find(row => row.name === 'rapid-dev').url = null;
    await page.evaluate(() => window.oiEnvironments.open());
    assert.equal(await page.locator('#environment-stop-rapid-dev').isDisabled(), false);
    assert.equal(await page.locator('#environment-preview-rapid-dev').isDisabled(), true);
    fixture = structuredClone(current);
    fixture.last_test_attempt = {sha: dev.sha, passed: false, error: 'Controlled qualification failure', checks: [{name: 'controlled check', passed: false}]};
    fixture.lanes.find(row => row.name === 'stage').error = 'Controlled promotion failure; previous stage remains running';
    await page.evaluate(() => window.oiEnvironments.open());
    assert.match(await page.locator('#environments-error').innerText(), /Controlled qualification failure/);
    assert.equal(await page.locator('[data-lane="stage"] .environment-state').innerText(), staged.status);
    assert.equal(await page.locator('#environment-preview-stage').isDisabled(), false);
    await page.screenshot({path: path.join(out, 'failed-gate-phone.png')});
    checks.push('strict preview URLs and failed gate with last good still available');
    await page.unroute(url + '/api/environments');

    // The feature-result action alone triggers the scoped local change endpoint.
    await page.locator('#environments-close').click();
    const actualState = await (await page.request.get(url + '/api/state')).json();
    const feature = {id: 'feature-ui-only', status: 'completed', phase: 'completed', proposal: {workflow: 'feature'}, objective: 'Controlled feature-result UI', summary: 'Model-reviewed feature fixture', started: Date.now() / 1000, ended: Date.now() / 1000, max_seconds: 60, agents: [], artifacts: [{name: 'change.json', size: 1}]};
    await page.route(url + '/api/state', route => route.fulfill({json: {...actualState, workflow: {...actualState.workflow, active: null, runs: [feature]}}}));
    let changeCalls = 0;
    await page.route(url + '/api/environments/change', route => {
      changeCalls++; assert.deepEqual(JSON.parse(route.request().postData()), {run_id: feature.id});
      return route.fulfill({json: {...current, last_error: 'Controlled saved feature qualification failure'}});
    });
    await page.reload();
    await page.locator('#projects-toggle:not([hidden])').waitFor({state: 'attached'});
    if (await page.locator('#assembly-dialog').isVisible()) await page.locator('#assembly-close').click();
    const qualify = page.locator('#run-region').getByRole('button', {name: 'Qualify locally', exact: true});
    await qualify.waitFor(); assert.equal(changeCalls, 0);
    await qualify.click(); await page.locator('#environments-dialog[open]').waitFor();
    await page.waitForFunction(() => document.querySelector('#environments-error').textContent.includes('Controlled saved feature qualification failure'));
    assert.equal(changeCalls, 1);
    assert.equal(mutations.filter(row => row.payload.lane === 'live').length, liveCount + (noLive ? 0 : 1));
    checks.push('completed feature action exposes saved qualification failure without live approval');
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify({passed: true, checks, mutations, errors, no_live_operations: noLive, board: current}, null, 2));
    console.log(JSON.stringify({passed: true, checks}));
  } catch (error) {
    if (page) { await page.screenshot({path: path.join(out, 'failure.png')}).catch(() => {}); fs.writeFileSync(path.join(out, 'failure.json'), JSON.stringify({error: String(error), mutations, errors}, null, 2)); }
    throw error;
  } finally {
    if (page && url) {
      await page.unrouteAll({behavior: 'ignoreErrors'}).catch(() => {});
      for (const lane of noLive ? ['stage', 'rapid-test', 'rapid-dev'] : ['live', 'stage', 'rapid-test', 'rapid-dev']) await page.evaluate(async name => { try { await api('/api/environments/stop', {lane: name}); } catch (_) {} }, lane).catch(() => {});
    }
    if (browser) await browser.close();
    server.kill('SIGTERM');
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
