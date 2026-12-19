"use strict";
const {chromium} = require(process.env.OI_PLAYWRIGHT_PATH || "playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const {spawn} = require("node:child_process");
const {createInterface} = require("node:readline");
const {once} = require("node:events");

async function assist(page, url, result, click, shot) {
  const session = spawn("python3", ["-B","-m","orchestration_interface","watch","--url",url.href,"--seconds","60","--assist"],
    {stdio:["pipe","pipe","inherit"]});
  const ended = once(session, "exit");
  let delivered = 0;
  const lines = createInterface({input:session.stdout});
  lines.on("line", line => {
    for (const request of JSON.parse(line).requests || []) {
      ++delivered;
      assert.equal(request.actor,"owner");
      assert.match(request.summary,/98\/100/);
      session.stdin.write(JSON.stringify({sequence:request.sequence,text:"Rows 99 and 100 are absent."})+"\n");
    }
  });
  try {
    await once(lines, "line");
    await click("Watch");
    await page.locator("#mf-ask").waitFor();
    await click("Routines");
    await click("Draft for installer");
    await page.waitForFunction(() => document.querySelector("#mf-body").value.includes("98/100"));
    assert.equal(delivered,0);
    await click("Post");
    await page.getByRole("button",{name:"Use as step draft"}).waitFor({timeout:15000});
    await shot("reply");
    await click("Use as step draft");
    await page.waitForFunction(() => document.querySelector("#mf-items textarea").value.includes("Rows 99"));
    assert.equal(await result.locator("textarea").inputValue(),"Rows 99 and 100 are absent.");
    assert.match(await result.innerText(),/Step 1 of 3/);
    assert.equal(delivered,1);
    await click("Watch");
    await click("End watch");
    await page.locator("#mf-ask").waitFor({state:"hidden"});
    await click("Routines");
    assert.equal((await ended)[0],0);
    console.log("PASS assisted watch, one addressed reply, editable finding, owner disconnect");
  } finally { lines.close(); session.stdin.end(); if (session.exitCode === null) session.kill(); }
}

// Exercise the local MCP process with its own private, short-lived role file.
function invoke(share, names, blocker) {
  const calls = [{id:1,method:"initialize"},{method:"notifications/initialized"},{id:2,method:"tools/list"}];
  const actions = [...names];
  if (blocker) actions.push("workspace_handoff");  // Retry once with the same request key.
  for (const [i,name] of actions.entries()) {
    const args = name === "workspace_handoff" ? {kind:"blocker",text:blocker,request_key:share.id} : {};
    calls.push({id:3+i,method:"tools/call",params:{name,arguments:args}});
  }
  const proc = require("node:child_process").spawnSync("python3",
    ["-B","-m","orchestration_interface","mcp","--url",share.url,"--grant",share.share_file],{
      input:calls.map(m=>JSON.stringify({jsonrpc:"2.0",...m})).join("\n")+"\n",encoding:"utf8",timeout:9000
    });
  assert.equal(proc.status,0,proc.stderr);
  const results = proc.stdout.trim().split("\n").map(line=>JSON.parse(line).result);
  assert.deepEqual(results[1].tools.map(t=>t.name).sort(),[...names].sort());
  assert(results.slice(2).every(r=>!r.isError));
  if (blocker) assert.deepEqual(results.at(-1),results.at(-2));
}

async function teamReview(page, click, shot) {
  await click("Routines");
  await page.locator("#mf-new summary").click();
  await page.selectOption("#mf-template","handoff");
  await page.fill("#mf-goal","Hold the restore until we can account for every row.");
  await page.selectOption("#mf-trigger","role_blocker");
  await click("Create routine");
  const card = page.locator("#mf-items article").first();
  await card.getByText(/Waiting · Cycle 1/).waitFor();
  await click("Tools");
  await page.selectOption("#mf-manager","manager.implementation");
  const choose = tool => page.check('#mf-tools input[value="'+tool+'"]');
  const grant = async name => {
    const updated = page.waitForResponse(r=>r.url().endsWith("/api/delegation") && r.request().method()==="POST");
    await click(name);
    const response = await updated;
    assert.equal(response.status(),200);
    await page.getByText(/Access recorded|Access revoked/).waitFor();
    return (await response.json()).grants;
  };
  await choose("workspace_manifest");
  await choose("workspace_routines");
  await choose("workspace_handoff");
  await page.fill("#mf-reason","Review restore status and route blockers to the owner.");
  await grant("Grant access");
  await click("Delegate");
  await page.selectOption("#mf-specialist","builder");
  await choose("workspace_manifest");
  await page.fill("#mf-reason","Check the receipt before we expand access.");
  const getBuilder = rows => rows.find(row=>row.specialist==="builder");
  const initial = getBuilder(await grant("Delegate tools"));
  invoke(initial,["workspace_manifest"]);
  await click("Refresh reads");
  await page.getByRole("button",{name:"Review promotion"}).waitFor();
  await shot("team");
  await click("Review promotion");
  await choose("workspace_routines");
  await choose("workspace_handoff");
  await page.fill("#mf-reason","The count is disputed. Check the review queue and post the gap.");
  await shot("promotion");
  const promoted = getBuilder(await grant("Approve promotion"));
  assert.notEqual(promoted.id,initial.id);
  const blocker = "The rehearsal found missing rows. Hold promotion pending an independent recount.";
  invoke(promoted,["workspace_manifest","workspace_routines","workspace_handoff"],blocker);
  await click("Thread");
  await page.selectOption("#mf-filter","builder");
  await page.locator("#mf-list").getByText(blocker,{exact:true}).waitFor();
  assert.equal(await page.locator("#mf-list").getByText(blocker,{exact:true}).count(),1);
  await shot("blocker");
  await click("Routines");
  await click("Check triggers");
  await card.getByText(/Ready · Cycle 1/).waitFor();
  assert(!(await card.innerText()).includes(blocker));
  await card.locator("summary").filter({hasText:"Inspect receipt"}).click();
  await card.getByText(/independent recount/).waitFor();
  await shot("trigger");
  await click("Tools");
  await click("Revoke team");
  assert.equal((await grant("Confirm revoke for this team")).length,0);
  await click("Thread");
  await page.selectOption("#mf-filter","");
  await page.selectOption("#mf-to","project");
  await click("Summary");
  await page.locator(".mf-summary").waitFor();
  await shot("overview");
  await click("Timeline");
  await page.locator(".mf-entry").first().waitFor();
  console.log("PASS manager scope, specialist read, promotion, blocker retry, routine receipt, team revoke");
}

(async () => {
  const url = new URL(process.env.OI_TEST_URL);
  assert.equal(url.hostname,"127.0.0.1");
  const browser = await chromium.launch({executablePath:process.env.OI_CHROMIUM || "/usr/bin/chromium", headless:true});
  try {
    for (const [width,height] of [[1440,900],[390,844],[320,680]]) {
      const page = await browser.newPage({viewport:{width,height}});
      const errors = [];
      page.on("pageerror", e => errors.push(e.message));
      await page.route("**/*",route => {
        if (new URL(route.request().url()).origin !== url.origin) {
          errors.push("Off-origin request");
          return route.abort();
        }
        return route.continue();
      });
      page.setDefaultTimeout(7500);
      page.on("response", response => {
        if (response.status() >= 400) console.error(response.status(), response.url());
      });
      const shot = async name => {
        if (process.env.OI_TEST_ARTIFACT_DIR)
          await page.screenshot({path:path.join(process.env.OI_TEST_ARTIFACT_DIR,name+"-"+width+".png")});
        const overflow = await page.evaluate(() =>
          [...document.querySelectorAll("html,#manifest,#manifest section,#manifest form,.mf-stream,.mf-card")]
            .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth+2).map(el => el.id || el.tagName));
        assert.deepEqual(overflow, [], name+" overflow at "+width);
      };
      const click = text => page.getByRole("button",{name:text,exact:true}).first().click();
      await page.goto(url.href);
      await page.waitForTimeout(450);
      await click("Manifest");
      await page.waitForSelector("#mf-to option",{state:"attached"});
      if (width===1440) {
        await shot("empty");
        await click("Try the restore routine");
        await page.waitForSelector('#mf-items article');
        const result=page.locator("#mf-items article").first();
        assert.match(await result.innerText(),/98/);
        await result.locator("summary").filter({hasText:"Inspect receipt"}).click();
        await result.getByText(/Simulated restore found missing records/).waitFor();
        await result.locator("summary").filter({hasText:"Inspect receipt"}).click();
        await shot("restore");
        await assist(page,url,result,click,shot);
        await click("Save step");
        await result.getByText(/Step 2 of 3/).first().waitFor();
        await shot("challenge");
        await result.locator("textarea").fill("The source disproves the pass.");
        await click("Save step");
        await result.getByText(/Step 3 of 3/).first().waitFor();
        await result.locator("textarea").fill("Verify original counts before promotion.");
        await click("Save lesson");
        await click("Repeat");
        await click("Run rehearsal");
        await result.getByText(/Cycle 2/).first().waitFor();
        assert.match(await result.innerText(), /Verify original counts/);
        await shot("repeat");
        await click("Thread");
        await teamReview(page,click,shot);
      }
      const note = "Evidence checked <em>offline</em> " + width;
      await page.selectOption("#mf-to","project");
      await page.locator("#mf-body").fill(note);
      await click("Post");
      await page.locator("#mf-list").getByText(note,{exact:true}).waitFor();
      assert.equal(await page.locator("#mf-list em").count(),0);
      await shot("activity");
      await click("Summary");
      await page.locator(".mf-summary").waitFor();
      assert(!(await page.locator(".mf-summary").innerText()).includes(note));
      await shot("summary");
      await click("Timeline");
      await click("Routines");
      await page.locator("#mf-template option").first().waitFor({state:"attached"});
      await page.locator("#mf-new summary").click();
      await page.selectOption("#mf-template","custom");
      await page.fill("#mf-goal","Preserve project scope "+width);
      await page.fill("#mf-steps","Check {goal}\nChallenge {previous}");
      await page.selectOption("#mf-trigger","timer");
      await shot("routine");
      await click("Create routine");
      await page.locator("#mf-items").getByText("Preserve project scope "+width,{exact:true}).first().waitFor();
      await click("Tools");
      await page.waitForSelector("#mf-tools input");
      await shot("access");
      await click("Watch");
      await shot("watch");
      assert.match(await page.locator("#mf-instructions").innerText(), /--assist/);
      await click("Thread");
      await page.locator("#mf-list article").filter({hasText:note}).getByRole("button").click();
      assert((await page.inputValue("#prompt")).includes(note));
      assert.deepEqual(errors,[]);
      console.log("PASS",width,"Manifest, routines, tools, watch, draft");
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
