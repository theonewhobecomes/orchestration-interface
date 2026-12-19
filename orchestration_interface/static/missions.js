"use strict";

(() => {
  const el = id => document.getElementById(id);
  const dialog = el('mission-dialog');
  const preview = document.querySelector('meta[name="oi-preview"]')?.content === 'true';
  const loadedRevision = document.querySelector('meta[name="oi-revision"]')?.content || 'bootstrap';
  const draftKey = 'oi.composer.' + location.pathname;
  const terminal = new Set(['completed', 'needs_attention', 'stopped', 'uncertain', 'failed', 'timed_out']);
  const labels = {observe: 'Observe', scope: 'Bounds', managers: 'Managers', specialists: 'Agents',
    independent_review: 'Check', assemble: 'Assemble', build: 'Build', report: 'Report',
    validate: 'Validate', workspace: 'Workspace', environments: 'Environments', archives: 'Archives',
    providers: 'Routes', probe: 'Capacity check',
    retrieval: 'Retrieval', experience: 'Experience', baseline: 'Baseline', next_work: 'Next work',
    'rapid-dev': 'Develop', 'rapid-test': 'Test', stage: 'Stage', live: 'Live'};
  let data = null, selected = null, busy = false, reviewReady = true, detailsOnly = false, lastSignature = '', teamSignature = '';
  let setupReady = false;
  const recordCache = new Map();

  function text(tag, value, className) {
    const element = document.createElement(tag);
    element.textContent = String(value ?? '');
    if (className) element.className = className;
    return element;
  }
  function error(message = '') { el('mission-error').textContent = message; }
  function recipe(id) { return data?.recipes?.find(item => item.id === id); }
  function missionSteps(mission) {
    const source = mission.steps || [];
    return Array.isArray(source) ? source : Object.entries(source).map(([name, step]) => ({name, ...step}));
  }
  function safeCount(value) { return Number.isInteger(value) && value >= 0 ? value : null; }
  function counts(mission) {
    const progress = mission?.progress || {};
    const items = [];
    const completed = safeCount(progress.completed), total = safeCount(progress.total);
    if (completed !== null && total !== null) items.push(`${completed} / ${total} assignments complete`);
    const calls = safeCount(progress.actual_model_calls);
    if (calls !== null) items.push(`${calls} actual model call${calls === 1 ? '' : 's'}`);
    const active = safeCount(progress.active);
    if (active !== null) items.push(`${active} occupied request slot${active === 1 ? '' : 's'}`);
    const repairs = safeCount(progress.repair_turns_used);
    if (repairs !== null) items.push(`${repairs} targeted repair${repairs === 1 ? '' : 's'} used${safeCount(mission?.bounds?.repair_budget) !== null ? ' / ' + mission.bounds.repair_budget : ''}`);
    const review = safeCount(progress.review_round);
    if (review !== null && review > 0) items.push(`review ${review}${safeCount(mission?.bounds?.review_rounds) !== null ? ' / ' + mission.bounds.review_rounds : ''}`);
    return items;
  }
  function showTeams(organization) {
    if (!organization) return;
    const signature = JSON.stringify(organization);
    if (signature === teamSignature) return;
    teamSignature = signature;
    const names = {implementation: 'Build', verification: 'Check', release: 'Release'};
    const visible = new Set(organization.default_teams || ['implementation', 'verification', 'release']);
    el('team-defaults').replaceChildren(...(organization.teams || []).filter(team => visible.has(team.id)).map(team => {
      const card = document.createElement('section'); card.className = 'team-default';
      card.append(text('h3', names[team.id] || team.name), text('p', team.responsibility));
      return card;
    }));
    const total = organization.totals || {};
    el('team-summary').textContent = organization.assembled
      ? 'Operating contracts assembled. Open a mission’s evidence to see which roles ran and what was checked.'
      : `Start with Build, Check and Release. The full catalog has ${total.teams ?? '—'} teams, ${total.managers ?? '—'} managers and ${total.roles ?? '—'} roles, assigned when a workflow needs them.`;
  }
  function renderRoutes(configuration, target = el('mission-provider-routes'), selectedIds = null, probeCount = null) {
    const all = Array.isArray(configuration) ? configuration : configuration?.routes || [];
    const routes = selectedIds ? selectedIds.map(id => all.find(route => route.id === id)).filter(Boolean) : all;
    target.replaceChildren(...routes.map((route, index) => {
      const roles = route.role_ids || [], teams = route.team_ids || [];
      const members = roles.length ? roles.join(', ') : teams.length
        ? teams.map(id => data?.organization?.teams?.find(team => team.id === id)?.name || id).join(', ')
        : 'Default assignments';
      const checks = Number.isInteger(probeCount) && routes.length ? Math.floor(probeCount / routes.length) + (index < probeCount % routes.length ? 1 : 0) : null;
      return text('p', `${route.id || 'Route not reported'} · ${members} · ${route.provider || 'Provider not selected'} · ${route.model || 'Model not selected'}${route.effort ? ' · ' + route.effort : ''}${Number.isInteger(route.max_concurrency) ? ' · route cap ' + route.max_concurrency : ''}${checks !== null ? ' · up to ' + checks + ' checks' : ''}`, 'mission-route');
    }));
    return routes.length;
  }
  function dialogHeading(workflow, phase) {
    const entry = recipe(workflow);
    const handler = entry?.handler || workflow;
    const local = ['operational_review', 'environment_check'].includes(handler);
    el('mission-dialog-phase').textContent = phase;
    el('mission-dialog-title').textContent = entry?.name || 'Workspace mission';
    const lead = el('mission-lead');
    lead.hidden = phase !== 'Set the scope';
    lead.textContent = local ? 'Inspect local evidence and keep a report. This check uses no model and makes no deployment.'
      : handler === 'capacity_probe' ? 'Choose routes and limits for a small set of inference checks.'
      : 'Review the work, independent checks and local deployment before approving.';
    for (const id of ['mission-agents', 'mission-priority', 'mission-adaptive']) {
      el(id).closest('label').hidden = local;
      el(id).disabled = local;
    }
    dialog.querySelector('.mission-routing').hidden = local;
  }
  function limitText(bounds, local) {
    const count = (n, name) => n + ' ' + name + (n === 1 ? '' : 's');
    const seconds = bounds.max_seconds;
    const time = Number.isInteger(seconds)
      ? [seconds >= 60 && count(Math.floor(seconds / 60), 'minute'), seconds % 60 && count(seconds % 60, 'second')].filter(Boolean).join(' ')
      : 'Time not reported';
    const scope = bounds.host_facts ? 'basic platform observations allowed' : 'workspace observations only';
    const limits = [time, scope];
    if (!local) {
      if (Number.isInteger(bounds.max_agents)) limits.push('up to ' + count(bounds.max_agents, 'parallel model turn'));
      if (Number.isInteger(bounds.max_turns)) limits.push(count(bounds.max_turns, 'mission model turn'));
      if (bounds.repair_budget > 0) limits.push('up to ' + count(bounds.repair_budget, 'targeted contract repair'));
      if (bounds.review_rounds > 0) limits.push('up to ' + count(bounds.review_rounds, 'independent review round'));
      if (Number.isInteger(bounds.controller_limit)) {
        limits.push('Controller cap ' + bounds.controller_limit + ' shared across projects');
        if (bounds.max_agents > bounds.controller_limit) limits.push('Extra work will queue. Adjust limits in Operations.');
      }
      limits.push((bounds.priority || 'normal') + ' priority', bounds.adaptive ? 'adaptive concurrency inside this cap' : 'fixed concurrency');
    }
    return limits.join(' · ');
  }
  function renderEvidence(mission) {
    dialogHeading(mission.workflow, 'Mission evidence');
    const reported = counts(mission);
    const peak = mission.capacity_report?.peak;
    if (Number.isInteger(peak?.observed_probe_provider_inflight)) {
      reported.push('Peak of ' + peak.observed_probe_provider_inflight + ' provider requests observed in flight');
    }
    el('mission-evidence-summary').textContent = `${mission.status || 'Status unavailable'}${reported.length ? ' · ' + reported.join(' · ') : ''}.`;
    const records = recordCache.get(mission.id) || (Array.isArray(mission.results) ? mission.results : Object.values(mission.results || {}));
    const nodes = records.map(record => {
      const item = document.createElement('details'); item.className = 'mission-record';
      const receipt = record.receipt || {};
      item.append(text('summary', [record.name || record.role_id || record.actor_id || record.id || 'Assignment', record.phase?.replaceAll('_', ' '), record.status || 'recorded'].filter(Boolean).join(' · ')));
      if (receipt.provider || receipt.model) item.append(text('p', [receipt.provider, receipt.model, receipt.duration_seconds != null ? `${receipt.duration_seconds}s` : ''].filter(Boolean).join(' · ')));
      if (receipt.thread_id || receipt.turn_id) item.append(text('p', 'Native receipt · ' + [receipt.thread_id, receipt.turn_id].filter(Boolean).join(' / ')));
      const content = record.output || record.contract || record.summary || record.error;
      if (content) item.append(text('p', typeof content === 'string' ? content : JSON.stringify(content, null, 2)));
      return item;
    });
    if (!nodes.length) nodes.push(text('p', 'No assignment results have been recorded yet.', 'form-footnote'));
    const steps = missionSteps(mission).filter(step => step.evidence);
    for (const step of steps) {
      const item = document.createElement('details'); item.className = 'mission-record';
      item.append(text('summary', `${labels[step.name] || step.name} · ${step.status}`), text('p', JSON.stringify(step.evidence, null, 2)));
      nodes.push(item);
    }
    el('mission-evidence-records').replaceChildren(...nodes);
    const archive = mission.archive || mission.evidence_archive;
    el('mission-archive-status').textContent = archive
      ? 'Saved evidence · ' + (typeof archive === 'string' ? archive : JSON.stringify(archive))
      : 'Evidence is linked to this mission in the project ledger. An exported archive is shown only when it has a receipt.';
    el('mission-example-link').hidden = !archive;
    if (archive) el('mission-example-link').href = projectUrl('/api/missions/example?id=' + encodeURIComponent(mission.id));
  }
  async function loadEvidence(mission) {
    try {
      const response = await api('/api/missions/records?id=' + encodeURIComponent(mission.id));
      if (Array.isArray(response.records)) recordCache.set(mission.id, response.records);
      if (dialog.open && selected?.id === mission.id) renderEvidence(mission);
    } catch (err) { if (dialog.open && selected?.id === mission.id) error('Assignment evidence unavailable. ' + err.message); }
  }
  function showReview(mission) {
    selected = mission;
    detailsOnly = false;
    el('mission-form').hidden = true;
    el('mission-review-panel').hidden = false;
    el('mission-evidence').hidden = true;
    dialogHeading(mission.workflow, 'Review before approval');
    el('mission-review-objective').textContent = mission.objective || '';
    el('mission-acceptance').replaceChildren(...(mission.acceptance || []).map(value => text('li', value)));
    const bounds = mission.bounds || {};
    const local = bounds.max_turns === 0;
    el('mission-review-bounds').textContent = limitText(bounds, local);
    el('mission-review-repair-note').hidden = local || !(bounds.repair_budget > 0);
    el('mission-review-repair-note').textContent = bounds.repair_budget > 0 ? 'Repair assignments address specific reviewed contract defects inside this same budget. Earlier outputs and negative verdicts stay saved; an uncertain or failed provider turn is not replayed.' : '';
    const writes = mission.writes ?? recipe(mission.workflow)?.writes;
    const handler = mission.handler || recipe(mission.workflow)?.handler || mission.workflow;
    el('mission-review-scope').textContent = Array.isArray(writes) && writes.length === 0
      ? 'Approval covers this read-only assessment and its retained report. It runs controller operations with no model calls or deployment.'
      : 'Approval covers the displayed scope, independent checks and local promotion through rapid-dev → rapid-test → stage → live. The current live page stays available while the candidate is built.';
    if (handler === 'capacity_probe') {
      el('mission-review-scope').textContent = `Approval covers at most ${mission.probe?.count || bounds.max_turns} small inference checks through ${mission.probe?.route_ids?.join(', ') || 'the selected routes'}. It measures admission and provider response timing, with no deployment, model load, retry or model-quality claim.`;
    }
    const ids = handler === 'capacity_probe' ? mission.probe?.route_ids || bounds.route_ids || [] : null;
    const frozenRoutes = el('mission-review-routes');
    const shown = renderRoutes(mission.provider_routes, frozenRoutes, ids, handler === 'capacity_probe' ? mission.probe?.count || bounds.max_turns : null);
    frozenRoutes.hidden = local;
    reviewReady = handler !== 'capacity_probe' || Boolean(ids.length && shown === ids.length);
    if (!reviewReady) frozenRoutes.append(text('p', 'Frozen route details are unavailable. Refresh the proposal before approval.', 'form-error'));
    el('mission-start').disabled = busy || !reviewReady || mission.approved || mission.status !== 'reviewed';
    el('mission-start').textContent = mission.approved ? 'Approval already recorded' : 'Approve and run';
  }
  function render(value) {
    data = value;
    showTeams(value.organization);
    renderRoutes(value.provider_routes);
    if (typeof value.setup_ready === 'boolean') setupReady = value.setup_ready;
    const current = value.active || value.latest;
    const signature = JSON.stringify(current);
    const isRunning = Boolean(value.active) || current?.status === 'running';
    el('mission-hub').hidden = preview || (!setupReady && !current);
    el('mission-open').disabled = busy || isRunning || !setupReady;
    el('mission-stop').hidden = !isRunning;
    el('mission-stop').disabled = busy;
    el('mission-evidence-open').hidden = !current;
    el('mission-counts').replaceChildren(...counts(current).map(value => text('span', value)));
    const queued = Array.isArray(value.queued_intents) ? value.queued_intents : [];
    el('mission-queued').hidden = !queued.length;
    el('mission-queued').textContent = queued.length ? `${queued.length} follow-up request${queued.length === 1 ? '' : 's'} saved. The latest becomes a separate proposal after this mission; the approved scope stays fixed.` : '';
    el('mission-inline-error').hidden = !current?.error;
    el('mission-inline-error').textContent = current?.error_summary || (current?.error
      ? `${labels[current.phase] || 'This step'} needs attention. Open Evidence for the recorded reason.` : '');
    const reviewed = current?.status === 'reviewed' && !current.approved;
    el('mission-kicker').textContent = isRunning ? 'In progress' : reviewed ? 'Proposal ready' : current?.status === 'completed' ? 'Mission complete' : 'First mission';
    el('mission-heading').textContent = current ? recipe(current.workflow)?.name || current.objective || 'Workspace mission' : 'Make this workspace yours.';
    el('mission-description').textContent = isRunning ? `Working through ${labels[current.phase] || current.phase || 'the approved workflow'}.` : reviewed ? 'Review the scope, limits and checks before work starts.' : current?.attention_required ? 'The operating review completed and found items needing attention. Inspect its evidence before choosing a change.' : current?.status === 'completed' ? 'The evidence is saved. Describe the next improvement in the main conversation.' : current?.error ? 'The recorded step needs attention. Inspect its evidence before deciding what to run next.' : 'Assess the environment, assemble your teams and prove a real release.';
    el('mission-open').textContent = reviewed ? 'Review proposal' : current ? 'New mission' : 'Review first mission';
    const steps = current ? missionSteps(current) : [];
    el('mission-progress').hidden = !steps.length || reviewed;
    if (signature !== lastSignature) {
      el('mission-progress').replaceChildren(...steps.map(step => {
        const item = text('li', labels[step.name] || step.name);
        item.dataset.state = step.status;
        item.setAttribute('aria-label', `${labels[step.name] || step.name}: ${String(step.status || 'pending').replaceAll('_', ' ')}`);
        return item;
      }));
      if (dialog.open && selected?.id === current?.id && current) {
        if (detailsOnly) loadEvidence(current);
        else if (current.status !== 'reviewed') { el('mission-review-panel').hidden = true; el('mission-form').hidden = true; el('mission-evidence').hidden = false; renderEvidence(current); loadEvidence(current); }
      }
      lastSignature = signature;
    }
    if (!el('mission-workflow').dataset.loaded && value.recipes?.length) {
      el('mission-workflow').replaceChildren(...value.recipes.map(item => { const option = text('option', item.name); option.value = item.id; return option; }));
      el('mission-workflow').dataset.loaded = 'true';
    }
  }
  function formDefaults() {
    const chosen = recipe(el('mission-workflow').value);
    if (!chosen) return;
    dialogHeading(chosen.id, 'Set the scope');
    el('mission-seconds').value = Math.round((chosen.default_seconds || 1800) / 60);
    el('mission-agents').value = chosen.default_concurrency || 3;
    el('mission-priority').value = chosen.default_priority || 'normal';
    el('mission-adaptive').checked = true;
    el('mission-probe-label').hidden = (chosen.handler || chosen.id) !== 'capacity_probe';
    el('mission-probe-routes').value = '';
    el('mission-objective').placeholder = chosen.description || '';
  }
  async function refresh() {
    if (preview) return;
    try {
      const value = await api('/api/missions');
      if (typeof value.setup_ready !== 'boolean') {
        const setup = await api('/api/onboarding');
        setupReady = setup.run?.status === 'ready';
      }
      render(value);
      return value;
    } catch (err) { if (dialog.open) error('Mission status unavailable. ' + err.message); }
  }
  async function open(proposal) {
    error();
    const current = await refresh();
    if (!current) {
      if (proposal) throw new Error('Mission status unavailable. Refresh the routine before reviewing.');
      return;
    }
    const latest = current.active || current.latest;
    if (proposal) {
      // A routine may link to an earlier review. Never substitute a different proposal.
      const recent = current.recent?.find(item => item.id === proposal.id);
      if (current.active || !proposal.id || proposal.approved !== false || proposal.status !== 'reviewed'
          || (recent && recent.status !== 'reviewed'))
        throw new Error('Mission status changed. Refresh the routine before reviewing.');
      showReview(proposal);
    } else if (latest?.status === 'reviewed' && !latest.approved) showReview(latest);
    else {
      selected = null; detailsOnly = false;
      el('mission-form').hidden = false; el('mission-review-panel').hidden = true; el('mission-evidence').hidden = true;
      formDefaults();
    }
    if (!dialog.open) dialog.showModal();
  }
  el('mission-open').onclick = () => open();
  el('mission-close').onclick = () => dialog.close();
  el('mission-workflow').onchange = formDefaults;
  el('mission-edit').onclick = () => {
    if (selected?.status === 'reviewed' && !selected.approved) {
      dialogHeading(selected.workflow, 'Set the scope');
      el('mission-workflow').value = selected.workflow;
      el('mission-objective').value = selected.objective || '';
      el('mission-seconds').value = (selected.bounds?.max_seconds || 1800) / 60;
      el('mission-agents').value = selected.bounds?.max_agents || 3;
      el('mission-priority').value = selected.bounds?.priority || 'normal';
      el('mission-adaptive').checked = selected.bounds?.adaptive === true;
      el('mission-probe-label').hidden = selected.handler !== 'capacity_probe' && selected.workflow !== 'capacity_probe';
      el('mission-probe-routes').value = (selected.probe?.route_ids || selected.bounds?.route_ids || []).join(', ');
      el('mission-host-facts').checked = selected.bounds?.host_facts === true;
    }
    el('mission-form').hidden = false; el('mission-review-panel').hidden = true;
  };
  el('mission-form').onsubmit = async event => {
    event.preventDefault(); if (busy) return;
    busy = true; error(); el('mission-review').disabled = true;
    try {
      const payload = {workflow: el('mission-workflow').value, bounds: {max_seconds: Math.round(Number(el('mission-seconds').value) * 60), max_agents: Number(el('mission-agents').value), host_facts: el('mission-host-facts').checked, priority: el('mission-priority').value, adaptive: el('mission-adaptive').checked}};
      if ((recipe(payload.workflow)?.handler || payload.workflow) === 'capacity_probe') {
        const chosenRoutes = el('mission-probe-routes').value.trim();
        const configured = Array.isArray(data?.provider_routes) ? data.provider_routes : data?.provider_routes?.routes || [];
        payload.bounds.route_ids = chosenRoutes ? chosenRoutes.split(',').map(value => value.trim()).filter(Boolean) : configured.slice(0, 8).map(route => route.id);
        if (!payload.bounds.route_ids.length) throw new Error('No configured routes are available. Refresh before reviewing this capacity check.');
      }
      const objective = el('mission-objective').value.trim();
      if (objective) payload.objective = objective;
      const sameRequest = selected?.status === 'reviewed' && !selected.approved
        && selected.workflow === payload.workflow && (selected.objective || '') === objective;
      const result = sameRequest
        ? await api('/api/missions/refine', {id: selected.id, bounds: payload.bounds})
        : await api('/api/missions/review', payload);
      if (!result.id || result.approved || result.status !== 'reviewed') throw new Error('The controller did not return an unapproved review.');
      showReview(result); await refresh();
    } catch (err) { error(err.message); }
    finally { busy = false; el('mission-review').disabled = false; if (selected?.status === 'reviewed' && !selected.approved) el('mission-start').disabled = !reviewReady; }
  };
  el('mission-start').onclick = async () => {
    if (busy || !reviewReady || !selected?.id || selected.approved) return;
    busy = true; error(); el('mission-start').disabled = true;
    const id = selected.id;
    try {
      await api('/api/missions/start', {id});
      dialog.close();
    } catch (err) { error('Submission outcome needs a status check. ' + err.message); }
    finally { busy = false; await refresh(); }
  };
  el('mission-stop').onclick = async () => {
    const current = data?.active || data?.latest;
    if (busy || !current?.id) return;
    busy = true;
    try { await api('/api/missions/stop', {id: current.id}); }
    catch (err) { el('mission-inline-error').hidden = false; el('mission-inline-error').textContent = err.message; }
    finally { busy = false; await refresh(); }
  };
  el('mission-evidence-open').onclick = () => {
    selected = data?.active || data?.latest;
    if (!selected) return;
    detailsOnly = true;
    el('mission-form').hidden = el('mission-review-panel').hidden = true;
    el('mission-evidence').hidden = false; renderEvidence(selected);
    if (!dialog.open) dialog.showModal();
    loadEvidence(selected);
  };
  el('full-catalog-toggle').onclick = () => {
    const expanded = document.body.dataset.fullCatalog !== 'true';
    document.body.dataset.fullCatalog = String(expanded);
    el('full-catalog-toggle').setAttribute('aria-expanded', String(expanded));
    el('full-catalog-toggle').textContent = expanded ? 'Hide full catalog' : 'Full catalog';
  };
  el('advanced-artifact-run').onclick = () => el('prepare-run').click();
  const instruction = `Use the Orchestration Interface at ${location.origin}${location.pathname}. Read INSTALL.md and docs/first_mission.md. Help me select and qualify my inference routes, review the workspace bounds, then run Assess and assemble this workspace. Keep the main chat available, prove every assigned role and the full path to live, and save the evidence as an example workflow.`;
  el('mission-installer-instruction').textContent = instruction;
  el('mission-copy-instruction').onclick = async () => {
    try { await navigator.clipboard.writeText(instruction); el('mission-copy-instruction').textContent = 'Copied'; }
    catch (_) { error('Select and copy the installer instruction above.'); }
  };
  function saveDraft() {
    try { const value = el('prompt').value; if (value) sessionStorage.setItem(draftKey, value); else sessionStorage.removeItem(draftKey); }
    catch (_) { /* Draft storage can be unavailable in private browser settings. */ }
  }
  if (!preview) {
    try { if (!el('prompt').value) el('prompt').value = sessionStorage.getItem(draftKey) || ''; } catch (_) {}
    el('prompt').addEventListener('input', saveDraft);
    addEventListener('beforeunload', saveDraft);
    el('chat-form').addEventListener('submit', () => setTimeout(saveDraft, 1000));
  }
  el('release-refresh').onclick = () => { saveDraft(); location.reload(); };
  async function releaseStatus() {
    if (preview) return;
    try {
      const release = await api('/api/release');
      const changed = release.ready && typeof release.sha === 'string' && release.sha !== loadedRevision;
      el('release-notice').hidden = !changed;
      if (changed) el('release-description').textContent = `Live ${release.sha.slice(0, 8)} is ready. Your conversation and draft will be kept.`;
    } catch (_) { /* A release notice requires an actual current release receipt. */ }
  }
  async function poll() {
    await refresh(); await releaseStatus();
    setTimeout(poll, document.hidden ? 15000 : data?.active ? 1500 : 5000);
  }
  window.oiMissions = {refresh, open};
  if (!preview) poll();
})();
