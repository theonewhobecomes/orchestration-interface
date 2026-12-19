"use strict";

(() => {
  const el = id => document.getElementById(id);
  const dialog = el('performance-dialog'), open = el('performance-open');
  if (!dialog || !open) return;
  const preview = document.querySelector('meta[name="oi-preview"]')?.content === 'true';
  let snapshot = null, pending = null, timer = null, mutating = false;
  const routeDrafts = new Map(), holdDrafts = new Map();
  const feedback = document.createElement('p'); feedback.id = 'performance-action-status'; feedback.setAttribute('role', 'status');
  el('performance-error').before(feedback);
  const count = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
  const integer = value => Number.isInteger(value) && value >= 0 ? String(value) : 'Not reported';
  const admitted = value => count(value.admitted) !== null ? value.admitted
    : Array.isArray(value.admissions) ? value.admissions.filter(row => row.status === 'admitted').length : null;
  const duration = value => count(value) === null ? 'Not observed' : `${value < 10 ? value.toFixed(2) : value.toFixed(1)} s`;
  const timestamp = value => {
    if (count(value) === null || value === 0) return 'Not reported';
    const date = new Date(value * 1000);
    return Number.isNaN(date.getTime()) ? 'Not reported' : date.toISOString().replace('T', ' ').replace(/\.\d{3}Z$/, ' UTC');
  };
  const make = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = String(text);
    if (className) node.className = className;
    return node;
  };
  const metric = (list, label, value) => list.append(make('dt', label), make('dd', value));
  const heading = (target, title, description) => {
    target.replaceChildren(make('h3', title));
    if (description) target.append(make('p', description, 'performance-note'));
  };
  const routeIdle = value => value?.management?.route_capacity_allowed === false ? false
    : value?.global?.active === 0 && value?.global?.queued === 0 && !value.workflow
      && !Object.values(value.legacy_exclusive || {}).some(Boolean) && !(value.holds || value.quarantines || []).length;
  const highestLimit = value => value?.management?.max_concurrency ?? 8;
  const validLimit = value => Number.isInteger(Number(value)) && Number(value) >= 1 && Number(value) <= highestLimit(snapshot);
  function disableManagement() {
    for (const input of dialog.querySelectorAll('[data-performance-control]')) input.disabled = mutating;
    for (const button of dialog.querySelectorAll('[data-management-action]')) {
      button.disabled = mutating || Boolean(pending) || (button.dataset.managementAction === 'capacity' && !routeIdle(snapshot))
        || (button.dataset.managementAction === 'reconcile' && !button.checkReady());
    }
    el('performance-refresh').disabled = mutating || Boolean(pending);
  }
  async function mutation(path, payload, success, recorded) {
    if (mutating || pending || preview) return;
    mutating = true; clearTimeout(timer); disableManagement(); feedback.dataset.state = 'pending'; feedback.textContent = 'Recording this explicit choice…';
    try {
      const prefix = location.pathname.match(/^\/p\/[^/]+/)?.[0] || '';
      const response = await fetch(prefix + path, {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-OI-Token': document.querySelector('meta[name="oi-token"]').content},
        body: JSON.stringify(payload)});
      if (!response.ok) throw new Error(`The choice was not recorded (HTTP ${response.status}). Refresh and review before trying again.`);
      await response.json(); recorded();
      mutating = false; await refresh(); feedback.dataset.state = 'success'; feedback.textContent = success;
    } catch (error) {
      feedback.dataset.state = 'error'; feedback.textContent = error.message.startsWith('The choice ') ? error.message : 'No successful confirmation was received. Refresh the evidence before another change.';
    } finally { mutating = false; disableManagement(); schedule(); }
  }
  function capacityEditor(route, value) {
    if (preview) return null;
    const controller = !route;
    const identity = controller ? '@controller' : route.id || route.route_id;
    const current = controller ? value.global?.hard_limit : route.max_concurrency ?? route.hard_limit ?? route.resource_hard_limit;
    const limit = highestLimit(value);
    if (!Number.isInteger(current) || current < 1 || current > limit) return null;
    let draft = routeDrafts.get(identity);
    if (!draft) { draft = {value: String(current), reviewed: null, current}; routeDrafts.set(identity, draft); }
    if (draft.current !== current) { draft.current = current; draft.value = String(current); draft.reviewed = null; }
    const editor = make('details', undefined, 'performance-management'); editor.dataset.expansion = 'capacity:' + identity;
    const explain = controller
      ? 'Shared by all projects on this controller. Each provider route and mission keeps its own limit. Higher concurrency can increase usage and memory pressure.'
      : 'This changes only this route. Its model, endpoint and credentials stay configured.';
    editor.append(make('summary', controller ? 'Controller capacity' : 'Future route capacity'), make('p', explain, 'performance-note'));
    if (!routeIdle(value)) editor.append(make('p', 'Capacity changes wait until all active, held and queued controller work has finished.', 'performance-attention'));
    const form = make('form', undefined, 'performance-capacity-form'), label = make('label', 'Concurrent requests (1–' + limit + ')');
    const input = make('input'); input.type = 'number'; input.min = '1'; input.max = String(limit); input.step = '1'; input.required = true;
    input.value = draft.value; input.dataset.performanceControl = 'capacity:' + identity;
    label.append(input); form.append(label);
    const review = make('button', 'Review future capacity'); review.type = 'submit'; review.dataset.managementAction = 'capacity'; form.append(review);
    const confirmation = make('section', undefined, 'performance-capacity-review');
    const save = make('button', 'Save future capacity'); save.type = 'button'; save.dataset.managementAction = 'capacity';
    const showReview = () => {
      confirmation.replaceChildren(); confirmation.hidden = draft.reviewed === null;
      const label = controller ? 'All projects' : 'Route ' + identity;
      if (draft.reviewed !== null) confirmation.append(make('p', `${label} · ${current} → ${draft.reviewed}. Existing proposals need a fresh review. Saving starts no work.`), save);
    };
    input.oninput = () => { draft.value = input.value; draft.reviewed = null; showReview(); };
    form.onsubmit = event => {
      event.preventDefault();
      if (mutating || !routeIdle(snapshot) || !form.reportValidity() || !validLimit(input.value)) return;
      draft.reviewed = Number(input.value); showReview(); disableManagement();
    };
    save.onclick = () => {
      if (mutating || !routeIdle(snapshot) || draft.reviewed === null || !validLimit(draft.reviewed)) return;
      if (controller) {
        mutation('/api/performance/controller-capacity', {previous: current, max_concurrency: draft.reviewed},
          'Controller capacity saved. Review your route limits and mission before running.', () => routeDrafts.delete(identity));
        return;
      }
      mutation('/api/performance/route-capacity', {route_id: identity, max_concurrency: draft.reviewed},
        'Future route capacity saved. Existing proposals need a fresh review. No work was started.', () => routeDrafts.delete(identity));
    };
    showReview(); editor.append(form, confirmation); return editor;
  }
  function reconciliation(hold) {
    if (preview) return null;
    const identity = hold.receipt_id || hold.id;
    if (!identity) return null;
    let draft = holdDrafts.get(identity);
    if (!draft) { draft = {note: '', confirmed: false}; holdDrafts.set(identity, draft); }
    const form = make('form', undefined, 'performance-management performance-reconcile'); form.dataset.receipt = identity;
    form.append(make('p', 'This records your assertion that the provider request ended. Automatic physical terminal proof remains unverified; no old output is accepted or replayed.', 'performance-note'));
    const label = make('label', 'What did you check at the provider?'), note = make('textarea');
    note.rows = 2; note.minLength = 3; note.maxLength = 2000; note.required = true; note.value = draft.note;
    note.dataset.performanceControl = 'hold-note:' + identity; label.append(note); form.append(label);
    const consent = make('label', undefined, 'performance-confirm'), check = make('input'); check.type = 'checkbox'; check.checked = draft.confirmed;
    check.dataset.performanceControl = 'hold-confirm:' + identity;
    consent.append(check, make('span', 'I confirmed this request ended at the provider; release its held local capacity.'));
    const submit = make('button', 'Record owner assertion and release hold'); submit.type = 'submit'; submit.dataset.managementAction = 'reconcile';
    submit.checkReady = () => check.checked && note.value.trim().length >= 3 && note.value.trim().length <= 2000;
    note.oninput = () => { draft.note = note.value; disableManagement(); };
    check.onchange = () => { draft.confirmed = check.checked; disableManagement(); };
    form.onsubmit = event => {
      event.preventDefault();
      if (mutating || !submit.checkReady() || !form.reportValidity()) return;
      mutation('/api/performance/reconcile', {receipt_id: identity, evidence: {note: note.value.trim()}, owner_confirmed: true},
        'Owner assertion recorded and held local capacity released. Physical terminal proof remains unverified; no old output was accepted or replayed.', () => holdDrafts.delete(identity));
    };
    form.append(consent, submit); return form;
  }
  function capacityCard(title, value) {
    const card = make('article', undefined, 'performance-capacity-card');
    card.append(make('h3', title), make('p', `${integer(value.active)} request slots in use · ${integer(value.queued)} waiting`, 'performance-occupancy'));
    const limits = make('dl', undefined, 'performance-metrics');
    metric(limits, 'Effective limit', integer(value.effective_limit));
    metric(limits, 'Hard limit', integer(value.hard_limit));
    metric(limits, 'Admitted requests', integer(admitted(value)));
    metric(limits, 'Provider requests in flight', integer(value.provider_inflight));
    metric(limits, 'Uncertain holds', integer(value.quarantined));
    card.append(limits);
    return card;
  }
  function render(value) {
    const expanded = new Set(Array.from(dialog.querySelectorAll('details[data-expansion][open]'), node => node.dataset.expansion));
    const focused = document.activeElement?.dataset.performanceControl;
    const selection = document.activeElement?.tagName === 'TEXTAREA' ? [document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;
    const all = value.global || {}, workspace = value.workspace || {};
    const active = count(all.active), waiting = count(all.queued);
    open.textContent = dialog.open && active !== null && waiting !== null ? `Operations · ${active} in use · ${waiting} waiting` : 'Operations';
    open.dataset.stale = 'false';
    open.title = `Last observation ${timestamp(value.observed_at)}`;
    el('performance-observed').textContent = `Observed ${timestamp(value.observed_at)}`;
    el('performance-summary').textContent = 'Request admission stays inside the reviewed workspace and provider limits.';
    const total = capacityCard('Controller total', all);
    if (value.management?.max_concurrency) {
      const editor = capacityEditor(null, value);
      if (editor) total.append(editor);
    }
    el('performance-capacity').replaceChildren(total, capacityCard('This workspace', workspace));
    const routes = el('performance-routes');
    heading(routes, 'Provider routes', 'Active requests may still be awaiting a provider response. The receipt establishes whether generation was observed.');
    if (!Array.isArray(value.routes) || !value.routes.length) routes.append(make('p', 'No route observations are available.'));
    for (const route of (value.routes || []).slice(0, 32)) {
      const identity = route.id || route.route_id;
      const waiting = count(route.queued) !== null && count(route.waiting_global) !== null ? route.queued + route.waiting_global : route.queued;
      const card = make('article', undefined, 'performance-route');
      card.dataset.route = identity;
      card.append(make('h4', `${route.provider || 'Provider not reported'} · ${route.model || 'Model not reported'}`),
        make('p', `${identity} · priority ${route.priority || 'per request'}`, 'performance-note'),
        make('p', `${integer(route.active)} occupied · ${integer(waiting)} waiting · effective ${integer(route.effective_limit)} / hard ${integer(route.hard_limit ?? route.resource_hard_limit)}`));
      if (Array.isArray(route.alias_route_ids) && route.alias_route_ids.length > 1) card.append(make('p', 'These route aliases share a resource limit: ' + route.alias_route_ids.join(', '), 'performance-note'));
      if (count(route.backoff_until) !== null && route.backoff_until > value.observed_at) card.append(make('p', `Backoff until ${timestamp(route.backoff_until)}`, 'performance-attention'));
      else if (count(route.cooldown_remaining_seconds) !== null && route.cooldown_remaining_seconds > 0) card.append(make('p', `Observed backoff remaining ${duration(route.cooldown_remaining_seconds)}`, 'performance-attention'));
      const details = make('details'), metrics = make('dl', undefined, 'performance-metrics'); details.dataset.expansion = 'timing:' + identity;
      details.append(make('summary', 'Timing and admission changes'));
      const selection = route.selection || {};
      if (selection.default === true) details.append(make('p', 'Default route when no role or team selector matches.', 'performance-note'));
      if (Array.isArray(selection.role_ids) && selection.role_ids.length) details.append(make('p', 'Exact role selectors: ' + selection.role_ids.join(', '), 'performance-note'));
      if (Array.isArray(selection.team_ids) && selection.team_ids.length) details.append(make('p', 'Team selectors: ' + selection.team_ids.join(', '), 'performance-note'));
      metric(metrics, 'Adaptive admission', route.adaptive === true ? 'Enabled within the hard limit' : route.adaptive === false ? 'Disabled' : 'Not reported');
      metric(metrics, 'Admitted requests', integer(route.admitted));
      metric(metrics, 'Provider requests in flight', integer(route.provider_inflight));
      metric(metrics, 'Uncertain holds', integer(route.quarantined));
      metric(metrics, 'Waiting for route capacity', integer(route.queued));
      metric(metrics, 'Waiting for shared capacity', integer(route.waiting_global));
      metric(metrics, 'Observed wait (p50)', duration(route.wait_seconds ?? route.wait_p50_seconds));
      metric(metrics, 'Observed wait (p95)', duration(route.wait_p95_seconds));
      metric(metrics, 'Oldest wait', duration(route.oldest_wait_seconds));
      metric(metrics, 'Capacity occupancy (p50)', duration(route.occupancy_p50_seconds ?? route.duration_p50_seconds));
      metric(metrics, 'Capacity occupancy (p95)', duration(route.occupancy_p95_seconds ?? route.duration_p95_seconds));
      metric(metrics, 'Observed request duration (p50)', duration(route.provider_request_p50_seconds ?? route.latency_seconds));
      metric(metrics, 'Observed request duration (p95)', duration(route.provider_request_p95_seconds));
      metric(metrics, 'Quarantine hold (p50)', duration(route.quarantine_hold_p50_seconds));
      metric(metrics, 'Quarantine hold (p95)', duration(route.quarantine_hold_p95_seconds));
      metric(metrics, 'Error rate', count(route.error_rate) === null ? 'Not observed' : `${(route.error_rate * 100).toFixed(1)}%`);
      metric(metrics, 'Recorded failures', integer(route.failures));
      metric(metrics, 'Rate limits', integer(route.rate_limited));
      const scaling = route.scaling || {};
      metric(metrics, 'Admission reason', scaling.reason || 'Not reported');
      metric(metrics, 'Changed at', timestamp(scaling.changed_at));
      details.append(metrics); card.append(details);
      const editor = capacityEditor(route, value); if (editor) card.append(editor);
      routes.append(card);
    }
    const requests = el('performance-requests');
    heading(requests, 'Installation requests', 'Each request keeps its selected workflow priority. This view includes capacity used by other projects in this installation.');
    if (!Array.isArray(value.requests) || !value.requests.length) requests.append(make('p', 'No requests are currently recorded in flight or waiting.'));
    for (const request of (value.requests || []).slice(0, 60)) {
      const context = request.request || request;
      const row = make('article', undefined, 'performance-request');
      row.dataset.request = request.id;
      const states = {queued: 'Waiting for request capacity', waiting_global: 'Waiting for shared capacity', admitted: 'Admitted · provider not confirmed',
        provider_inflight: 'Provider request in flight', quarantined: 'Held · outcome uncertain'};
      row.append(make('strong', `${context.role_id || request.id} · ${request.priority || 'Not reported'}`),
        make('p', `${states[request.status] || request.status || 'Status not reported'} · route ${context.route_id || 'Not reported'}`, 'performance-note'));
      const details = make('details'); details.dataset.expansion = 'request:' + request.id; details.append(make('summary', 'Request identity and timing'));
      const metrics = make('dl', undefined, 'performance-metrics');
      metric(metrics, 'Request', request.id);
      if (context.project_id || request.project_id) metric(metrics, 'Project', context.project_id || request.project_id);
      metric(metrics, 'Workflow', request.workflow_id || context.workflow || context.run_id || 'Not reported');
      metric(metrics, 'Effective scheduling priority', request.effective_priority || 'Not reported');
      metric(metrics, 'Observed wait', duration(request.wait_seconds));
      metric(metrics, 'Capacity occupancy', duration(request.duration_seconds));
      metric(metrics, 'Elapsed provider request', duration(request.provider_request_seconds));
      metric(metrics, 'Quarantine hold', duration(request.quarantine_held_seconds));
      metric(metrics, 'Queued at', timestamp(request.queued_at));
      metric(metrics, 'Started at', timestamp(request.started_at));
      details.append(metrics); row.append(details); requests.append(row);
    }
    const holds = value.holds || value.quarantines || [];
    if (Array.isArray(holds) && holds.length) {
      requests.append(make('h4', 'Unresolved provider capacity'));
      for (const hold of holds.slice(0, 40)) {
        const row = make('article', undefined, 'performance-request');
        const quarantined = hold.state === 'quarantined' || (value.requests || []).some(request => request.receipt_id === hold.receipt_id && request.status === 'quarantined');
        row.append(make('strong', hold.receipt_id || hold.id || 'Receipt not reported'),
          make('p', `${hold.provider || 'Provider not reported'} · ${hold.model || 'Model not reported'} · ${quarantined ? 'held after an uncertain outcome' : 'provider request in flight'}`, 'performance-note'));
        if (hold.project_id) row.append(make('p', `Project ${hold.project_id}`, 'performance-note'));
        if (quarantined) { const form = reconciliation(hold); if (form) row.append(form); }
        requests.append(row);
      }
    }
    const intents = el('performance-intents');
    heading(intents, 'Unapproved workflow follow-ups', 'These are future proposals. They are separate from inference requests waiting for capacity.');
    if (!Array.isArray(value.queued_intents) || !value.queued_intents.length) intents.append(make('p', 'No unapproved follow-ups are waiting.'));
    for (const intent of (value.queued_intents || []).slice(0, 40)) {
      const row = make('article', undefined, 'performance-request');
      row.append(make('strong', intent.workflow || 'Workflow not reported'), make('p', `${intent.id} · unapproved · ${timestamp(intent.created_at)}`, 'performance-note'));
      intents.append(row);
    }
    const policy = value.policy || {}, safePolicy = {};
    for (const key of ['strategy', 'priority_classes', 'priority_weights', 'aging_seconds', 'adaptive_enabled', 'minimum_samples',
      'latency_target_seconds', 'global_hard_limit', 'workspace_hard_limit', 'revision', 'changed_at', 'requires_review',
      'priority_selection', 'fairness', 'admission', 'routing', 'adaptive', 'unknown_execution', 'external_provisioning',
      'automatic_provider_retry', 'scope']) {
      if (!Object.prototype.hasOwnProperty.call(policy, key)) continue;
      if (key === 'priority_classes') safePolicy[key] = Array.isArray(policy[key]) ? policy[key].filter(item => ['high', 'normal', 'background'].includes(item)) : [];
      else if (key === 'priority_weights') safePolicy[key] = Object.fromEntries(Object.entries(policy[key] || {}).filter(([name, weight]) => ['high', 'normal', 'background'].includes(name) && count(weight) !== null));
      else if (['string', 'number', 'boolean'].includes(typeof policy[key])) safePolicy[key] = policy[key];
    }
    el('performance-policy-data').textContent = Object.keys(safePolicy).length ? JSON.stringify(safePolicy, null, 2) : 'Policy details have not been reported.';
    el('performance-error').textContent = '';
    dialog.dataset.stale = 'false';
    for (const details of dialog.querySelectorAll('details[data-expansion]')) details.open = expanded.has(details.dataset.expansion);
    disableManagement();
    if (focused) {
      const next = Array.from(dialog.querySelectorAll('[data-performance-control]')).find(node => node.dataset.performanceControl === focused);
      if (next) { next.focus({preventScroll: true}); if (selection) next.setSelectionRange(...selection); }
    }
  }
  function schedule() {
    clearTimeout(timer);
    if (dialog.open && !document.hidden && !mutating) timer = setTimeout(refresh, 3000);
  }
  function refresh() {
    if (pending) return pending;
    if (mutating) return Promise.resolve();
    pending = (async () => {
      el('performance-refresh').disabled = true;
      try {
        const prefix = location.pathname.match(/^\/p\/[^/]+/)?.[0] || '';
        const response = await fetch(prefix + '/api/performance');
        if (!response.ok) throw new Error(`Operations could not refresh (HTTP ${response.status}).`);
        const value = await response.json();
        if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Operations data is unavailable.');
        snapshot = value; render(value);
      } catch (error) {
        open.textContent = 'Operations · unavailable'; open.dataset.stale = 'true'; dialog.dataset.stale = 'true';
        el('performance-error').textContent = error.message.startsWith('Operations ') ? error.message : 'Operations data is unavailable.';
        el('performance-observed').textContent = snapshot ? `Last successful observation ${timestamp(snapshot.observed_at)} · refresh failed` : 'No successful observation yet.';
      } finally {
        pending = null; disableManagement(); schedule();
      }
    })();
    return pending;
  }
  open.onclick = () => { dialog.showModal(); refresh(); };
  el('performance-close').onclick = () => { dialog.close(); open.textContent = 'Operations'; };
  el('performance-refresh').onclick = refresh;
  dialog.addEventListener('close', () => { clearTimeout(timer); open.textContent = 'Operations'; for (const draft of holdDrafts.values()) draft.confirmed = false; });
  document.addEventListener('visibilitychange', () => { if (document.hidden) clearTimeout(timer); else if (dialog.open) refresh(); });
  window.oiPerformance = {refresh};
})();
