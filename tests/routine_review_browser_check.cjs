// Use a disposable loopback OI_TEST_URL. This exercises one local, read-only controller review per viewport.
"use strict";
const {chromium} = require(process.env.OI_PLAYWRIGHT_PATH || "playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const {randomUUID} = require("node:crypto");

(async () => {
  const url = new URL(process.env.OI_TEST_URL);
  assert.equal(url.hostname, "127.0.0.1");
  const browser = await chromium.launch({executablePath:process.env.OI_CHROMIUM || "/usr/bin/chromium", headless:true});
  try {
    for (const [width,height] of [[1440,900],[390,844]]) {
      const page = await browser.newPage({viewport:{width,height}});
      const errors = [], starts = [];
      let allowed;
      page.setDefaultTimeout(9000);
      page.on("pageerror", error => errors.push(error.message));
      await page.route("**/*", route => {
        const req = route.request(), target = new URL(req.url());
        if (target.origin !== url.origin) {
          errors.push("External request");
          return route.abort();
        }
        if (target.pathname === "/api/missions/start") {
          const {id} = req.postDataJSON();
          starts.push(id);
          if (!allowed || allowed !== id || starts.length > 1) return route.abort();
        }
        return route.continue();
      });
      const card = goal => page.locator("#mf-items article").filter({hasText:goal});
      const create = async goal => {
        await page.click("#mf-new summary");
        await page.selectOption("#mf-template","review");
        await page.fill("#mf-goal",goal);
        await page.selectOption("#mf-trigger","manual");
        await page.click("#mf-create button");
        await card(goal).waitFor();
      };
      const open = async goal => {
        const response = page.waitForResponse(r => r.url().endsWith("/api/routines") &&
          r.request().method()==="POST" && r.request().postDataJSON().action==="prepare");
        await card(goal).getByRole("button",{name:"Review mission"}).click();
        const {proposal} = await (await response).json();
        assert.equal(proposal.workflow,"operational_review");
        assert.equal(proposal.approved,false);
        assert.equal(proposal.bounds.max_turns,0);
        assert.deepEqual(proposal.writes,[]);
        await page.waitForSelector("#mission-review-panel");
        assert.equal(await page.innerText("#mission-review-objective"),goal);
        assert.equal(await page.innerText("#mission-dialog-title"),"Review the operating environment");
        assert.match(await page.innerText("#mission-review-scope"),/no model calls or deployment/);
        assert.doesNotMatch(await page.innerText("#mission-review-bounds"),/model turns|concurrency|repairs/);
        assert(!await page.isVisible("#mission-review-routes"));
        assert(await page.locator("#mission-dialog").evaluate(d => d.scrollWidth <= d.clientWidth + 1));
        return proposal.id;
      };
      await page.goto(url.href);
      await page.click("#manifest-open");
      await page.click('[data-mf-view="routines"]');
      const tag = randomUUID().slice(0,8);
      const first = "Check original records "+tag, second = "Inspect the current baseline "+tag;
      await create(first);
      await card(first).locator("textarea").fill("Pending observation");
      const original = await open(first);
      await page.click("#mission-close");
      await create(second);
      const newer = await open(second);
      assert.notEqual(original,newer);
      await page.click("#mission-close");
      assert.equal(await open(first),original);
      assert.equal(await card(first).locator("textarea").inputValue(),"Pending observation");
      await page.click("#mission-edit");
      assert.equal(await page.inputValue("#mission-objective"),first);
      assert(!await page.isVisible("#mission-agents"));
      assert(!await page.isVisible("#mission-adaptive"));
      await page.fill("#mission-seconds","2");
      await page.click("#mission-review");
      await page.waitForSelector("#mission-review-panel");
      assert.match(await page.innerText("#mission-review-bounds"),/2 minutes/);
      await page.click("#mission-close");
      const revised = await open(first);
      assert.notEqual(revised,original);
      assert.notEqual(revised,newer);
      assert.match(await page.innerText("#mission-review-bounds"),/2 minutes/);
      if (process.env.OI_TEST_ARTIFACT_DIR)
        await page.screenshot({path:path.join(process.env.OI_TEST_ARTIFACT_DIR,"review-"+width+".png")});
      assert.deepEqual(starts,[]);
      allowed = revised;
      await page.click("#mission-start");
      await page.waitForSelector("#mission-dialog",{state:"hidden"});
      const deadline = Date.now() + 15000;
      let result;
      while (Date.now() < deadline) {
        result = await page.evaluate(async () => (await (await fetch("/api/missions")).json()).latest);
        if (result.id === revised && result.approved && result.status !== "running") break;
        await page.waitForTimeout(200);
      }
      assert.equal(result.id,revised);
      assert.equal(result.status,"completed");
      assert.equal(result.progress.actual_model_calls,0);
      await page.click("#mf-check");
      await card(first).locator("p").filter({hasText:/completed/i}).first().waitFor();
      assert.match(await card(second).innerText(),/reviewed/i);
      assert.deepEqual(starts,[revised]);
      assert.deepEqual(errors,[]);
      console.log("PASS",width,"earlier review, revised limits and explicit read-only approval");
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode=1; });
