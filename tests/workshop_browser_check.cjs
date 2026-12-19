'use strict';
const { chromium } = require(process.env.OI_PLAYWRIGHT_PATH || 'playwright');
const path = require('node:path');
const assert = require('node:assert/strict');
(async () => {
  const url = new URL(process.env.OI_TEST_URL);
  const browser = await chromium.launch({executablePath:process.env.OI_CHROMIUM || '/usr/bin/chromium', headless:true});
  try {
    for (const [width,height] of [[1440,900],[390,844],[320,680]]) {
      const page = await browser.newPage({viewport:{width,height}});
      const errors = [], external = [];
      page.on('pageerror', err => errors.push(err.message));
      await page.route('**/*', route => {
        if (new URL(route.request().url()).origin !== url.origin) {
          external.push(route.request().url());
          return route.abort();
        }
        return route.continue();
      });
      const shot = async name => {
        if (process.env.OI_TEST_ARTIFACT_DIR)
          await page.screenshot({path:path.join(process.env.OI_TEST_ARTIFACT_DIR,name+'-'+width+'.png')});
        assert(await page.evaluate(() => document.documentElement.scrollWidth<=innerWidth+1 &&
          document.querySelector('#workshop').scrollWidth<=document.querySelector('#workshop').clientWidth+1));
      };
      page.setDefaultTimeout(8500);
      await page.goto(url.href);
      await page.waitForTimeout(550);
      await shot('home');
      await page.click('#workshop-open');
      await page.waitForSelector('#lab-plan article:nth-child(3)');
      await shot('plan');
      for (let i=0;i<2;i++){
        await page.click('#lab-run');
        await page.waitForSelector('#lab-result:not([hidden])');
        assert.equal(await page.locator('#lab-checks li').count(),3);
        assert.match(await page.innerText('#lab-count'),/98 of 100/);
        assert.match(await page.innerText('#lab-verdict'),/99 and 100/);
        assert.equal(await page.locator('#lab-events .lab-row').count(),2);
        assert.equal(await page.locator('#lab-ranking .lab-row').count(),3);
      }
      await shot('report');
      await page.click('#lab-memory summary');
      assert.match(await page.innerText('#lab-summary'),/goal-1.*count-1/);
      await page.click('#lab-copy');
      await page.click('#lab-close');
      await page.goto(url.href+'?review=1#workshop');
      await page.waitForSelector('#lab-plan article:nth-child(3)');
      await page.keyboard.press('Escape');
      assert.equal(await page.locator('#workshop').isVisible(),false);
      assert.deepEqual(errors,[]);
      assert.deepEqual(external,[]);
      console.log('PASS',width,'local rehearsal, repeated checks, deep link, dismiss, no off-origin requests');
      await page.close();
    }
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
