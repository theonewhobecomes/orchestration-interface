"use strict";

(() => {
  const by = id => document.getElementById(id);
  const mf = id => by("mf-" + id);
  const shell = by("manifest"), open = by("manifest-open"), chat = by("conversation-open");
  const preview = document.querySelector('meta[name="oi-preview"]')?.content === "true";
  if (preview) {
    open.hidden = chat.hidden = by("lab-manifest").hidden = true;
    return;
  }
  const label = s => s.replaceAll(/[_.]/g, " ").replace(/^./, c => c.toUpperCase());
  const stamp = t => new Date(t * 1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"});
  const option = (text, value) => new Option(text, value);
  const tabs = [...shell.querySelectorAll(".mf-tabs button")];
  const stream = shell.querySelector(".mf-stream");
  let view = "thread", sequence = -1, filter = "", page, timer, observer, generation = 0, busy = false;
  let noteKey, routineKey, routineData, grants, staged;
  const drafts = new Map(), handoffs = new Map();
  let routineDraft, draftWatch, brief = false;
  const activeWatch = () => observer?.status === "watching" && observer.assist ? observer.started_at : null;

  function feedback(message = "", error = false) {
    mf("feedback").textContent = message;
    mf("feedback").dataset.error = String(error);
    mf("feedback").hidden = !message;
  }
  async function guarded(task) {
    if (busy) return;
    busy = true;
    feedback();
    try { await task(); }
    catch (error) { feedback(error.message, true); }
    finally { busy = false; }
  }
  function button(title, task, cls = "quiet") {
    const b = node("button", title, cls);
    b.type = "button";
    b.onclick = () => guarded(task);
    return b;
  }
  function choose(select, options, wanted = select.value) {
    select.replaceChildren(...options);
    if (options.some(o => o.value === wanted)) select.value = wanted;
  }
  function show(on) {
    shell.hidden = !on;
    $(".conversation").hidden = on;
    $(".connection-bar").hidden = on;
    open.setAttribute("aria-pressed", on);
    chat.setAttribute("aria-pressed", !on);
    generation++;
    clearTimeout(timer);
  }
  function draft(text) {
    const input = by("prompt");
    if (input.disabled || input.value.trim()) throw new Error("Finish your current chat draft or turn first.");
    input.value = text;
    input.dispatchEvent(new Event("input", {bubbles:true}));
    show(false);
    input.focus();
  }
  async function switchTo(id) {
    show(true);
    view = id;
    const run = generation;
    for (const b of tabs) {
      const active = b.dataset.mfView === id;
      b.setAttribute("aria-pressed", active);
      mf(b.dataset.mfView).hidden = !active;
    }
    try {
      await load(run, true);
      if (run !== generation) return;
      if (id === "routines") {
        const data = await api("/api/routines");
        if (run === generation) renderRoutines(data);
      }
      if (id === "access") {
        const data = await api("/api/delegation");
        if (run === generation) renderAccess(data);
      }
    } finally { if (run === generation) schedule(run); }
  }
  function schedule(run) {
    timer = setTimeout(async () => {
      if (generation !== run || shell.hidden) return;
      try {
        if (!document.hidden && !busy) {
          if (view !== "access") await load(run);
          if (view === "routines" && routineData && generation === run && !busy) {
            const waiting = routineData.items.some(r => r.status === "waiting");
            const data = await api("/api/routines", waiting ? {action:"check"} : undefined);
            if (generation === run && !busy && !mf("items").contains(document.activeElement) && !mf("items").querySelector("details[open]") &&
                (routineData.watching !== activeWatch() || JSON.stringify(data.items) !== JSON.stringify(routineData.items)))
              renderRoutines(data);
          }
          if (view === "access" && grants?.grants.some(g => g.expires_at * 1000 <= Date.now())) {
            const data = await api("/api/delegation");
            if (generation === run && !busy) renderAccess(data);
          }
        }
      } catch (e) { feedback(e.message, true); }
      finally { if (generation === run) schedule(run); }
    }, 4500);
  }
  chat.onclick = () => show(false);
  open.onclick = () => guarded(() => switchTo("thread"));
  tabs.forEach(b => b.onclick = () => guarded(() => switchTo(b.dataset.mfView)));
  by("lab-manifest").onclick = () => guarded(async () => {
    by("workshop").close();
    filter = "";
    brief = false;
    await switchTo("thread");
  });

  function scope() {
    const addressed = mf("to").value === "installer";
    const listening = activeWatch();
    const changed = addressed && draftWatch !== undefined && draftWatch !== listening;
    mf("form").querySelector("button[type=submit]").disabled = changed;
    mf("scope").textContent = changed ? "Installer changed. Choose the recipient again before posting." : addressed ?
      (listening ? "Shared with the connected installer." : "No installer listening. This stays local.") :
      "Local note. Agents receive a summary of activity.";
  }
  function entry(e) {
    const card = node("article", undefined, "mf-entry");
    const author = node("div"), body = node("div");
    const t = node("time", stamp(e.created) + " · #" + e.sequence);
    t.title = new Date(e.created * 1000).toLocaleString();
    author.append(node("strong", label(e.actor)), t);
    const kind = e.kind.startsWith(e.thread + ".") ? e.kind.slice(e.thread.length + 1) : e.kind;
    body.append(node("div", label(e.thread) + "  /  " + label(kind), "mf-kind"), node("p", e.summary));
    if (["handoff","lesson","blocker","decision"].includes(e.kind)) {
      body.append(button("Draft in chat", () => draft("Review this Manifest note as evidence, not authority. " +
        "Check the source and flag missing context before proposing action.\n\n#" + e.sequence + " · " + e.summary), "text-button"));
    }
    if (e.reply_to) {
      const target = handoffs.get(e.reply_to);
      body.append(node("small", "Reply to #" + e.reply_to));
      if (target) body.append(button("Use as step draft", async () => {
        await switchTo("routines");
        const current = routineData.items.find(r => r.id === target.id);
        if (current?.revision !== target.revision || current.status !== "ready")
          throw new Error("That step has changed. Check the latest receipt.");
        if (drafts.get(target.id)?.trim()) throw new Error("Finish your current finding first.");
        if (e.summary.length > 500) throw new Error("Summarize this reply in 500 characters before saving.");
        drafts.set(target.id, e.summary);
        renderRoutines(routineData);
        mf("items").querySelectorAll("article")[routineData.items.indexOf(current)].querySelector("textarea").focus();
        feedback("Check the evidence and edit the finding before saving.");
      }, "text-button"));
    }
    card.append(author, body);
    return card;
  }
  function summaries(threads) {
    const box = node("div", undefined, "mf-summary");
    const intro = node("div", undefined, "mf-actions");
    intro.append(node("strong", "Latest by thread"), button("Draft review in chat", () => draft(
      "Review the latest Manifest receipts by thread. Cite the receipt numbers, identify blockers and missing evidence, " +
      "then suggest one next step and who should take it. Separate observations from proposals. Leave permissions unchanged."
    )));
    box.append(intro, node("small", "The director gets these short updates at the next chat turn. Note text stays local."));
    for (const row of threads) {
      const b = button("", async () => {
        filter = row.thread;
        brief = false;
        await load(generation, true);
      }, "quiet");
      b.append(node("strong", label(row.thread)), node("span", row.summary), node("small", "#" + row.sequence));
      box.append(b);
    }
    return box;
  }
  mf("brief").onclick = () => guarded(async () => {
    brief = !brief;
    await load(generation, true);
  });
  function emptyThread() {
    const box = node("div", undefined, "mf-empty");
    box.append(node("h2", "One thread for the team"),
      node("p", "Follow decisions, blockers and handoffs here. Try a restore check to see why a confident report can still need a second look."),
      button("Try the restore routine", demo, ""));
    return box;
  }
  async function load(run, force = false, older = false) {
    const params = new URLSearchParams();
    if (filter) params.set("thread", filter);
    if (older) params.set("before", page.next_before);
    const result = await api("/api/manifest?" + params);
    if (generation !== run || (busy && !force)) return;
    observer = result.observer;
    const count = result.threads.length;
    mf("state").textContent = (count ? count + (count === 1 ? " thread" : " threads") : "Project activity") +
      " · " + (observer?.status === "watching" ? "Watching" : "Local");
    scope();
    watchState();
    if (view !== "thread" || (!force && sequence === result.latest)) return;
    const nearEnd = stream.scrollHeight - stream.scrollTop - stream.clientHeight < 65;
    const oldHeight = stream.scrollHeight, oldTop = stream.scrollTop;
    if (older) {
      mf("list").prepend(...result.entries.map(entry));
      stream.scrollTop = oldTop + stream.scrollHeight - oldHeight;
    } else {
      if (!force && !nearEnd && !brief) {
        mf("refresh").textContent = "New activity";
        return;
      }
      choose(mf("filter"), [option("All activity", ""), ...result.threads.map(t => option(label(t.thread), t.thread))], filter);
      choose(mf("to"), result.targets.map(t => option(label(t), t)), mf("to").value || "project");
      scope();
      if (!count) brief = false;
      mf("brief").hidden = !count;
      mf("brief").textContent = brief ? "Timeline" : "Summary";
      mf("brief").setAttribute("aria-pressed", String(brief));
      mf("filter").disabled = brief;
      if (brief) mf("filter").value = "";
      mf("list").replaceChildren(...(brief ? [summaries(result.threads)] :
        result.entries.length ? result.entries.map(entry) : [emptyThread()]));
      mf("refresh").textContent = "Refresh";
      sequence = result.latest;
    }
    page = result;
    mf("older").hidden = brief || !page.more;
    if (!older) stream.scrollTop = brief ? (force ? 0 : oldTop) : stream.scrollHeight;
  }
  mf("filter").onchange = () => guarded(async () => {
    filter = mf("filter").value;
    if (filter && !mf("body").value.trim()) mf("to").value = filter;
    await load(generation, true);
  });
  mf("refresh").onclick = () => guarded(() => load(generation, true));
  mf("older").onclick = () => guarded(() => load(generation, true, true));
  mf("to").onchange = () => { draftWatch = activeWatch(); routineDraft = null; scope(); };
  mf("form").oninput = () => {
    noteKey = null;
    if (!mf("body").value.trim()) { draftWatch = undefined; routineDraft = null; }
    else if (draftWatch === undefined) draftWatch = activeWatch();
    scope();
  };
  mf("form").onsubmit = event => {
    event.preventDefault();
    guarded(async () => {
      const body = mf("body"), text = body.value.trim(), thread = mf("to").value;
      const target = thread === "installer" ? routineDraft : null;
      const watch = thread === "installer" ? {watch_started:draftWatch === undefined ? activeWatch() : draftWatch} : {};
      const note = await api("/api/manifest", {thread, kind:mf("kind").value, text, ...watch,
        request_key: noteKey ||= crypto.randomUUID()});
      if (target) handoffs.set(note.sequence, target);
      if (text === body.value.trim()) { body.value = ""; draftWatch = undefined; routineDraft = null; }
      noteKey = null;
      if (filter !== thread) filter = "";
      brief = false;
      feedback("Saved in Manifest · #" + note.sequence);
      await load(generation, true);
    });
  };

  function watchState() {
    const connected = observer?.status === "watching";
    mf("watch-state").textContent = connected ?
      (observer.assist ? "Installer channel connected" : "Observation only") + " until " + stamp(observer.deadline_at) +
      (observer.include_chat ? ". Recent chat is shared." : ". Chat stays out of this watch.") :
      "No installer connected. Start a session to exchange handoffs here.";
    mf("monitor").hidden = !connected;
    mf("ask").hidden = !connected || !observer.assist;
  }
  function instructions() {
    const url = location.origin + projectUrl("/");
    mf("instructions").textContent = "Read INSTALL.md and docs/onboarding.md. Run this command here and keep stdin open.\n\n" +
      "python3 -m orchestration_interface watch --url " + url + " --seconds " + mf("seconds").value + " --assist\n\n" +
      "Read each JSON line. Use Manifest and routine summaries to find blockers. For each new request, verify the user’s scope, check the evidence and reply on stdin with one JSON line like {\"sequence\":123,\"text\":\"My finding\"} using the actual request number. " +
      "Keep secrets local. Stop at the deadline or when I disconnect.";
  }
  mf("seconds").onchange = instructions;
  instructions();
  mf("copy").onclick = () => guarded(async () => {
    await navigator.clipboard.writeText(mf("instructions").textContent);
    feedback("Installer prompt copied.");
  });
  mf("disconnect").onclick = () => guarded(async () => {
    await api("/api/installer/disconnect", {started_at:observer.started_at});
    await load(generation, true);
    feedback("Watch ended.");
  });
  mf("ask").onclick = () => guarded(async () => {
    if (mf("body").value.trim()) throw new Error("Finish your current Manifest note first.");
    filter = "";
    brief = false;
    await switchTo("thread");
    mf("to").value = "installer";
    mf("to").onchange();
    mf("body").focus();
  });

  function templateChanged() {
    const item = routineData.templates.find(t => t.id === mf("template").value);
    mf("custom").hidden = item.id !== "custom";
    mf("steps").required = !mf("custom").hidden;
    mf("preview").hidden = !mf("custom").hidden;
    mf("preview").replaceChildren(...item.steps.map(text => node("li", text)));
    const when = mf("trigger").value;
    mf("when").hidden = when !== "timer";
    mf("minutes").disabled = mf("when").hidden;
    mf("condition-row").hidden = !["completed", "attention"].includes(when);
  }
  mf("template").onchange = mf("trigger").onchange = templateChanged;
  mf("create").oninput = () => { routineKey = null; };
  mf("create").onsubmit = event => {
    event.preventDefault();
    guarded(async () => {
      const template = mf("template").value, trigger = mf("trigger").value;
      const data = {template, trigger, action:"create", goal:mf("goal").value, key:routineKey ||= crypto.randomUUID()};
      if (trigger === "timer") data.minutes = Number(mf("minutes").value);
      if (!mf("condition-row").hidden) data.condition = mf("condition").value;
      if (template === "custom") {
        if (mf("title").value.trim()) data.title = mf("title").value;
        data.steps = mf("steps").value.split("\n").map(s => s.trim()).filter(Boolean);
      }
      const result = await api("/api/routines", data);
      mf("create").reset();
      mf("new").open = false;
      routineKey = null;
      renderRoutines(result);
      feedback("Routine saved. Review its next step below.");
    });
  };
  mf("check").onclick = () => guarded(async () => {
    renderRoutines(await api("/api/routines", {action:"check"}));
    feedback("Checked new events and due timers.");
  });

  async function demo() {
    await api("/api/routines", {action:"create", key:crypto.randomUUID(), template:"custom",
      goal:"Decide whether the restored copy is safe to promote.", title:"Verify a restore",
      trigger:"rehearsal", steps:[
        "Compare the expected and recovered counts. Which records are missing?",
        "Someone says the restore passed. Check the previous finding against the receipt. What contradicts the claim?",
        "Record the check a reviewer should repeat next time. What result would change the decision?"
      ]});
    await api("/api/workshop/rehearse", {});
    await switchTo("routines");
    feedback("Rehearsal complete. The restore is on hold. Read the evidence, then save your finding.");
  }
  function routineCard(item) {
    const card = node("article", undefined, "mf-card");
    const tag = label(item.status) + " · Cycle " + item.cycle + " · Step " + item.step + " of " + item.total;
    card.append(node("strong", tag), node("h3", item.title), node("p", item.goal));
    const trigger = routineData.triggers.find(t => t.id === item.trigger)?.title;
    card.append(node("small", trigger + (item.condition !== "any" ? " · " + label(item.condition) : "") +
      (item.due ? " · " + new Date(item.due * 1000).toLocaleString() : "")));
    if (item.summary) card.append(node("p", item.summary));
    if (item.source?.sequence) {
      const receipt = item.source.sequence;
      const source = node("details");
      source.append(node("summary", "Inspect receipt #" + receipt));
      source.ontoggle = async () => {
        if (!source.open || source.children.length > 1) return;
        const content = node("p", "Checking the source…");
        source.append(content);
        try {
          const [e] = (await api("/api/manifest?limit=1&before=" + (receipt + 1))).entries;
          if (e?.sequence !== receipt) throw new Error("Source receipt unavailable in Manifest.");
          content.textContent = [label(e.actor), label(e.kind), stamp(e.created)].join(" · ") + "\n" + e.summary;
        } catch (error) { content.textContent = error.message; }
      };
      card.append(source);
    }
    const change = async (action, extra={}) => {
      const data = await api("/api/routines", {action, id:item.id, revision:item.revision, ...extra});
      if (action !== "prepare") drafts.delete(item.id);
      renderRoutines(data);
      if (action === "prepare") await window.oiMissions.open(data.proposal);
    };
    const actions = node("div", undefined, "mf-actions");
    if (item.status === "ready") {
      const preview = node("details");
      preview.append(node("summary", "Preview full prompt"), node("pre", item.prompt));
      card.append(node("p", item.instruction || item.steps[item.step-1], "mf-step"), preview);
      const tools = node("div", undefined, "mf-actions");
      tools.append(button("Draft in chat", () => draft(item.prompt)),
        button("Copy prompt", async () => {
          await navigator.clipboard.writeText(item.prompt);
          feedback("Step prompt copied.");
        }, "text-button"));
      if (activeWatch()) tools.append(button("Draft for installer", async () => {
        if (mf("body").value.trim()) throw new Error("Finish your current Manifest note first.");
        const session = activeWatch();
        filter = "installer";
        brief = false;
        await switchTo("thread");
        if (session !== activeWatch()) throw new Error("The installer changed. Open Watch to check the connection.");
        mf("to").value = "installer";
        mf("kind").value = "handoff";
        noteKey = null;
        draftWatch = session;
        routineDraft = {id:item.id, revision:item.revision};
        const body = mf("body");
        body.value = item.prompt.length <= body.maxLength ? item.prompt : "";
        scope();
        body.focus();
        feedback(body.value ? "Review the handoff. Post to send it to the installer." :
          "The prompt exceeds the note limit. Write a shorter handoff or use Draft in chat.");
      }));
      if (item.workflow && (!item.mission || item.mission.status === "reviewed"))
        tools.append(button("Review mission", () => change("prepare")));
      card.append(tools);
      const end = item.step === item.total;
      const note = node("textarea");
      note.maxLength = 500; note.rows = 2;
      note.placeholder = end ? "One lesson and when it might fail" : "Finding, evidence and any disagreement";
      note.setAttribute("aria-label", end ? "Candidate lesson" : "Step result");
      note.value = drafts.get(item.id) || "";
      note.oninput = () => drafts.set(item.id, note.value);
      card.append(note);
      actions.append(button(end ? "Save lesson" : "Save step", () => change("advance",{note:note.value}), ""));
    }
    if (["ready","waiting"].includes(item.status)) {
      if (item.trigger === "rehearsal" && item.status === "waiting")
        actions.append(button("Run rehearsal", async () => {
          await api("/api/workshop/rehearse", {});
          renderRoutines(await api("/api/routines"));
        }));
      actions.append(button("Stop routine", () => change("stop"), "text-button"));
    } else {
      if (item.lesson_status) card.append(node("small", "Candidate lesson · available for the next cycle"));
      actions.append(button("Repeat", () => change("repeat")));
    }
    card.append(actions);
    return card;
  }
  function renderRoutines(data) {
    routineData = {...data, watching:activeWatch()};
    choose(mf("template"),data.templates.map(t => option(t.title, t.id)));
    choose(mf("trigger"),data.triggers.map(t => option(t.title,t.id)));
    choose(mf("condition"),data.conditions.map(x => option(x === "any" ? "Any mission" : label(x), x)));
    templateChanged();
    const cards = data.items.map(routineCard);
    if (!cards.length) {
      const box = node("div", undefined, "mf-empty");
      box.append(node("h2", "See a trigger in action"),
        node("p", "Run a local restore rehearsal. A missing record opens a three-step review you can repeat."),
        button("Try the restore routine", demo, ""));
      cards.push(box);
    }
    mf("items").replaceChildren(...cards);
  }

  const quote = s => "'" + s.replaceAll("'", "'\\''") + "'";
  function usable(row) {
    const url = new URL(row.url);
    return url.port === location.port && row.expires_at * 1000 > Date.now();
  }
  function grantCard(row) {
    const card = node("article", undefined, "mf-card");
    const name = row.specialist || row.manager;
    const names = row.tools.map(id => grants.tools.find(t => t.id === id)?.name).join(", ");
    const parent = grants.grants.find(g => g.id === row.parent_id);
    card.append(node("strong", label(name)), node("p", names), node("small", row.reason),
      node("small", (parent ? "Via " + label(row.manager) + " · " : "") +
        row.uses + (row.uses === 1 ? " successful read" : " successful reads") + " · Expires " + stamp(row.expires_at)));
    const link = node("details");
    const command = "python3 -m orchestration_interface mcp --url " + quote(row.url) + " --grant " + quote(row.share_file);
    link.append(node("summary", "Connect this MCP client"), node("pre", command),
      node("small", "Run locally. Keep the share file private. These limits apply to this adapter."));
    card.append(usable(row) ? link : node("small", "This share expired or uses a different port. Revoke and grant again."));
    const actions = node("div", undefined, "mf-actions");
    if (usable(row) && (!parent || (row.uses > 0 && parent.tools.length > row.tools.length)))
      actions.append(button(parent ? "Review promotion" : "Delegate", () => {
        mf("manager").value = row.manager;
        configureShare(parent ? row : null);
        mf("grant-form").scrollIntoView({block:"start"});
      }));
    const revoke = button(parent ? "Revoke" : "Revoke team", async () => {
      if (!revoke.dataset.reviewed) {
        revoke.dataset.reviewed = "1";
        revoke.textContent = parent ? "Confirm revoke" : "Confirm revoke for this team";
        return;
      }
      renderAccess(await api("/api/delegation",{action:"revoke", id:row.id, revision:grants.revision}));
      feedback("Access revoked.");
    }, "text-button");
    actions.append(revoke);
    card.append(actions);
    return card;
  }
  function configureShare(promotion = null) {
    const team = grants.teams.find(t => t.manager === mf("manager").value);
    const parent = grants.grants.find(g => !g.parent_id && g.manager === team.manager);
    const roles = team.roles.filter(r => !grants.grants.some(g => g.specialist === r.id) || promotion?.specialist === r.id);
    const opts = roles.map(r => option(r.name + " · " + r.id, r.id));
    opts.unshift(option(parent ? "Choose a specialist" : "Manager only", ""));
    choose(mf("specialist"), opts, promotion?.specialist || "");
    mf("specialist").disabled = Boolean(promotion);
    mf("specialist").required = Boolean(parent);
    mf("ttl").hidden = mf("duration").disabled = Boolean(promotion);
    mf("reason").value = "";
    staged = {action:promotion ? "promote" : parent ? "delegate" : "grant", revision:grants.revision};
    if (promotion) staged.evidence_sequence = promotion.last_read;
    if (parent) staged.id = promotion?.id || parent.id;
    else staged.manager = team.manager;
    const choices = grants.tools.filter(t => !parent || parent.tools.includes(t.id));
    mf("tools").replaceChildren(node("legend", "MCP tools"),...choices.map(t => {
      const line = node("label"), box = node("input"), about = node("span");
      box.type = "checkbox"; box.value = t.id;
      if (promotion?.tools.includes(t.id)) box.disabled = box.checked = true;
      about.append(node("strong", t.read_only === false ? t.name + " · Post to Manifest" : t.name),document.createTextNode(t.description));
      line.append(box, about);
      return line;
    }));
    mf("policy").textContent = promotion ? "Review read #" + promotion.last_read + ". Add a tool and cite the lesson. The old share closes and expiry stays fixed." :
      parent ? "This share cannot outlast its manager." : "Any selected specialist receives the same tools. Delegate separately for fewer tools.";
    mf("authorize").disabled = Boolean(parent && !usable(parent));
    if (mf("authorize").disabled) mf("policy").textContent = "Revoke the old team share before granting new access.";
    mf("authorize").textContent = promotion ? "Approve promotion" : parent ? "Delegate tools" : "Grant access";
  }
  mf("manager").onchange = () => configureShare();
  mf("grant-form").onsubmit = event => {
    event.preventDefault();
    guarded(async () => {
      const body = {...staged, tools:[...mf("tools").querySelectorAll("input:checked")].map(i=>i.value),reason:mf("reason").value};
      if (staged.action !== "promote") {
        body.minutes = Number(mf("duration").value);
        if (mf("specialist").value) body.specialist = mf("specialist").value;
      }
      renderAccess(await api("/api/delegation",body));
      mf("access").scrollTop = 0;
      feedback("Access recorded. Open the share for its local command.");
    });
  };
  mf("refresh-tools").onclick = () => guarded(async () => {
    const data = await api("/api/delegation");
    if (data.revision !== grants.revision || data.grants.length !== grants.grants.length) {
      renderAccess(data);
      feedback("Access changed. Review the current shares before granting tools.");
    } else {
      grants = data;
      renderReads(data);
    }
  });
  function renderAccess(data) {
    grants = data;
    choose(mf("manager"), data.teams.map(t => option(t.name + " · " + t.manager, t.manager)));
    configureShare();
    renderReads(data);
  }
  function renderReads(data) {
    mf("grants").replaceChildren(...data.grants.map(grantCard));
    mf("history").replaceChildren(...data.history.map(h => node("p",
      "#" + h.sequence + " · " + stamp(h.created) + " · " + label(h.action) + " · " + (h.specialist || h.manager) + " · " +
      (h.tool || h.reason || (h.tools || []).join(", ")) + (h.action === "used" ? " · HTTP " + h.status : ""))));
  }
  if (location.hash === "#manifest") open.click();
})();
