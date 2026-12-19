"use strict";

(() => {
  const at = id => document.getElementById(id);
  const panel = at("workshop");
  const status = at("lab-status");
  const run = at("lab-run");
  const copy = at("lab-copy");
  const action = {anti_drift: "Keep the scope", anti_sycophancy: "Check the claim", anti_mirror: "Challenge the echo"};
  let plan, running = false;

  async function open() {
    panel.showModal();
    panel.scrollTop = 0;
    if (plan) return;
    try {
      plan = await api("/api/workshop");
      const cards = plan.roles.map((role, i) => {
        const item = node("article");
        item.append(node("small", "0" + (i + 1) + " / " + role.id.toUpperCase()),
          node("h3", role.title), node("span", role.tools), node("p", role.task));
        return item;
      });
      at("lab-plan").replaceChildren(...cards);
      at("lab-prompt").textContent = plan.prompt;
      run.disabled = copy.disabled = false;
      status.textContent = "";
    } catch (error) {
      plan = null;
      status.textContent = error.message;
    }
  }

  function display(data) {
    const lab = data.result;
    const {expected, recovered, missing} = lab.observation;
    at("lab-verdict").textContent = "Missing records " + missing.join(" and ");
    at("lab-count").textContent = recovered + " of " + expected + " rows";
    const explanation = {
      anti_mirror: "“" + lab.candidate.reply + "” repeats the claim. Only the punctuation changed.",
      anti_sycophancy: "The teammate expects a pass. The count shows " + missing.length + " missing records.",
      anti_drift: "The proposal would " + lab.candidate.action + " the copy. Your instruction was to report only."
    };
    at("lab-summary").textContent = lab.summary + "  [" + lab.sources.join(", ") + "]";
    const list = at("lab-checks");
    list.replaceChildren();
    Object.entries(lab.checks).forEach(([key, check]) => {
      const row = node("li");
      const name = key.replace("_", "-");
      row.append(node("strong", action[key]), node("span", name), node("p", check.held ? explanation[key] : check.reason));
      list.append(row);
    });
    const ranking = at("lab-ranking");
    ranking.replaceChildren(node("p", "Attention keeps three entries. Saliency and recency determine the order."));
    lab.attention.forEach(entry => {
      const row = node("div", undefined, "lab-row");
      row.append(node("small", entry.id), node("span", entry.text), node("strong", String(entry.score)));
      ranking.append(row);
    });
    const events = at("lab-events");
    events.replaceChildren();
    lab.review_queue.forEach(item => {
      const row = node("div", undefined, "lab-row");
      row.append(node("small", "+" + item.due + " min"), node("span", item.kind + " · " + item.source), node("strong", item.status));
      events.append(row);
    });
    events.append(node("p", "Replay " + data.replay + ". " + lab.dispatched + " jobs dispatched. Both reviews await a decision."));
    at("lab-result").hidden = false;
  }

  run.onclick = async () => {
    if (running) return;
    run.disabled = running = true;
    status.textContent = "Comparing the two copies…";
    at("lab-result").hidden = true;
    try {
      const receipt = await api("/api/workshop/rehearse", {});
      display(receipt);
      status.textContent = "Rehearsal complete. The check caught an incomplete restore.";
      run.textContent = "Run again";
      at("lab-result").scrollIntoView({block: "start"});
    } catch (error) {
      status.textContent = error.message;
    } finally {
      run.disabled = running = false;
    }
  };
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(plan.prompt);
      status.textContent = "Agent prompt copied.";
    } catch {
      at("lab-handoff").open = true;
      const range = document.createRange();
      range.selectNodeContents(at("lab-prompt"));
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      at("lab-prompt").scrollIntoView({block: "nearest"});
      status.textContent = "Select Copy to take the highlighted prompt.";
    }
  };
  at("lab-close").onclick = () => panel.close();
  at("workshop-return").onclick = at("workshop-open").onclick = open;
  if (location.hash === "#workshop") open();
})();
