"use strict";

// Setup is independent of chat. Full send needs its own reviewed approval.
(() => {
  const el = id => $(`#${id}`);
  const dialog = el('assembly-dialog');
  const form = el('assembly-form');
  let state = null, plan = null, reviewedRevision = null, busy = false, loaded = false, hostRequest = null, quickReview = false;

  function message(text = '') { el('assembly-error').textContent = el('assembly-advanced-error').textContent = text; }
  function status(text) { el('assembly-status').textContent = text; }
  function sameChoices(left, right) {
    return ['theme', 'intent', 'access', 'folder'].every(key => left?.[key] === right?.[key]);
  }
  function setBusy(value) {
    busy = value;
    for (const control of dialog.querySelectorAll('input, button')) {
      if (!['assembly-close', 'assembly-fleet-stop'].includes(control.id)) control.disabled = value;
    }
    el('assembly-close').disabled = value && Boolean(plan && el('assembly-build').textContent === 'Building…');
    if (!value) {
      el('assembly-review').disabled = !loaded;
      el('onboard-review').disabled = !loaded;
      el('assembly-build').disabled = !loaded || !plan || plan.status !== 'reviewed' || !['Build locally', 'Full send'].includes(plan.choices?.access);
    }
    dialog.setAttribute('aria-busy', String(value));
  }
  function targetFor(choices = state?.choices) {
    if (!state || !choices) return '';
    return `${state.project.replace(/\/$/, '')}/${choices.folder}`;
  }
  el('delivery-form').onsubmit = async event => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.target));
    data.project_id = Number(data.project_id);
    try {
      await api('/api/delivery/bind', data);
      await readState();
      el('delivery-status').textContent = 'Repository bound. Provider connection unverified.';
    } catch (error) { el('delivery-status').textContent = error.message; }
  };
  function showScope() {
    if (!state) return;
    const folder = el('assembly-folder').value.trim();
    const target = targetFor({...state.choices, folder});
    el('assembly-target-preview').textContent = target;
    el('assembly-project').textContent = state.project;
    el('assembly-scope-folder').textContent = folder;
    el('assembly-scope-target').textContent = target;
    el('assembly-scope-policy').textContent = 'Writes stay inside this target tree, apart from private controller state and its ledger.' + (state.choices.access === 'Full send' ? ' Full send also starts a local replica and bounded read-only roster checks after review.' : ' No model starts.');
  }
  let briefDirty = false;
  el('project-brief').addEventListener('input', () => { briefDirty = true; });
  function applyState(value) {
    if (!value?.choices || typeof value.project !== 'string' || !Number.isInteger(value.revision)) {
      throw new Error('Setup settings are unavailable. Close and reopen setup to try again.');
    }
    if (state && value.revision < state.revision) return;
    state = value;
    el('delivery-current').textContent = Object.entries(value.delivery || {}).map(([lane,v]) => lane + ' · ' + v.origin + '/' + v.project_id + ' · ' + v.branch).join(' / ') || 'No repositories bound.';
    loaded = true;
    document.body.dataset.theme = ['Sage', 'Amber', 'Violet'].includes(value.choices.theme) ? value.choices.theme : 'Sage';
    for (const key of ['theme', 'intent', 'access']) {
      const control = [...form.querySelectorAll(`[name="assembly_${key}"]`)].find(input => input.value === value.choices[key]);
      if (control) control.checked = true;
    }
    el('assembly-folder').value = value.choices.folder;
    if (!briefDirty) el('project-brief').value = value.brief || '';
    showScope();
  }
  async function readState() {
    const value = await api('/api/assembly');
    applyState(value);
    return value;
  }
  function formView() {
    plan = null;
    reviewedRevision = null;
    el('assembly-title').textContent = 'Launch workspace';
    el('onboard-form').hidden = false;
    el('assembly-advanced').hidden = false;
    el('assembly-plan').hidden = true;
    form.hidden = false;
    const latest = state?.latest;
    el('assembly-rollcall-progress').hidden = state?.choices.access !== 'Full send';
    status(latest?.status === 'verified' ? 'Last build verified.' : latest?.status === 'failed' || latest?.status === 'uncertain' ? 'Last build needs review.' : '');
  }
  async function openSetup() {
    if (busy) return;
    briefDirty = false;
    message();
    loaded = false;
    plan = null;
    quickReview = false;
    viewDialog(el('assembly-advanced')).close();
    el('assembly-advanced').hidden = false;
    el('onboard-form').hidden = false;
    form.hidden = false;
    el('assembly-plan').hidden = true;
    status('Loading your saved settings…');
    dialog.showModal();
    setBusy(true);
    try {
      await api('/api/assembly/open', {});
      await readState();
      formView();
    } catch (error) { message(error.message); status('Setup is unavailable. Your conversation is still here.'); }
    finally { setBusy(false); }
  }
  async function persist(key, value) {
    const response = await api('/api/assembly/choice', {key, value, revision: state.revision});
    applyState({...state, choices: response.choices, revision: response.revision});
    plan = null;
    reviewedRevision = null;
  }
  async function choose(key, value) {
    if (busy || !loaded || state.choices[key] === value) return;
    setBusy(true);
    message();
    status('Saving your choice…');
    try { await persist(key, value); status('Saved.'); }
    catch (error) {
      message(error.message);
      try { await readState(); } catch (_) { loaded = false; }
      status('Review the current settings before continuing.');
    } finally { setBusy(false); }
  }
  function entryText(value) {
    if (typeof value === 'string') return {title: value, detail: ''};
    return {title: String(value?.name || value?.title || value?.label || value?.role || value?.id || 'Configured item'), detail: String(value?.description || value?.summary || value?.purpose || value?.intent || value?.contract || '')};
  }
  function catalogEntry(value, tag = 'div') {
    const text = entryText(value);
    const item = node(tag, undefined, 'assembly-entry');
    item.append(node('strong', text.title));
    if (text.detail) item.append(node('p', text.detail));
    if (value && typeof value === 'object') {
      const states = {future: 'Future contract', human: 'Human decision', pilot: 'Pilot contract', ready: 'Ready to propose', blocked: 'Blocked'};
      const stateText = [states[value.state] || value.state, value.implemented === false ? 'Not implemented' : ''].filter(Boolean).join(' · ');
      if (stateText) item.append(node('p', stateText, 'form-footnote'));
      for (const [key, label] of [['acceptance', 'Acceptance checks'], ['depends_on', 'Dependencies'], ['limits', 'Role limits']]) {
        if (!Array.isArray(value[key]) || !value[key].length) continue;
        const list = node('ul');
        list.append(...value[key].map(text => node('li', String(text))));
        item.append(detailButton(label, list));
      }
    }
    return item;
  }
  function renderCatalog() {
    const catalog = state?.catalog || {};
    el('assembly-roles').replaceChildren(...(catalog.roles || []).map(value => catalogEntry(value)));
    el('assembly-tasks').replaceChildren(...(catalog.tasks || []).map(value => catalogEntry(value, 'li')));
    el('assembly-specialties').replaceChildren(...(catalog.specialty_contracts || []).map(value => catalogEntry(value)));
    if (!catalog.roles?.length) el('assembly-roles').append(node('p', 'No roles configured.', 'form-footnote'));
    if (!catalog.tasks?.length) el('assembly-tasks').append(node('li', 'No tasks configured.'));
    if (!catalog.specialty_contracts?.length) el('assembly-specialties').append(node('p', 'No specialty contracts configured.', 'form-footnote'));
  }
  async function showReceipts() {
    if (!plan?.id || !viewDialog(el('assembly-evidence')).open) return;
    const id = plan.id;
    const list = el('assembly-receipts');
    try {
      const rows = await api('/api/assembly/receipts?id=' + encodeURIComponent(id));
      if (plan?.id !== id) return;
      list.replaceChildren(...rows.map(row => {
        const action = row.kind.replace(/^assembly\./, '').replaceAll('.', ' ');
        const data = row.payload || {};
        const context = [data.generation, data.args?.[0]].filter(Boolean).join(' · ');
        const item = node('li');
        const label = [row.sequence, action, context].filter(Boolean).join(' · ');
        item.append(detailButton(label, node('pre', JSON.stringify(data, null, 2))));
        return item;
      }));
    } catch (error) { list.replaceChildren(node('li', error.message)); }
  }
  el('assembly-evidence').addEventListener('viewopen', showReceipts);
  function renderPlan(value) {
    if (!value?.id || !value.choices || typeof value.project !== 'string') throw new Error('The server did not return a complete setup review. Review again before building.');
    plan = value;
    el('onboard-form').hidden = true;
    viewDialog(el('assembly-advanced')).close();
    el('assembly-advanced').hidden = true;
    form.hidden = true;
    el('assembly-plan').hidden = false;
    el('assembly-title').textContent = quickReview ? 'Review launch' : 'Review your setup';
    el('assembly-frozen-target').textContent = value.project;
    el('assembly-frozen-rights').textContent = value.choices.access;
    el('assembly-frozen-intent').textContent = value.choices.intent;
    const fullSend = value.choices.access === 'Full send';
    el('assembly-analysis-scope').hidden = !value.analysis_scope;
    const analysisScope = value.analysis_scope;
    const scopeParts = analysisScope && typeof analysisScope === 'object' && !Array.isArray(analysisScope) ? [analysisScope.project, analysisScope.host, analysisScope.tools, Array.isArray(analysisScope.kinds) ? 'Covers ' + analysisScope.kinds.map(kind => ({host: 'host facts', toolchain: 'toolchain', project_git: 'project Git', role_catalog: 'role contracts', services: 'service metadata', delivery: 'delivery bindings'}[kind] || kind)).join(', ') : '', Number.isFinite(analysisScope.max_seconds) ? `Read-only baseline: ${analysisScope.max_seconds}s.` : ''].filter(Boolean).join(' · ') : scopeText(analysisScope);
    el('assembly-analysis-scope').textContent = analysisScope ? 'Role analysis scope · ' + scopeParts : '';
    el('onboard-improvement').hidden = !value.local_improvement;
    el('assembly-boundary').textContent = value.choices.access === 'Plan only' ? 'Plan only. This review creates no starter files and starts no model.' : 'Only this exact target tree may receive starter files. Private controller state and its ledger are stored separately.' + (fullSend ? '' : ' No model starts.');
    el('assembly-full-send-review').hidden = !fullSend;
    el('assembly-full-send-estimate').hidden = !fullSend;
    el('assembly-full-send-limits').hidden = !fullSend;
    const estimate = value.estimate || {}, limits = value.full_send || {};
    const amount = number => Number.isFinite(number) ? number.toLocaleString(undefined, {maximumFractionDigits: 3}) : null;
    el('assembly-full-send-estimate').textContent = estimate.unit === 'credits' && amount(estimate.low) !== null && amount(estimate.high) !== null ? `Estimated ${amount(estimate.low)}–${amount(estimate.high)} credits${amount(estimate.optional_escalation) !== null ? ` · one escalation ~${amount(estimate.optional_escalation)} extra` : ''}` : 'Credit estimate unavailable.';
    el('assembly-full-send-limits').textContent = Number.isInteger(limits.max_active_agents) && Number.isFinite(limits.max_seconds) && Number.isInteger(limits.max_escalations) ? `${limits.max_active_agents} concurrent · ${amount(limits.max_seconds / 60)} min · ${limits.max_escalations === 1 ? 'one escalation' : limits.max_escalations + ' escalations'}${Number.isInteger(estimate.model_turns) ? ' · ' + estimate.model_turns + ' model turns' : ''}` : 'Roster limits unavailable.';
    el('assembly-rollcall-progress').hidden = !fullSend;
    el('assembly-team-note').textContent = fullSend ? 'Roles are checked in bounded read-only rounds. The board shows observed status.' : 'Configured roles and tasks. No model is started by this setup.';
    const labels = {reviewed: value.choices.access === 'Plan only' ? 'Plan saved.' : '', verified: 'Local setup verified.', failed: 'Build failed. Review the details before trying again.', uncertain: 'Build outcome uncertain. Check the recorded result before trying again.', building: 'Building…', stale: 'Settings changed. Review again.'};
    el('assembly-plan-status').textContent = labels[value.status] || `Setup status: ${value.status || 'unavailable'}`;
    el('assembly-build').hidden = !['Build locally', 'Full send'].includes(value.choices.access) || value.status !== 'reviewed';
    el('assembly-build').textContent = quickReview ? 'Launch' : fullSend ? 'Full send' : 'Build starter';
    el('assembly-edit').textContent = ['failed', 'uncertain', 'stale'].includes(value.status) ? 'Review current setup' : 'Edit setup';
    el('assembly-result').hidden = !value.result;
    el('assembly-result-summary').textContent = value.result?.summary || '';
    el('assembly-result-seed').textContent = value.result?.seed || 'Not reported';
    el('assembly-result-candidate').textContent = value.result?.candidate || 'Not reported';
    renderCatalog();
    showReceipts();
    status('');
  }

  function scopeText(value) {
    if (Array.isArray(value)) return value.map(scopeText).join('; ');
    if (value && typeof value === 'object') return Object.entries(value).map(([key, item]) => key.replaceAll('_', ' ') + ': ' + scopeText(item)).join('; ');
    return value == null ? '' : String(value);
  }
  el('onboard-form').addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !loaded || !event.target.reportValidity()) return;
    setBusy(true);
    message();
    status('Preparing the exact launch review…');
    try {
      const value = await api('/api/onboard/review', {name: el('onboard-name').value.trim()});
      if (!value.analysis_scope || !scopeText(value.analysis_scope).trim() || !Number.isFinite(value.estimate?.low) || !Number.isFinite(value.estimate?.high)) throw new Error('The launch review did not include its analysis scope and cost. Use Advanced to review manual setup.');
      await readState();
      reviewedRevision = value.revision ?? state.revision;
      quickReview = true;
      renderPlan(value);
      status('Review the target, role analysis, time and cost before Launch.');
    } catch (error) {
      plan = null;
      message('Quick launch is unavailable on this instance. Advanced setup and chat remain available. ' + error.message);
      status('Nothing launched.');
    } finally { setBusy(false); }
  });

  el('assembly-open').addEventListener('click', openSetup);
  el('assembly-close').addEventListener('click', () => { if (!el('assembly-close').disabled) dialog.close(); });
  dialog.addEventListener('cancel', event => { if (el('assembly-close').disabled) event.preventDefault(); });
  el('assembly-scope-detail').addEventListener('viewopen', showScope);
  for (const key of ['theme', 'intent', 'access']) {
    for (const input of form.querySelectorAll(`[name="assembly_${key}"]`)) {
      input.addEventListener('change', async () => { if (input.checked) await choose(key, input.value); });
    }
  }
  el('assembly-folder').addEventListener('input', showScope);
  el('assembly-folder').addEventListener('change', async () => {
    if (el('assembly-folder').checkValidity()) await choose('folder', el('assembly-folder').value.trim());
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !loaded || !form.reportValidity()) return;
    setBusy(true);
    quickReview = false;
    message();
    status('Preparing your exact review…');
    try {
      if (briefDirty) { await api('/api/project/brief', {text: el('project-brief').value}); briefDirty = false; }
      const folder = el('assembly-folder').value.trim();
      if (folder !== state.choices.folder) await persist('folder', folder);
      // Consult the server again, including after stale choices or a page refresh.
      await readState();
      const value = await api('/api/assembly/review', {revision: state.revision});
      reviewedRevision = state.revision;
      renderPlan(value);
    } catch (error) {
      plan = null;
      message(error.message);
      status('No build started. Review the current settings and try again.');
      try { await readState(); } catch (_) { loaded = false; }
    } finally { setBusy(false); }
  });
  el('assembly-edit').addEventListener('click', async () => {
    if (busy) return;
    setBusy(true);
    message();
    try {
      await readState(); formView();
      if (!quickReview) showView(el('assembly-advanced'));
    }
    catch (error) { message(error.message); plan = null; loaded = false; }
    finally { setBusy(false); }
  });
  el('assembly-host-request').addEventListener('click', async () => {
    if (busy) return;
    setBusy(true);
    message();
    hostRequest = null;
    el('assembly-host-permission').hidden = true;
    el('assembly-host-observations').hidden = true;
    el('assembly-host-status').textContent = 'Preparing the one-time request…';
    try {
      const request = await api('/api/assembly/host-request', {});
      const exactFacts = ['OS family', 'CPU architecture', 'Logical CPUs'];
      if (!request.id || request.status !== 'requested' || !Array.isArray(request.facts) || request.facts.length !== exactFacts.length || !exactFacts.every((fact, i) => request.facts[i] === fact)) throw new Error('The request does not match these three host facts. No read was allowed.');
      hostRequest = request.id;
      el('assembly-host-facts').replaceChildren(...request.facts.map(fact => node('li', fact)));
      el('assembly-host-permission').hidden = false;
      el('assembly-host-status').textContent = 'Awaiting your permission. These exact facts will be read once.';
    } catch (error) { message(error.message); el('assembly-host-status').textContent = 'No host read was allowed.'; }
    finally { setBusy(false); }
  });
  el('assembly-host-allow').addEventListener('click', async () => {
    if (busy || !hostRequest) return;
    const id = hostRequest;
    hostRequest = null;
    setBusy(true);
    message();
    el('assembly-host-permission').hidden = true;
    el('assembly-host-status').textContent = 'Reading the approved facts once…';
    try {
      const response = await api('/api/assembly/host-read', {id});
      if (response.id !== id || response.status !== 'observed' || !response.observations) throw new Error('The host read did not return a verified response. It will not be retried automatically.');
      const rows = [['OS family', 'os_family'], ['CPU architecture', 'cpu_architecture'], ['Logical CPUs', 'logical_cpus']];
      const details = el('assembly-host-observations');
      details.replaceChildren(...rows.flatMap(([label, key]) => [node('dt', label), node('dd', String(response.observations[key] ?? 'Not reported'))]));
      details.hidden = false;
      el('assembly-host-status').textContent = 'Read complete. This permission has been used.';
    } catch (error) { message(error.message); el('assembly-host-status').textContent = 'Outcome unavailable. This permission will not be retried automatically.'; }
    finally { setBusy(false); }
  });
  el('assembly-build').addEventListener('click', async () => {
    if (busy || !plan || plan.status !== 'reviewed' || !['Build locally', 'Full send'].includes(plan.choices.access)) return;
    const frozen = plan, revision = reviewedRevision;
    setBusy(true);
    el('assembly-build').textContent = 'Building…';
    el('assembly-close').disabled = true;
    el('assembly-rollcall-progress').hidden = frozen.choices.access !== 'Full send';
    message();
    try {
      const fresh = await readState();
      if (fresh.revision !== revision || fresh.latest?.id !== frozen.id || fresh.latest?.status !== 'reviewed' || fresh.latest?.project !== frozen.project || fresh.latest?.template_digest !== frozen.template_digest || !sameChoices(fresh.choices, frozen.choices) || !sameChoices(fresh.latest?.choices, frozen.choices)) {
        formView();
        throw new Error('Setup changed or this review is no longer buildable. Review the current choices again.');
      }
      const refreshReceipts = setInterval(showReceipts, 400);
      const refreshBoard = setInterval(() => window.oiFleetBoard.refresh(), 750);
      try { renderPlan(await api('/api/assembly/build', {id: frozen.id})); }
      finally { clearInterval(refreshReceipts); clearInterval(refreshBoard); await window.oiFleetBoard.refresh(); }
      status(plan.choices.access === 'Full send' ? 'Local setup returned. Check the observed roster and replica status.' : plan.status === 'verified' ? 'Starter created. File verification passed; no model was started.' : 'Build returned a recorded result.');
    } catch (error) {
      plan = null;
      message(error.message);
      status('No automatic retry. Checking the recorded outcome…');
      try {
        const fresh = await readState();
        if (fresh.latest && fresh.latest.id === frozen.id && fresh.latest.status !== 'reviewed') renderPlan(fresh.latest);
        else { formView(); status('Review the current settings before another build.'); }
      } catch (_) { loaded = false; status('Controller unreachable. Reopen setup to check the outcome before retrying.'); }
    } finally {
      el('assembly-build').textContent = quickReview ? 'Launch' : plan?.choices.access === 'Full send' ? 'Full send' : 'Build starter';
      el('assembly-close').disabled = false;
      setBusy(false);
    }
  });

  // Restore only saved preferences; opening, review and building need user actions.
  readState().catch(() => { loaded = false; });
})();
