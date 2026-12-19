const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.OI_PLAYWRIGHT_PATH || 'playwright');

(async () => {
  const url = process.env.OI_TEST_URL;
  const out = process.env.OI_TEST_ARTIFACT_DIR;
  if (!url || !out) throw new Error('Use a fresh private test server and artifact directory');
  fs.mkdirSync(out, {recursive:true});
  const browser = await chromium.launch({executablePath:process.env.OI_CHROMIUM || '/usr/bin/chromium', headless:true});
  const page = await browser.newPage();
  const errors=[];
  page.on('pageerror', error => errors.push(error.message));
  const posts = [];
  page.on('request', request => { if (request.method() === 'POST') posts.push(request.url()); });
  try {
    for (const viewport of [{width:1440,height:900},{width:390,height:844}]) {
      await page.setViewportSize(viewport);
      await page.goto(url);
      await page.locator('#connection-status').waitFor();
      assert.equal(await page.locator('#setup-dialog').isVisible(), false);
      assert.deepEqual(posts, []);
      await page.locator('#setup-banner-start').click();
      await page.locator('#setup-dialog[open]').waitFor();
      assert.equal(await page.locator('#setup-provider').inputValue(), 'unconfigured');
      assert.equal(await page.locator('#setup-review-button').isDisabled(), true);
      assert.equal(await page.locator('#setup-key').isVisible(), false);
      assert.match(await page.locator('#setup-data-note').innerText(), /project memory/);
      await page.locator('#setup-provider').selectOption('featherless');
      await page.locator('#setup-key').fill('test-only');
      await page.locator('#setup-provider').selectOption('compatible');
      assert.equal(await page.locator('#setup-key').inputValue(), '');
      assert.equal(await page.locator('#setup-endpoint').inputValue(), '');
      assert.equal(await page.locator('#setup-key').getAttribute('type'),'password');
      await page.locator('#setup-provider').selectOption('local');
      assert.equal(await page.locator('#setup-local-fields').isVisible(),true);
      await page.locator('#setup-provider').selectOption('codex');
      assert.equal(await page.locator('#setup-provider-fields').isVisible(),false);
      assert.match(await page.locator('#setup-provider-note').innerText(),/allowance/);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),false);
      assert.equal(await page.locator('#setup-dialog').evaluate(e=>e.scrollWidth > e.clientWidth),false);
      await page.screenshot({path:path.join(out,`setup-${viewport.width}.png`)});
      await page.locator('#setup-close').click();
    }
    await page.locator('#setup-open').click();
    await page.locator('#setup-provider').selectOption('codex');
    await page.locator('#setup-review-button').click();
    await page.locator('#setup-review:not([hidden])').waitFor();
    const state=await (await page.request.get(url+'/api/onboarding')).json();
    assert.equal(state.run.status,'reviewed');
    assert.equal(state.run.approved,false);
    assert.equal(state.run.limits.native_turns,2);
    assert.match(await page.locator('#setup-scope').innerText(),/rapid-dev.*rapid-test.*stage.*live/);
    assert.equal(errors.length,0,errors.join('\n'));
    fs.writeFileSync(path.join(out,'onboarding-browser.json'),JSON.stringify({passed:true,viewports:[1440,390],checks:['provider choices','secret field','local option','mobile overflow','explicit review without execution','no JavaScript errors']}));
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
