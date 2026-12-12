// Real Chromium against a disposable controller and explicit API fixtures.
// No provider call, desktop capture/input or lane deployment is performed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require(process.env.OI_PLAYWRIGHT_PATH || 'playwright');

(async () => {
  const out = process.env.OI_TEST_ARTIFACT_DIR;
  if (!out) throw Error('Set OI_TEST_ARTIFACT_DIR');
  fs.mkdirSync(out, {recursive: true, mode: 0o700});
  const base = fs.mkdtempSync(path.join(out, 'qa-')), project = path.join(base, 'project');
  fs.mkdirSync(project);
  const server = spawn('python3', ['-m', 'orchestration_interface', '--state-dir', path.join(base, 'state'), 'serve', '--project', project, '--port', '0'], {stdio: ['ignore', 'pipe', 'inherit']});
  const previews = [];
  let browser, page;
  const errors = [], operations = [], checks = [];
  const dutyRoles = {'decomposition.dependency_mapper': 'Decomposer', 'execution.dependency_coordinator': 'Sprint planner', 'recomposition.interface_reviewer': 'Validator', 'verification.adversarial_reviewer': 'Truthsayer', 'standards.standards_reviewer': 'Teacher', 'decomposition.calendar_specialist': 'Scheduler'};
  let fleetBoard, sprint = {enabled: false, last_status: 'idle', bounds: {max_roles: 6, max_seconds: 120}, latest: {id: 'intake-1', status: 'completed', roles: Object.entries(dutyRoles).map(([role, name]) => ({role, name, summary: name + ' checked existing evidence.', evidence: ['receipt:' + role]})), upcoming: ['Review source-linked proposals before execution.']}};
  const profile = {id: 'decomposition.dependency_mapper', name: 'Decomposer', instructions: 'Trace dependencies from supplied evidence.', desktop: 'off', folder_available: true};
  const desktop = {available: true, backend: 'fixture', input_available: true, monitors: [{id: 'fixture-monitor', name: 'Fixture screen', width: 1280, height: 720}], sessions: []};
  try {
    const [line] = await once(server.stdout, 'data'), url = String(line).match(/http:\/\/127\.0\.0\.1:\d+/)[0];
    const lanes = [];
    for (const name of ['rapid-dev', 'rapid-test', 'stage', 'live']) {
      const preview = http.createServer((request, response) => { response.writeHead(200, {'Content-Type': 'text/html'}); response.end('<!doctype html><title>' + name + '</title><h1>' + name + ' local preview</h1>'); });
      await new Promise(resolve => preview.listen(0, '127.0.0.1', resolve)); previews.push(preview);
      const port = preview.address().port;
      lanes.push({name, status: 'running', healthy: true, url: `http://127.0.0.1:${port}/`, port, sha: 'a'.repeat(40), branch: 'candidate', action_version: 1});
    }
    const environments = {lanes, branches: ['candidate'], default_branch: 'candidate', source: project};
    browser = await chromium.launch({executablePath: process.env.OI_CHROMIUM || '/usr/bin/chromium', headless: true});
    page = await browser.newPage({viewport: {width: 1440, height: 900}});
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/api/environments', route => route.fulfill({json: environments}));
    await page.route('**/api/fleet-board', async route => {
      if (!fleetBoard) fleetBoard = await (await route.fetch()).json();
      return route.fulfill({json: fleetBoard});
    });
    await page.route('**/api/fleet/role?*', route => route.fulfill({json: {...profile, id: new URL(route.request().url()).searchParams.get('id')}}));
    await page.route('**/api/fleet/role', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'profile', value}); Object.assign(profile, value);
      return route.fulfill({json: profile});
    });
    await page.route('**/api/desktop', route => route.fulfill({json: desktop}));
    await page.route('**/api/desktop/start', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'desktop-start', value});
      assert.deepEqual(value, {role_id: profile.id, monitor_id: 'fixture-monitor', mode: 'safe'});
      const session = {id: 'fixture-session', role_id: value.role_id, worker_session_id: 'fixture-worker', monitor_id: value.monitor_id, mode: value.mode, expires_at: new Date(Date.now() + 300000).toISOString()};
      desktop.sessions = [session]; return route.fulfill({json: {session}});
    });
    let stepAttempts = 0, stepRequest;
    await page.route('**/api/desktop/step', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'desktop-step', value});
      assert.equal(value.id, 'fixture-session'); assert.equal(value.task, 'Describe this fixture screen.'); assert.match(value.request_id, /^[a-f0-9-]{36}$/);
      stepAttempts++;
      if (stepAttempts === 1) { stepRequest = value.request_id; return route.fulfill({status: 503, json: {error: 'Controlled temporary failure'}}); }
      assert.equal(value.request_id, stepRequest, 'Explicit retry must reuse the immutable request id');
      return route.fulfill({json: {summary: 'Fixture frame described.', action: null}});
    });
    await page.route('**/api/desktop/frame', route => {
      operations.push({path: 'desktop-frame', value: route.request().postDataJSON()});
      return route.fulfill({json: {mime: 'image/png', width: 1, height: 1, data: 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aGZkAAAAASUVORK5CYII='}});
    });
    await page.route('**/api/desktop/stop', route => {
      operations.push({path: 'desktop-stop', value: route.request().postDataJSON()}); desktop.sessions = [];
      return route.fulfill({json: {stopped: true}});
    });
    await page.route('**/api/workspace/calendar?*', route => {
      const month = new URL(route.request().url()).searchParams.get('month'); return route.fulfill({json: {month, items: [], sprint}});
    });
    await page.route('**/api/coordination/intake', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'intake', value}); sprint.enabled = value.enabled; sprint.last_status = value.enabled ? 'subscribed' : 'paused'; return route.fulfill({json: sprint});
    });
    await page.goto(url);
    await page.waitForFunction(() => !document.querySelector('#projects-toggle').hidden);
    if (await page.locator('#assembly-dialog').isVisible()) await page.locator('#assembly-close').click();
    await page.locator('#teams .agent-tile').first().waitFor();
    assert.equal(await page.locator('#teams .agent-tile').count(), fleetBoard.agents.length);
    assert.ok(await page.locator('.fleet-team').count() >= 10);
    // Legacy rows omit assignment/profile/kind; all are still visible.
    const currentBoard = structuredClone(fleetBoard);
    fleetBoard.agents = fleetBoard.agents.slice(0, 4).map(({id, name, team, state, detail, role}) => ({id, name, team, state, detail, role}));
    await page.evaluate(() => window.oiFleetBoard.refresh());
    assert.equal(await page.locator('#teams .agent-tile').count(), 4);
    fleetBoard = currentBoard;
    const configuredManagers = new Set(fleetBoard.agents.filter(row => row.kind === 'manager').map(row => row.team));
    for (const team of new Set(fleetBoard.agents.map(row => row.team).filter(Boolean))) {
      if (team === 'Shared' || configuredManagers.has(team)) continue;
      fleetBoard.agents.push({id: team.toLowerCase().replaceAll(' ', '_') + '.manager', name: team + ' manager', team, role: 'Manager', assignment: 'Team coordination', kind: 'manager', state: 'offline', detail: 'Configured; dormant.'});
    }
    await page.evaluate(() => window.oiFleetBoard.refresh());
    assert.equal(await page.locator('#teams .agent-tile').count(), fleetBoard.agents.length);
    assert.ok(await page.locator('.manager-tile').count() >= 10);
    assert.deepEqual(await page.locator('.sprint-duty').allTextContents(), Object.values(dutyRoles));
    assert.equal(operations.length, 0);
    checks.push('legacy and current fleet payloads; grouped role and dormant manager tiles; six sprint duties');

    await page.locator('.sprint-duty').filter({hasText: /^Decomposer$/}).click();
    await page.locator('#agent-settings > .view-link').click();
    await page.waitForFunction(() => !document.querySelector('#agent-settings-save').disabled);
    await page.locator('#agent-setting-name').fill('Dependency guide');
    await page.locator('#agent-setting-desktop').selectOption('safe');
    await page.locator('#agent-settings-save').click();
    await page.waitForFunction(() => document.querySelector('#agent-settings-status').textContent.includes('Saved'));
    assert.equal(operations[0].path, 'profile');
    assert.deepEqual(Object.keys(operations[0].value).sort(), ['desktop', 'id', 'instructions', 'name']);
    await page.locator('#agent-settings dialog .panel-heading button').click();
    await page.locator('#agent-desktop > .view-link').click();
    await page.waitForFunction(() => document.querySelector('#agent-desktop-monitor').options.length === 1);
    assert.equal(await page.locator('#agent-desktop-mode option[value="full-send"]').evaluate(element => element.disabled), true);
    assert.equal(operations.filter(row => row.path.startsWith('desktop')).length, 0);
    await page.locator('#agent-desktop-consent').check(); await page.locator('#agent-desktop-start').click();
    await page.locator('#agent-desktop-instruction:not([hidden])').waitFor();
    assert.match(await page.locator('#agent-desktop-scope').innerText(), /fixture-worker/);
    assert.doesNotMatch(await page.locator('#agent-desktop-scope').innerText(), /Invalid Date/);
    await page.locator('#agent-desktop-task').fill('Describe this fixture screen.'); await page.locator('#agent-desktop-step').click();
    await page.waitForFunction(() => document.querySelector('#agent-desktop-status').textContent.includes('Controlled temporary failure'));
    await page.locator('#agent-desktop-step').click(); await page.waitForFunction(() => document.querySelector('#agent-desktop-status').textContent.includes('Fixture frame described'));
    await page.locator('#agent-desktop-frame').click(); await page.locator('#agent-desktop-image:not([hidden])').waitFor();
    await page.locator('#agent-desktop-stop').click(); await page.waitForFunction(() => document.querySelector('#agent-desktop-status').textContent.includes('Session stopped'));
    checks.push('future role settings, explicit monitor/session and safe permission; one-step idempotent retry, local frame and stop with fixtures');

    await page.locator('#agent-desktop dialog .panel-heading button').click();
    for (const viewport of [{width: 1440, height: 900}, {width: 390, height: 844}, {width: 320, height: 640}]) {
      await page.setViewportSize(viewport);
      if (!await page.locator('#fleet-panel').isVisible()) await page.locator('#fleet-toggle').click();
      await page.locator('#fleet-panel').evaluate(element => element.scrollTop = 0);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      await page.screenshot({path: path.join(out, `fleet-${viewport.width}.png`)});
      if (!await page.locator('#projects-panel').isVisible()) await page.locator('#projects-toggle').click();
      await page.locator('#calendar-open').click(); await page.locator('#calendar-intake:not([hidden])').waitFor();
      assert.equal(await page.locator('#calendar-intake-toggle').getAttribute('aria-pressed'), String(sprint.enabled));
      const nextEnabled = !sprint.enabled; await page.locator('#calendar-intake-toggle').click();
      await page.waitForFunction(enabled => document.querySelector('#calendar-intake-toggle').getAttribute('aria-pressed') === String(enabled), nextEnabled);
      await page.locator('#calendar-intake-findings > .view-link').click();
      assert.equal(await page.locator('.sprint-finding').count(), 6);
      assert.match(await page.locator('#calendar-intake-results').innerText(), /receipt:verification.adversarial_reviewer/);
      assert.equal(await page.locator('#calendar-dialog').evaluate(element => element.scrollWidth > element.clientWidth), false);
      await page.locator('#calendar-intake-findings dialog .panel-heading button').click();
      await page.screenshot({path: path.join(out, `calendar-${viewport.width}.png`)}); await page.locator('#calendar-close').click();
      const nav = page.locator('#running-environments'); await nav.locator('button').first().waitFor();
      assert.equal(await nav.locator('button').count(), 4);
      await nav.locator('[data-environment="rapid-dev"]').click();
      await page.frameLocator('#environment-frame').locator('h1').getByText('rapid-dev local preview').waitFor();
      for (const name of ['rapid-test', 'stage', 'live', 'rapid-dev']) {
        await page.locator(`#environment-switcher [data-environment="${name}"]`).click();
        await page.frameLocator('#environment-frame').locator('h1').getByText(name + ' local preview').waitFor();
        assert.equal(new URL(page.url()).hash, '#environments/' + name);
      }
      assert.equal(await page.locator('#environments-dialog').evaluate(element => element.scrollWidth > element.clientWidth), false);
      await page.screenshot({path: path.join(out, `preview-${viewport.width}.png`)}); await page.locator('#environments-close').click();
    }
    checks.push('desktop, 390px and 320px responsive Fleet and Calendar; all four running preview switches stay in one host modal');
    await page.goto(url + '/#environments/stage');
    await page.frameLocator('#environment-frame').locator('h1').getByText('stage local preview').waitFor();
    const invalidLane = environments.lanes.find(row => row.name === 'live'); invalidLane.url = 'http://example.invalid/';
    const offlineLane = environments.lanes.find(row => row.name === 'rapid-test'); offlineLane.status = 'stopped';
    await page.evaluate(() => window.oiEnvironments.open());
    assert.deepEqual(await page.locator('#environment-switcher button').allTextContents(), ['rapid-dev', 'stage']);
    assert.equal(await page.locator('#environment-preview-live').isDisabled(), true);
    assert.equal(await page.locator('#environment-preview-rapid-test').isDisabled(), true);
    checks.push('direct verified lane deep link; offline and non-loopback lanes omitted from top buttons');
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify({passed: true, checks, operations, errors, actual_desktop_actions: 0, model_calls: 0, lane_deployments: 0}, null, 2));
    console.log(JSON.stringify({passed: true, checks}));
  } catch (error) {
    if (page) await page.screenshot({path: path.join(out, 'failure.png')}).catch(() => {});
    fs.writeFileSync(path.join(out, 'failure.json'), JSON.stringify({error: String(error), operations, errors}, null, 2)); throw error;
  } finally { if (browser) await browser.close(); server.kill('SIGTERM'); for (const preview of previews) preview.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
