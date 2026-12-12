// Real browser, disposable controller and explicit fixtures for all native/lane actions.
// This check never registers a native session, starts a meeting, or changes a deployment.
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
  const base = fs.mkdtempSync(path.join(out, 'qa-')), project = path.join(base, 'project');
  fs.mkdirSync(project);
  const server = spawn('python3', ['-m', 'orchestration_interface', '--state-dir', path.join(base, 'state'), 'serve', '--project', project, '--port', '0'], {stdio: ['ignore', 'pipe', 'inherit']});
  let browser, page;
  const errors = [], operations = [], checks = [];
  const markdown = '# Project guide\n\n## Scope\n\n- First check\n- Second check\n\n```html\n<img src=x onerror="window.__unsafe=1">\n```\n\n[Docs](https://example.com/docs)\n\n[Unsafe](javascript:alert(1))\n\n<script>window.__unsafe=1</script>';
  const sha = 'a'.repeat(40), oldSha = 'b'.repeat(40), newSha = 'c'.repeat(40);
  const coord = {aliases: [
    {alias: 'implementation', name: 'Implementation manager', role_id: 'implementation.manager', kind: 'manager', addressable: true, registered: true},
    {alias: 'verification', name: 'Verification manager', role_id: 'verification.manager', kind: 'manager', addressable: true, registered: false},
    {alias: 'implementation.worker', name: 'Internal worker', role_id: 'implementation.builder', kind: 'worker', addressable: false, registered: true}
  ], sessions: [{alias: null, role_id: 'implementation.builder', status: 'registered'}], mail: [], meetings: [], active: null, busy: false, watching: false, watcher: {enabled: false, running: false}, summary: {registered: 1, configured: 2}};
  let lanes = {default_branch: 'candidate', branches: ['candidate'], source: project, qualification_sha: sha, last_error: '', lanes: ['rapid-dev', 'rapid-test', 'stage', 'live'].map(name => ({name, status: 'running', sha, branch: 'candidate', healthy: true, url: null, port: null, action_version: 7, deleted: false, restore_available: true, restore_sha: oldSha, restore_checkpoint_id: 'checkpoint-1', restore_mode: 'state_and_revision', checkpoints: [{id: 'checkpoint-1', sha: oldSha}]}))};
  async function fleet() { if (!await page.locator('#fleet-panel').isVisible()) await page.locator('#fleet-toggle').click(); }
  async function projects() { if (!await page.locator('#projects-panel').isVisible()) await page.locator('#projects-toggle').click(); }
  async function docChecks(title) {
    await page.locator('#document-dialog[open]').waitFor();
    assert.equal(await page.locator('#document-title').innerText(), title);
    assert.equal(await page.locator('#document-content h1').count(), 1);
    assert.equal(await page.locator('#document-content h2').count(), 1);
    assert.equal(await page.locator('#document-content li').count(), 2);
    assert.equal(await page.locator('#document-content img,#document-content script').count(), 0);
    assert.equal(await page.locator('#document-content a[href^="javascript:"]').count(), 0);
    assert.equal(await page.locator('#document-content a').getAttribute('rel'), 'noopener noreferrer');
    assert.equal(await page.evaluate(() => window.__unsafe), undefined);
    assert.equal(await page.locator('#document-dialog').evaluate(element => element.scrollWidth > element.clientWidth), false);
  }
  try {
    const [line] = await once(server.stdout, 'data'), url = String(line).match(/http:\/\/127\.0\.0\.1:\d+/)[0];
    browser = await chromium.launch({executablePath: process.env.OI_CHROMIUM || '/usr/bin/chromium', headless: true});
    const context = await browser.newContext({viewport: {width: 1440, height: 900}, permissions: ['clipboard-read', 'clipboard-write']});
    page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/api/coordination', route => route.fulfill({json: coord}));
    await page.route('**/api/environments', route => route.fulfill({json: lanes}));
    await page.route('**/api/coordination/watch', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'watch', value});
      coord.watching = value.enabled; coord.watcher = {enabled: value.enabled, running: value.enabled};
      coord.aliases.filter(row => row.kind === 'manager').forEach(row => { row.registered = value.enabled; });
      return route.fulfill({json: coord});
    });
    await page.route('**/api/coordination/review', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'review', value});
      return route.fulfill({json: {id: 'meeting-plan', ...value, quorum: 2, deadline_seconds: 60, max_turns: 6}});
    });
    await page.route('**/api/coordination/start', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'start', value});
      coord.active = {id: 'meeting-1', plan_id: value.id, topic: 'Review the next improvement', status: 'running', deadline_at: Date.now() / 1000 + 60};
      coord.meetings = [coord.active];
      return route.fulfill({json: coord.active});
    });
    await page.route('**/api/environments/delete', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'delete', value});
      assert.deepEqual(value, {lane: 'rapid-dev', sha, action_version: 7, confirmation: 'rapid-dev'});
      const row = lanes.lanes[0]; Object.assign(row, {status: 'deleted', deleted: true, deployment_present: false, action_version: 8});
      return route.fulfill({json: lanes});
    });
    await page.route('**/api/environments/restore', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'restore', value});
      assert.deepEqual(value, {lane: 'rapid-dev', sha, action_version: 8, checkpoint_id: 'checkpoint-1'});
      Object.assign(lanes.lanes[0], {sha: oldSha, status: 'running', deleted: false, action_version: 9});
      return route.fulfill({json: lanes});
    });
    await page.route('**/api/environments/promote', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'publish', value});
      assert.deepEqual(value, {lane: 'stage', sha});
      return route.fulfill({json: lanes});
    });
    await page.goto(url);
    await page.waitForFunction(() => !document.querySelector('#projects-toggle').hidden);
    if (await page.locator('#assembly-dialog').isVisible()) await page.locator('#assembly-close').click();
    await page.evaluate(text => api('/api/project/brief', {text}), markdown);
    await projects(); await page.locator('#project-brief-open').click(); await docChecks('Project brief');
    await page.locator('#document-copy').click(); assert.equal(await page.evaluate(() => navigator.clipboard.readText()), markdown);
    await page.screenshot({path: path.join(out, 'project-brief-desktop.png')}); await page.locator('#document-close').click();
    await page.locator('#try-run').click(); await page.locator('#run-assess').click(); await page.locator('#proposal-read').click();
    await page.locator('#document-dialog[open]').waitFor(); assert.equal(await page.locator('#document-content h1').innerText(), 'Proposal');
    assert.equal(await page.locator('#document-content h2').count(), 2);
    await page.locator('#document-close').click(); await page.locator('#run-close').click();
    checks.push('project brief and frozen proposal render safely with accessible copy');

    const initial = await (await page.request.get(url + '/api/state')).json();
    const state = {...initial, messages: [], workflow: {...initial.workflow, active: null, runs: [{id: 'readable-brief', status: 'completed', phase: 'completed', objective: 'Read the result', summary: 'Brief ready.', max_seconds: 60, proposal: {workflow: 'brief'}, agents: [], artifacts: [{name: 'brief.md', size: markdown.length}]}]}};
    await page.route('**/api/state', route => route.fulfill({json: state}));
    await page.route('**/api/artifacts?*', route => route.fulfill({body: markdown, contentType: 'text/markdown', headers: {'Content-Disposition': 'attachment; filename="brief.md"'}}));
    await page.route('**/api/chat', route => {
      const value = route.request().postDataJSON(); operations.push({path: 'chat', value});
      assert.match(value.text, /^@implementation /);
      state.messages.push({role: 'user', text: value.text}, {role: 'assistant', text: 'Implementation manager: evidence received.'});
      coord.mail = [{id: 'mail-1', alias: 'implementation', status: 'delivered', text: value.text, reply: 'Evidence received.'}];
      return route.fulfill({json: {accepted: true, addressed: {alias: 'implementation', id: 'mail-1', status: 'queued'}}});
    });
    await page.reload(); await page.locator('#run-region').getByRole('button', {name: 'Read brief', exact: true}).click(); await docChecks('Brief');
    assert.match(await page.locator('#document-download').getAttribute('href'), /api\/artifacts/);
    assert.equal(await page.locator('#run-region details').count(), 0);
    assert.equal(await page.getByRole('button', {name: 'Files', exact: true}).count(), 1);
    await page.locator('#document-close').click(); checks.push('completed Markdown brief opens in reader; downloads remain secondary');

    await page.locator('#prompt').fill('Review the source receipts.');
    await fleet(); await page.locator('#coordination-panel > .view-link').click();
    await page.waitForFunction(() => document.querySelector('#coordination-summary').textContent.includes('1 registered'));
    assert.equal(await page.locator('#coordination-managers button').allTextContents().then(values => values.join(',')), '@implementation');
    assert.equal(await page.getByRole('button', {name: '@implementation.worker', exact: true}).count(), 0);
    assert.equal(await page.locator('#coordination-sound').count(), 0);
    assert.equal(operations.filter(row => row.path === 'watch').length, 0);
    await page.locator('#coordination-watch').click(); await page.getByRole('button', {name: '@verification', exact: true}).waitFor();
    await page.getByRole('button', {name: '@implementation', exact: true}).click();
    assert.equal(await page.locator('#prompt').inputValue(), '@implementation Review the source receipts.');
    await page.locator('#send').click(); await page.waitForFunction(() => document.querySelector('#messages').textContent.includes('evidence received'));
    assert.ok(await page.locator('#messages .copy-message').count());
    await fleet();
    await page.locator('#coordination-panel > .view-link').click();
    const meetingDetails = page.locator('#meeting-settings');
    await meetingDetails.locator(':scope > .view-link').click(); await page.locator('#coordination-kind').selectOption('peer_review');
    await page.locator('#coordination-topic').fill('Review the next improvement');
    await page.locator('#coordination-participants input[value="implementation"]').check(); await page.locator('#coordination-participants input[value="verification"]').check();
    await page.locator('#coordination-review').click(); await page.locator('#coordination-review-panel:not([hidden])').waitFor();
    assert.equal(operations.filter(row => row.path === 'start').length, 0);
    await page.locator('#coordination-start').click(); await page.locator('.coordination-timer').waitFor();
    const clock = await page.locator('.coordination-timer').innerText(); assert.match(clock, /\d+:\d+ left/);
    await page.waitForFunction(first => document.querySelector('.coordination-timer')?.textContent !== first, clock, {timeout: 5500});
    coord.active = null; coord.meetings[0] = {...coord.meetings[0], status: 'completed', result: {decision: 'support', confidence: 0.75, advisory: true, grants: false, peer_ratings: [{reviewer: 'verification', alias: 'implementation', score: 4, recommendation: 'retain', rationale: 'Receipts match.'}], improvements: [{alias: 'verification', text: 'Keep the bounded check.'}]}};
    await page.evaluate(() => window.oiCoordination.refresh());
    assert.match(await page.locator('#coordination-activity').innerText(), /Model opinions · advisory/);
    assert.match(await page.locator('#coordination-activity').innerText(), /Confidence 0.75/);
    await page.locator('#coordination-activity .view-link').filter({hasText: /^Peer review$/}).click();
    await page.locator('#section-reader-close').click();
    await page.locator('#coordination-activity .view-link').filter({hasText: /^Improvements$/}).click();
    assert.match(await page.locator('#section-reader-content').innerText(), /Keep the bounded check/);
    await page.locator('#section-reader-close').click();
    await page.locator('#coordination-panel > dialog > .panel-heading button').click();
    assert.equal(await page.locator('.coordination-meeting input').count(), 0);
    checks.push('registered managers only; addressed composer, separate meeting review/start, quiet deadline, advisory peer review/improvements');

    for (const viewport of [{width: 1440, height: 900}, {width: 390, height: 844}, {width: 405, height: 720}]) {
      await page.setViewportSize(viewport); await page.waitForTimeout(120); await fleet();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      await page.locator('#coordination-panel').scrollIntoViewIfNeeded(); await page.screenshot({path: path.join(out, `coordination-${viewport.width}.png`)});
      await projects(); await page.locator('#project-brief-open').click(); await docChecks('Project brief');
      await page.screenshot({path: path.join(out, `reader-${viewport.width}.png`)}); await page.locator('#document-close').click();
    }
    await projects(); await page.locator('#environments-open').click();
    await page.locator('#environment-delete-rapid-dev').click();
    assert.match(await page.locator('#environment-action-scope').innerText(), new RegExp(sha));
    assert.equal(await page.locator('#environment-action-confirm').isDisabled(), true);
    await page.locator('#environment-delete-confirmation').fill('rapid-test'); assert.equal(await page.locator('#environment-action-confirm').isDisabled(), true);
    await page.locator('#environment-delete-confirmation').fill('rapid-dev'); await page.locator('#environment-action-confirm').click();
    await page.waitForFunction(() => document.querySelector('[data-lane="rapid-dev"] .environment-state').textContent === 'deleted');
    await page.locator('#environment-restore-rapid-dev').click(); assert.match(await page.locator('#environment-action-scope').innerText(), new RegExp(oldSha));
    await page.locator('#environment-action-confirm').click();
    await page.waitForFunction(sha => document.querySelector('[data-lane="rapid-dev"] code').title === sha, oldSha);
    await page.locator('#environment-delete-rapid-dev').click(); await page.locator('#environment-delete-confirmation').fill('rapid-dev');
    lanes.lanes[0].sha = newSha; lanes.lanes[0].action_version = 10;
    await page.locator('#environment-action-confirm').click(); await page.waitForFunction(() => document.querySelector('#environments-error').textContent.includes('lane changed'));
    assert.equal(operations.filter(row => row.path === 'delete').length, 1, 'Stale deletion must not send a second mutation');
    await page.locator('#environment-action-cancel').click();
    assert.equal(await page.locator('#environment-promote-stage').innerText(), 'Publish'); await page.locator('#environment-promote-stage').click();
    await page.waitForFunction(() => !document.querySelector('#environment-promote-stage').disabled);
    await page.locator('#environment-promote-live').click(); await page.locator('#environment-live-review:not([hidden])').waitFor();
    assert.equal(operations.filter(row => row.value.lane === 'live').length, 0, 'No live operation is permitted in this QA');
    await page.locator('#environment-live-cancel').click(); await page.screenshot({path: path.join(out, 'lane-actions-405.png')});
    checks.push('lane actions exact typed Delete, CAS/current-SHA Restore, stale rejection, Publish and unchanged unapproved live gate');
    assert.deepEqual(errors, []);
    await page.goto(url);
    await page.locator('#teams .agent-tile').first().waitFor({state: 'attached'});
    assert.equal(await page.locator('details, summary, .details-caret').count(), 0);
    const transcript = page.locator('#transcript');
    await transcript.evaluate(el => {
      const paragraph = document.createElement('p');
      paragraph.textContent = 'A long project conversation. '.repeat(3000);
      el.append(paragraph);
      el.scrollTop = 0;
    });
    assert.equal(await transcript.evaluate(el => getComputedStyle(el).scrollbarWidth), 'none');
    await transcript.focus();
    await page.keyboard.press('PageDown');
    await page.waitForFunction(() => document.querySelector('#transcript').scrollTop > 0);
    await transcript.evaluate(el => el.scrollTop = 0);
    await transcript.hover();
    await page.mouse.wheel(0, 450);
    await page.waitForFunction(() => document.querySelector('#transcript').scrollTop > 0);
    await page.emulateMedia({forcedColors: 'active'});
    assert.equal(await transcript.evaluate(el => getComputedStyle(el).scrollbarWidth), 'auto');
    await page.emulateMedia({forcedColors: 'none'});
    checks.push('inline disclosures removed, chrome-free transcript scrolls by keyboard and wheel, forced-colors restores native bars');
    fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify({passed: true, checks, errors, operations, native_calls: 0, live_operations: 0}, null, 2));
    console.log(JSON.stringify({passed: true, checks}));
  } catch (error) {
    if (page) await page.screenshot({path: path.join(out, 'failure.png')}).catch(() => {});
    fs.writeFileSync(path.join(out, 'failure.json'), JSON.stringify({error: String(error), errors, operations}, null, 2)); throw error;
  } finally { if (browser) await browser.close(); server.kill('SIGTERM'); }
})().catch(error => { console.error(error); process.exitCode = 1; });
