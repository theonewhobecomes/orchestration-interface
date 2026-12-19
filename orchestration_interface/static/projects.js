'use strict';
(() => {
  const panel = $('#projects-panel'), toggle = $('#projects-toggle');
  const wide = matchMedia('(min-width: 1050px)');
  function projects(open, focus = false) {
    panel.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
    if (open && !wide.matches) fleet(false);
    if (focus) (open ? $('#projects-close') : toggle).focus();
  }
  function layout() { projects(wide.matches); fleet(wide.matches); }
  toggle.onclick = () => projects(panel.hidden, true);
  $('#projects-close').onclick = () => projects(false, true);
  $('#fleet-toggle').addEventListener('click', () => {
    if (!wide.matches && !$('#fleet-panel').hidden) projects(false);
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !document.querySelector('dialog[open]') && !wide.matches && !panel.hidden) projects(false, true);
  });
  $('#project-form').onsubmit = async event => {
    event.preventDefault();
    try {
      const item = await api('/api/projects', {path: event.target.elements.path.value});
      location.assign(item.url);
    } catch (error) { $('#project-error').textContent = error.message; }
  };
  api('/api/projects').then(data => {
    toggle.hidden = false;
    for (const item of data.projects) {
      const a = node('a', item.name);
      a.href = item.url;
      if (item.id === data.current) {
        a.setAttribute('aria-current', 'page');
        $('#project-label').textContent = item.name;
      }
      $('#project-list').append(a);
    }
    layout();
    wide.addEventListener('change', layout);
    if (/^#environments(?:\/(?:rapid-dev|rapid-test|stage|live))?$/.test(location.hash)) openEnvironments();
    else if (location.hash === '#calendar') openCalendar();
    // First visit uses the inline guided-setup invitation; the conversation stays visible.
  }).catch(error => notice(error.message, true));
  const calendar = $('#calendar-dialog');
  let month = monthKey(new Date()), calendarData = null, selectedDate = null, calendarRequest = 0;
  let analysisReview = null, analysisBusy = false, calendarTimer = null, activityWasRunning = false, intakeBusy = false;
  const amount = value => Number.isFinite(value) ? value.toLocaleString(undefined, {maximumFractionDigits: 3}) : null;
  function monthKey(date) { return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}`; }
  function dateKey(date) { return `${monthKey(date)}-${String(date.getDate()).padStart(2, '0')}`; }
  function monthDate() { const [year, number] = month.split('-').map(Number); return new Date(year, number - 1, 1); }
  function proposed(item) { return item.proposed === true || item.origin === 'agent' || item.status === 'proposed'; }
  function readable(value) {
    if (Array.isArray(value)) return value.map(readable).join('; ');
    if (value && typeof value === 'object') return Object.entries(value).map(([key, item]) => `${key.replaceAll('_', ' ')}: ${readable(item)}`).join('; ');
    return value == null ? '' : String(value);
  }
  function itemsFor(date) { return (calendarData?.items || []).filter(item => String(item.date).slice(0, 10) === date); }
  function safeReportUrl(value) {
    if (typeof value !== 'string' || !value) return null;
    try {
      const target = value.startsWith('/') && !value.startsWith('//') ? projectUrl(value) : value;
      const url = new URL(target, location.href);
      return url.protocol === 'http:' && (url.origin === location.origin || ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) ? url.href : null;
    } catch (_) { return null; }
  }
  function renderDay() {
    $('#calendar-selection').hidden = !selectedDate;
    if (!selectedDate) return;
    $('#calendar-day-title').textContent = new Date(selectedDate + 'T12:00:00').toLocaleDateString(undefined, {weekday: 'long', month: 'long', day: 'numeric', year: 'numeric'});
    const entries = itemsFor(selectedDate);
    $('#calendar-items').replaceChildren(...entries.map(item => {
      const article = node('article', undefined, 'calendar-item');
      article.append(node('h4', item.title), node('p', [proposed(item) ? 'Agent proposal' : item.status || 'Status unreported', item.role || item.role_id].filter(Boolean).join(' · ')));
      if (item.detail) article.append(node('p', readable(item.detail)));
      const details = node('div');
      if (item.role || item.role_id) details.append(node('p', [item.role, item.role_id].filter(Boolean).join(' · ')));
      const evidence = Array.isArray(item.evidence) ? item.evidence : item.evidence ? [item.evidence] : [];
      if (evidence.length) {
        const list = node('ul');
        list.append(...evidence.map(record => node('li', readable(record))));
        details.append(list);
      } else details.append(node('p', 'No evidence reference supplied.'));
      if (item.next_action) details.append(node('p', 'Next · ' + readable(item.next_action)));
      article.append(detailButton('Role and evidence', details));
      return article;
    }));
    if (!entries.length) $('#calendar-items').append(node('p', 'No recorded milestones for this day.', 'form-footnote'));
    for (const day of $('#calendar-grid').children) if (day.dataset.date) day.setAttribute('aria-pressed', String(day.dataset.date === selectedDate));
  }
  function renderSprintIntake() {
    const sprint = calendarData?.sprint;
    $('#calendar-intake').hidden = !sprint;
    if (!sprint) return;
    const latest = sprint.latest;
    $('#calendar-intake-toggle').disabled = intakeBusy;
    $('#calendar-intake-toggle').textContent = sprint.enabled ? 'Pause intake' : 'Enable intake';
    $('#calendar-intake-toggle').setAttribute('aria-pressed', String(sprint.enabled === true));
    $('#calendar-intake-status').textContent = [sprint.enabled ? 'Enabled' : 'Paused', sprint.last_status || latest?.status].filter(Boolean).join(' · ');
    const retry = $('#calendar-intake-retry');
    retry.hidden = !sprint.enabled || !latest || latest.status !== 'failed' || !['decomposer','planner'].includes(latest.phase) || Boolean(latest.retry_of) || Date.now()/1000-latest.created_at > 86400;
    retry.disabled = intakeBusy;
    if (latest?.error) $('#calendar-intake-status').textContent += ' · ' + latest.error;
    const bounds = sprint.bounds || {};
    $('#calendar-intake-bounds').textContent = [Number.isInteger(bounds.max_turns) ? `${bounds.max_turns} role turns` : Number.isInteger(bounds.max_roles) ? `${bounds.max_roles} roles` : '', Number.isFinite(bounds.max_seconds) ? `${Math.round(bounds.max_seconds / 6) / 10} min per intake` : '', Number.isFinite(bounds.interval_seconds) ? `${Math.round(bounds.interval_seconds / 6) / 10} min interval` : '', bounds.scope].filter(Boolean).join(' · ');
    $('#calendar-intake-findings').hidden = !latest;
    const results = $('#calendar-intake-results'); results.replaceChildren();
    for (const role of latest?.roles || []) {
      const card = node('article', undefined, 'sprint-finding');
      card.append(node('strong', [role.name || role.role, role.status].filter(Boolean).join(' · ')), node('p', role.summary || 'No finding reported.'));
      const evidence = Array.isArray(role.evidence) ? role.evidence : role.evidence ? [role.evidence] : [];
      if (evidence.length) { const list = node('ul'); list.append(...evidence.map(item => node('li', readable(item)))); card.append(list); }
      results.append(card);
    }
    if (latest && !results.children.length) results.append(node('p', latest.summary || 'Intake has no role findings yet.', 'form-footnote'));
    for (const item of latest?.upcoming || sprint.upcoming || []) results.append(node('p', readable(item), 'form-footnote'));
  }
  $('#calendar-intake-retry').onclick = async () => {
    if (intakeBusy || !calendarData?.sprint?.latest) return;
    intakeBusy = true; renderSprintIntake();
    try { await api('/api/coordination/intake-retry', {id: calendarData.sprint.latest.id}); await loadCalendar(); }
    catch (error) { $('#calendar-intake-error').textContent = error.message; }
    finally { intakeBusy = false; renderSprintIntake(); }
  };
  $('#calendar-intake-toggle').onclick = async () => {
    if (intakeBusy || !calendarData?.sprint) return;
    intakeBusy = true; $('#calendar-intake-error').textContent = ''; renderSprintIntake();
    try { await api('/api/coordination/intake', {enabled: !calendarData.sprint.enabled}); await loadCalendar(); }
    catch (error) { $('#calendar-intake-error').textContent = error.message; }
    finally { intakeBusy = false; renderSprintIntake(); }
  };
  function renderCalendar() {
    renderSprintIntake();
    const first = monthDate(), days = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate(), today = dateKey(new Date());
    $('#calendar-month').textContent = first.toLocaleDateString(undefined, {month: 'long', year: 'numeric'});
    $('#calendar-grid').setAttribute('aria-label', $('#calendar-month').textContent);
    const cells = Array.from({length: first.getDay()}, () => node('span', undefined, 'calendar-blank'));
    for (let number = 1; number <= days; number++) {
      const key = month + '-' + String(number).padStart(2, '0'), entries = itemsFor(key);
      const cell = node('button', undefined, 'calendar-day');
      cell.type = 'button'; cell.dataset.date = key; cell.setAttribute('aria-pressed', String(key === selectedDate));
      cell.setAttribute('aria-label', `${key} · ${entries.length} ${entries.length === 1 ? 'milestone' : 'milestones'}${entries.some(proposed) ? ' · agent proposal' : ''}`);
      if (key === today) cell.setAttribute('aria-current', 'date');
      cell.append(node('span', String(number), 'calendar-date'));
      if (entries.length) cell.append(node('small', entries[0].title));
      if (entries.some(proposed)) cell.append(node('small', 'Proposed', 'calendar-count'));
      else if (entries.length > 1) cell.append(node('small', `+${entries.length - 1}`, 'calendar-count'));
      cell.onclick = () => { selectedDate = key; renderDay(); };
      cells.push(cell);
    }
    $('#calendar-grid').replaceChildren(...cells);
    renderDay();
    const baseline = calendarData?.baseline || calendarData?.analysis?.baseline || calendarData?.analysis;
    $('#calendar-analysis-status').textContent = baseline ? [baseline.status, baseline.summary].filter(Boolean).join(' · ') : 'No environment analysis recorded.';
    const report = calendarData?.report, reportUrl = safeReportUrl(report?.url);
    $('#calendar-report').hidden = !reportUrl;
    $('#calendar-report-link').removeAttribute('href');
    if (reportUrl) $('#calendar-report-link').href = reportUrl;
    $('#calendar-report-status').textContent = report?.status || '';
    clearTimeout(calendarTimer);
    const activityRunning = calendarData?.activity?.status === 'running';
    const finishingActivity = activityWasRunning && !activityRunning;
    activityWasRunning = activityRunning;
    if (calendar.open && (calendarData?.sprint?.enabled || activityRunning || finishingActivity || ['inspecting', 'running'].includes(baseline?.status))) calendarTimer = setTimeout(loadCalendar, 1500);
  }
  async function loadCalendar() {
    const request = ++calendarRequest, requestedMonth = month;
    $('#calendar-error').textContent = '';
    $('#calendar-status').textContent = 'Loading recorded milestones…';
    try {
      const data = await api('/api/workspace/calendar?month=' + encodeURIComponent(requestedMonth));
      if (request !== calendarRequest || requestedMonth !== month) return;
      if (!Array.isArray(data.items) || data.month !== month) throw new Error('Calendar response does not match this month.');
      calendarData = data;
      if (!selectedDate || !selectedDate.startsWith(month + '-')) selectedDate = month === monthKey(new Date()) ? dateKey(new Date()) : null;
      renderCalendar();
      const proposals = data.items.filter(proposed).length;
      const reportFailure = data.report?.status === 'failed' ? ' · Readiness report failed: ' + readable(data.report.reason || data.report.error || data.report.summary || 'No reason supplied.') : '';
      $('#calendar-status').textContent = `${data.items.length} ${data.items.length === 1 ? 'milestone' : 'milestones'} · ${proposals} ${proposals === 1 ? 'agent proposal' : 'agent proposals'}${reportFailure}`;
    } catch (error) {
      if (request !== calendarRequest) return;
      calendarData = {month, items: []}; renderCalendar();
      $('#calendar-status').textContent = 'Calendar unavailable on this instance.';
      $('#calendar-error').textContent = error.message;
    }
  }
  async function openCalendar() {
    if (calendar.open) return;
    month = monthKey(new Date()); selectedDate = dateKey(new Date()); analysisReview = null;
    $('#calendar-analysis-review').hidden = true;
    calendar.showModal(); await loadCalendar();
  }
  $('#calendar-open').onclick = () => { history.replaceState(null, '', location.pathname + location.search + '#calendar'); openCalendar(); };
  addEventListener('hashchange', () => { if (location.hash === '#calendar') openCalendar(); });
  function clearCalendarHash() { if (location.hash === '#calendar') history.replaceState(null, '', location.pathname + location.search); }
  $('#calendar-close').onclick = () => { clearCalendarHash(); clearTimeout(calendarTimer); calendar.close(); };
  calendar.addEventListener('cancel', clearCalendarHash);
  calendar.addEventListener('close', () => { clearTimeout(calendarTimer); calendarRequest++; });
  for (const [id, delta] of [['calendar-prev', -1], ['calendar-next', 1]]) $( '#' + id).onclick = async () => {
    const date = monthDate(); date.setMonth(date.getMonth() + delta); month = monthKey(date); selectedDate = null; await loadCalendar();
  };
  $('#calendar-today').onclick = async () => { month = monthKey(new Date()); selectedDate = dateKey(new Date()); await loadCalendar(); };
  $('#calendar-review-environment').onclick = async () => {
    if (analysisBusy) return;
    analysisBusy = true; analysisReview = null; $('#calendar-analysis-review').hidden = true;
    $('#calendar-review-environment').disabled = true; $('#analysis-error').textContent = '';
    try {
      const review = await api('/api/workspace/review', {});
      if (!review.id || review.status !== 'reviewed' || !review.project || !readable(review.scope)) throw new Error('The environment review is incomplete. Nothing approved.');
      analysisReview = review;
      $('#calendar-analysis-scope').textContent = `Workspace · ${review.project}. Scope · ${readable(review.scope)}`;
      const limits = review.limits || review;
      $('#calendar-analysis-limits').textContent = Number.isInteger(limits.max_agents) && Number.isFinite(limits.max_seconds) && Number.isInteger(limits.max_escalations) ? `${limits.max_agents} concurrent · ${amount(limits.max_seconds / 60)} min · ${limits.max_escalations} escalation${limits.max_escalations === 1 ? '' : 's'}` : 'Limits not reported.';
      $('#calendar-analysis-estimate').textContent = amount(review.estimate?.low) !== null && amount(review.estimate?.high) !== null ? `Estimated ${amount(review.estimate.low)}–${amount(review.estimate.high)} credits` : 'Cost estimate not supplied.';
      $('#calendar-analysis-review').hidden = false;
    } catch (error) { $('#analysis-error').textContent = 'Environment review unavailable on this instance. ' + error.message; }
    finally { analysisBusy = false; $('#calendar-review-environment').disabled = false; }
  };
  $('#calendar-approve-analysis').onclick = async () => {
    if (analysisBusy || !analysisReview) return;
    const id = analysisReview.id; analysisReview = null; analysisBusy = true;
    $('#calendar-approve-analysis').disabled = true; $('#analysis-error').textContent = '';
    try {
      const result = await api('/api/workspace/analyze', {id});
      $('#calendar-analysis-review').hidden = true;
      $('#calendar-analysis-status').textContent = [result.status, result.summary].filter(Boolean).join(' · ');
      await loadCalendar();
    } catch (error) { $('#analysis-error').textContent = 'Analysis outcome unavailable. Review again before retrying. ' + error.message; }
    finally { analysisBusy = false; $('#calendar-approve-analysis').disabled = false; }
  };

  const environments = $('#environments-dialog');
  const isolatedPreview = document.querySelector('meta[name="oi-preview"]')?.content === 'true';
  const laneNames = ['rapid-dev', 'rapid-test', 'stage', 'live'];
  let environmentBoard = null, environmentBusy = false, environmentTimer = null, environmentRequest = 0;
  let chosenBranch = null, pendingPreview = null, previewLane = null, liveApproval = null, laneApproval = null, environmentError = '', pipelineUnavailable = false;
  function environmentLane(name) { return environmentBoard?.lanes?.find(lane => lane.name === name); }
  function previewUrl(lane) {
    if (!lane || lane.healthy !== true || !['running', 'ready'].includes(lane.status) || typeof lane.url !== 'string' || !Number.isInteger(lane.port) || lane.port < 1 || lane.port > 65535) return null;
    const match = lane.url.match(/^http:\/\/127\.0\.0\.1:([1-9]\d{0,4})(?:\/|$)/);
    if (!match || Number(match[1]) !== lane.port || Number(location.port || 80) === lane.port) return null;
    try {
      const url = new URL(lane.url);
      return url.protocol === 'http:' && url.hostname === '127.0.0.1' && url.port === String(lane.port) && !url.username && !url.password && url.origin !== location.origin ? url.href : null;
    } catch (_) { return null; }
  }
  function closeEnvironmentPreview() {
    $('#environment-frame').removeAttribute('src');
    $('#environment-preview').hidden = true;
    previewLane = null;
    environments.classList.remove('has-preview'); renderRunningEnvironments();
  }
  function showEnvironmentPreview(name) {
    const lane = environmentLane(name), url = previewUrl(lane);
    if (!url || !environments.open) return false;
    previewLane = name;
    history.replaceState(null, '', location.pathname + location.search + '#environments/' + name);
    $('#environment-preview-title').textContent = `${name === 'live' ? 'Live interface' : 'Preview · ' + name} · ${String(lane.sha || '').slice(0, 8)}`;
    const frame = $('#environment-frame'); frame.removeAttribute('src'); frame.hidden = true;
    let description = $('#environment-preview-description');
    if (!description) { description = node('div'); description.id = 'environment-preview-description'; frame.before(description); }
    description.replaceChildren();
    if (name === 'live') {
      description.append(node('p', 'Live is the interface you are using. Refresh this page to load its latest accepted release. Your conversation stays in this workspace.'));
      const refresh = node('button', 'Refresh live', 'quiet');
      refresh.type = 'button'; refresh.onclick = () => location.reload(); description.append(refresh);
    } else {
      description.append(node('p', 'This isolated preview has its own state. Model calls and environment management are disabled.'));
      const link = node('a', `Open ${name} preview in a new tab`);
      link.href = url; link.target = '_blank'; link.rel = 'noopener noreferrer'; description.append(link);
    }
    $('#environment-preview').dataset.previewSha = lane.sha;
    $('#environment-preview').hidden = false;
    environments.classList.add('has-preview'); renderRunningEnvironments();
    $('#environment-preview-title').focus({preventScroll: true});
    $('#environment-preview').scrollIntoView({block: 'start'});
    return true;
  }
  function renderRunningEnvironments() {
    if (isolatedPreview) {
      $('#running-environments').hidden = $('#environment-switcher').hidden = true;
      document.body.classList.remove('has-running-environments'); return;
    }
    const pipeline = environmentBoard?.pipeline;
    const configured = pipeline?.configured ?? Boolean(environmentBoard?.configured || environmentBoard?.source || environmentBoard?.lanes?.some(lane => lane.sha));
    const lanes = laneNames.map(name => pipeline?.lanes?.find(lane => lane.name === name) || (() => {
      const row = environmentLane(name) || {};
      return {name, current_sha: row.sha, status: row.status || 'unknown',
        health: row.healthy === true && ['running', 'ready'].includes(row.status) ? 'healthy' : ['stopped', 'offline', 'deleted'].includes(row.status) ? 'stopped' : row.status === 'failed' ? 'failed' : row.status === 'unhealthy' || row.status === 'running' && row.healthy === false ? 'unhealthy' : 'unknown', last_attempt: row.last_attempt};
    })());
    document.body.classList.toggle('has-running-environments', configured && window.self === window.top);
    const loaded = document.querySelector('meta[name="oi-revision"]')?.content || 'bootstrap';
    const accepted = pipeline?.live?.accepted_sha;
    const short = sha => sha ? (/^[a-f0-9]{40,64}$/.test(String(sha)) ? String(sha).slice(0, 8) : String(sha)) : 'not recorded';
    for (const id of ['running-environments', 'environment-switcher']) {
      const nav = $('#' + id);
      nav.hidden = !configured || (id === 'running-environments' && window.self !== window.top);
      nav.setAttribute('aria-label', 'Environment delivery pipeline');
      nav.dataset.observation = pipelineUnavailable ? 'unavailable' : 'observed';
      const signature = JSON.stringify([lanes, pipeline?.edges, pipeline?.intent, pipeline?.desired_pending, pipeline?.source_status, accepted, loaded, previewLane, pipelineUnavailable]);
      if (nav.dataset.signature === signature) continue;
      nav.dataset.signature = signature;
      const focused = nav.contains(document.activeElement) ? document.activeElement?.dataset.pipelineFocus : null;
      const heading = node('div', undefined, 'pipeline-heading');
      heading.append(node('span', 'Delivery pipeline', 'running-label'), node('span', `Loaded ${short(loaded)} · accepted Live ${short(accepted)}`, 'pipeline-release'));
      if (pipeline?.intent === 'proposed') heading.append(node('span', 'Proposal · awaiting approval', 'pipeline-intent'));
      else if (pipeline?.desired_pending) heading.append(node('span', pipeline.intent === 'held' ? 'Approved change held · no candidate yet' : 'Approved change · candidate pending', 'pipeline-intent'));
      const flow = node('div', undefined, 'pipeline-flow');
      for (const [index, lane] of lanes.entries()) {
        const health = pipelineUnavailable ? 'unknown' : lane.health;
        const button = node('button', undefined, 'quiet pipeline-lane'); button.type = 'button';
        button.dataset.environment = lane.name;
        button.dataset.health = health; button.dataset.pipelineFocus = 'lane-' + lane.name;
        button.setAttribute('aria-label', `${lane.name}, health ${health}, current revision ${lane.current_sha || 'not recorded'}${lane.desired_sha && lane.desired_sha !== lane.current_sha ? ', desired revision ' + lane.desired_sha : ''}. Open ${previewUrl(environmentLane(lane.name)) && !pipelineUnavailable ? 'preview' : 'environment details'}.`);
        button.setAttribute('aria-pressed', String(previewLane === lane.name));
        const title = node('span', lane.name, 'pipeline-lane-name');
        const state = node('span', health === 'healthy' ? 'healthy' : health === 'unknown' && lane.status !== 'unknown' ? lane.status + ' · unknown health' : health, 'pipeline-health');
        state.prepend(node('span', undefined, 'pipeline-indicator'));
        const revision = node('code', short(lane.current_sha), 'pipeline-revision'); revision.title = lane.current_sha || 'No current revision recorded';
        button.append(title, state, revision);
        if (lane.desired_sha && lane.desired_sha !== lane.current_sha) button.append(node('small', 'next ' + short(lane.desired_sha), 'pipeline-desired'));
        if (lane.last_attempt?.passed === false) button.append(node('small', `failed ${short(lane.last_attempt.sha)}`, 'pipeline-attempt'));
        button.onclick = () => openPipelineLane(lane.name, !pipelineUnavailable);
        flow.append(button);
        if (index < lanes.length - 1) {
          const edge = pipeline?.edges?.find(item => item.from === lane.name && item.to === lanes[index + 1].name);
          const state = pipelineUnavailable ? 'unknown' : edge?.state || 'unknown';
          const reason = pipelineUnavailable ? `Current observation is unavailable. Last recorded gate: ${edge?.state || 'unknown'}.` : edge?.reason || 'No gate evidence supplied.';
          const gate = node('button', undefined, 'quiet pipeline-gate'); gate.type = 'button';
          gate.dataset.gate = state; gate.dataset.pipelineFocus = 'gate-' + lane.name;
          gate.setAttribute('aria-label', `${edge?.label || 'Gate to ' + lanes[index + 1].name}: ${state}. Revision ${edge?.sha || 'not recorded'}. ${reason} Open environment details.`);
          gate.title = `${edge?.label || 'Gate'} · ${state} · ${reason}`;
          const arrow = node('span', '→'); arrow.setAttribute('aria-hidden', 'true');
          gate.append(arrow, node('small', state));
          gate.onclick = () => openPipelineLane(lanes[index + 1].name, false); flow.append(gate);
        }
      }
      nav.replaceChildren(heading, flow);
      if (pipelineUnavailable) nav.append(node('p', 'Environment observation unavailable · showing last recorded revisions. Refresh details to check current health.', 'pipeline-unavailable'));
      else if (pipeline?.source_status === 'error') nav.append(node('p', 'Source verification failed · inspect environment details.', 'pipeline-unavailable'));
      else if (accepted && loaded !== accepted) nav.append(node('p', 'A different Live revision is accepted. Refresh live to load it; your conversation stays here.', 'pipeline-release-pending'));
      if (focused) Array.from(nav.querySelectorAll('[data-pipeline-focus]')).find(button => button.dataset.pipelineFocus === focused)?.focus({preventScroll: true});
    }
  }
  async function openPipelineLane(name, allowPreview = true) {
    try {
      history.replaceState(null, '', location.pathname + location.search + '#environments');
      await openEnvironments();
      if (allowPreview && previewUrl(environmentLane(name)) && showEnvironmentPreview(name)) return;
      closeEnvironmentPreview();
      history.replaceState(null, '', location.pathname + location.search + '#environments/' + name);
      const row = Array.from($('#environment-lanes').children).find(item => item.dataset.lane === name);
      row?.focus({preventScroll: true}); row?.scrollIntoView({block: 'nearest'});
    } catch (error) { $('#environments-error').textContent = error.message; }
  }
  async function pollRunningEnvironments() {
    if (isolatedPreview) return;
    if (!environments.open && !environmentBusy) {
      try { const board = await api('/api/environments'); if (!Array.isArray(board?.lanes)) throw new Error('Environment observation is unavailable.'); environmentBoard = board; pipelineUnavailable = false; renderRunningEnvironments(); }
      catch (_) { pipelineUnavailable = true; renderRunningEnvironments(); }
    }
    setTimeout(pollRunningEnvironments, 3500);
  }
  function environmentActionButton(label, name, action, handler, disabled = false) {
    const button = node('button', label, 'quiet');
    button.type = 'button'; button.id = `environment-${action}-${name}`;
    button.disabled = environmentBusy || disabled;
    button.onclick = handler;
    return button;
  }
  function renderEnvironmentBoard(board) {
    if (!Array.isArray(board?.lanes)) throw new Error('Environment status is unavailable.');
    environmentBoard = board;
    pipelineUnavailable = false;
    renderRunningEnvironments();
    const branches = [...new Set([board.default_branch, ...(board.branches || [])].filter(value => typeof value === 'string' && value))];
    if (!chosenBranch || !branches.includes(chosenBranch)) chosenBranch = board.default_branch || branches[0] || null;
    const select = $('#environment-branch');
    if (JSON.stringify([...select.options].map(option => option.value)) !== JSON.stringify(branches)) {
      select.replaceChildren(...branches.map(branch => { const option = node('option', branch); option.value = branch; return option; }));
    }
    select.value = chosenBranch || ''; select.disabled = environmentBusy || !branches.length;
    const focused = document.activeElement?.id;
    $('#environment-lanes').replaceChildren(...laneNames.map(name => {
      const lane = environmentLane(name) || {name, status: 'unreported'}, stopped = ['stopped', 'offline'].includes(lane.status);
      const row = node('section', undefined, 'environment-lane'); row.dataset.lane = name;
      row.tabIndex = -1;
      const head = node('div', undefined, 'environment-lane-head');
      head.append(node('strong', name), node('span', (lane.status || 'unreported') + (lane.status === 'running' && lane.healthy === false ? ' · unhealthy' : ''), 'environment-state'));
      const meta = node('p', undefined, 'environment-meta'), sha = node('code', lane.sha ? String(lane.sha).slice(0, 8) : '—');
      if (lane.sha) sha.title = lane.sha;
      meta.append(sha, node('span', lane.branch || '—'));
      const actions = node('div', undefined, 'environment-actions');
      const upstream = name === 'rapid-test' ? environmentLane('rapid-dev')?.sha : name === 'stage' ? board.qualification_sha : name === 'live' ? environmentLane('stage')?.sha : null;
      const restartAccepted = stopped && lane.sha && (name === 'rapid-dev' ? chosenBranch === lane.branch : !upstream || upstream === lane.sha);
      if (restartAccepted) actions.append(environmentActionButton('Start', name, 'start', () => environmentMutation('/api/environments/start', {lane: name, sha: lane.sha}, name)));
      else if (name === 'rapid-dev') actions.append(environmentActionButton('Start', name, 'start', () => environmentMutation('/api/environments/start', {lane: name, branch: chosenBranch}, name), !chosenBranch));
      else if (name === 'rapid-test') actions.append(environmentActionButton('Test', name, 'test', () => environmentMutation('/api/environments/test', {sha: environmentLane('rapid-dev')?.sha}), !environmentLane('rapid-dev')?.sha));
      else if (name === 'stage') actions.append(environmentActionButton('Publish', name, 'promote', () => environmentMutation('/api/environments/promote', {lane: name, sha: environmentBoard.qualification_sha}), !board.qualification_sha));
      else { const stage = environmentLane('stage'); actions.append(environmentActionButton('Publish', name, 'promote', reviewLivePromotion, !stage?.sha || stage.status !== 'running' || stage.healthy !== true)); }
      actions.append(environmentActionButton('Stop', name, 'stop', () => environmentMutation('/api/environments/stop', {lane: name}), !lane.url && !['ready', 'running', 'starting', 'testing', 'promoting', 'unhealthy', 'uncertain'].includes(lane.status)), environmentActionButton(name === 'live' ? 'Current interface' : 'Preview', name, 'preview', () => showEnvironmentPreview(name), !previewUrl(lane)));
      row.append(head, meta, actions);
      actions.append(environmentActionButton('Restore', name, 'restore', () => reviewLaneAction('restore', name), !lane.restore_available || !lane.restore_checkpoint_id || !Number.isInteger(lane.action_version)), environmentActionButton('Delete', name, 'delete', () => reviewLaneAction('delete', name), !lane.sha || lane.deleted === true || !Number.isInteger(lane.action_version)));
      if (lane.error) row.append(node('p', readable(lane.error), 'form-error'));
      return row;
    }));
    if (focused?.startsWith('environment-') && document.getElementById(focused)) document.getElementById(focused).focus({preventScroll: true});
    const latestTest = board.last_test_attempt || board.last_test, failedTest = latestTest?.passed === false;
    $('#environments-error').textContent = environmentError || readable(board.last_error || (failedTest ? latestTest.error || 'Qualification failed.' : ''));
    $('#environments-status').textContent = board.source ? '' : 'Start rapid-dev.';
    const checks = latestTest?.checks;
    $('#environment-checks').hidden = !checks && !board.source;
    $('#environment-check-details').replaceChildren();
    if (board.source) $('#environment-check-details').append(node('p', 'Source · ' + board.source));
    if (checks) $('#environment-check-details').append(node('pre', typeof checks === 'string' ? checks : JSON.stringify(checks, null, 2)));
    $('#environment-live-confirm').disabled = environmentBusy || !liveApproval;
    $('#environment-live-cancel').disabled = environmentBusy;
    $('#environment-action-confirm').disabled = environmentBusy || !laneApproval || (laneApproval.action === 'delete' && $('#environment-delete-confirmation').value !== laneApproval.lane);
    $('#environment-action-cancel').disabled = environmentBusy;
    if (previewLane && !previewUrl(environmentLane(previewLane))) closeEnvironmentPreview();
    else if (previewLane && $('#environment-preview').dataset.previewSha !== environmentLane(previewLane)?.sha) showEnvironmentPreview(previewLane);
    if (pendingPreview) {
      const lane = environmentLane(pendingPreview);
      if (lane?.error || board.last_error) pendingPreview = null;
      else if (previewUrl(lane) && showEnvironmentPreview(pendingPreview)) pendingPreview = null;
    }
  }
  function scheduleEnvironmentRefresh() {
    clearTimeout(environmentTimer);
    if (!environments.open) return;
    const moving = environmentBusy || environmentBoard?.lanes?.some(lane => ['starting', 'testing', 'promoting', 'stopping'].includes(lane.status));
    environmentTimer = setTimeout(loadEnvironments, moving ? 750 : 2500);
  }
  async function loadEnvironments() {
    if (environmentBusy) { scheduleEnvironmentRefresh(); return; }
    const request = ++environmentRequest;
    try {
      const board = await api('/api/environments');
      if (request !== environmentRequest || !environments.open) return;
      renderEnvironmentBoard(board);
    } catch (error) {
      if (request === environmentRequest) { pipelineUnavailable = true; renderRunningEnvironments(); $('#environments-status').textContent = 'Environment status unavailable on this instance.'; $('#environments-error').textContent = error.message; }
    } finally { scheduleEnvironmentRefresh(); }
  }
  async function openEnvironments(load = true) {
    if (isolatedPreview) return;
    if (!environments.open) {
      chosenBranch = null; liveApproval = null; environmentError = '';
      laneApproval = null; $('#environment-action-review').hidden = true;
      $('#environment-live-review').hidden = true;
      $('#environments-status').textContent = 'Loading environments…';
      environments.showModal(); environments.scrollTop = 0;
    }
    if (load) {
      await loadEnvironments();
      const selected = location.hash.match(/^#environments\/(rapid-dev|rapid-test|stage|live)$/)?.[1];
      if (selected && !showEnvironmentPreview(selected)) {
        const row = Array.from($('#environment-lanes').children).find(item => item.dataset.lane === selected);
        row?.focus({preventScroll: true}); row?.scrollIntoView({block: 'nearest'});
      }
    }
  }
  async function environmentMutation(path, payload, autoPreview = null) {
    if (environmentBusy) return;
    environmentBusy = true; environmentError = ''; environmentRequest++;
    if (environmentBoard) renderEnvironmentBoard(environmentBoard);
    $('#environments-status').textContent = 'Applying the selected action…';
    try {
      const board = await api(path, payload);
      pendingPreview = autoPreview;
      renderEnvironmentBoard(board);
    } catch (error) {
      pendingPreview = null; environmentError = error.message;
      $('#environments-error').textContent = error.message;
      try { renderEnvironmentBoard(await api('/api/environments')); } catch (_) { /* Preserve the last observed lanes and the action error. */ }
    } finally {
      environmentBusy = false;
      if (environmentBoard) renderEnvironmentBoard(environmentBoard);
      scheduleEnvironmentRefresh();
    }
  }
  function reviewLivePromotion() {
    const stage = environmentLane('stage');
    if (environmentBusy || !stage?.sha || stage.status !== 'running' || stage.healthy !== true) return;
    liveApproval = {sha: stage.sha, branch: stage.branch};
    laneApproval = null; $('#environment-action-review').hidden = true;
    $('#environment-live-scope').textContent = `Promote ${stage.sha}${stage.branch ? ' · ' + stage.branch : ''} from stage to live using the same recipe.`;
    $('#environment-live-review').hidden = false;
    $('#environment-live-confirm').disabled = false;
    $('#environment-live-review').scrollIntoView({block: 'nearest'});
  }
  function reviewLaneAction(action, name) {
    const lane = environmentLane(name);
    if (environmentBusy || !lane?.sha || !Number.isInteger(lane.action_version)) return;
    if (action === 'restore' && (!lane.restore_available || !lane.restore_checkpoint_id)) return;
    laneApproval = {action, lane: name, sha: lane.sha, action_version: lane.action_version, checkpoint_id: lane.restore_checkpoint_id, restore_sha: lane.restore_sha};
    liveApproval = null; $('#environment-live-review').hidden = true;
    $('#environment-action-title').textContent = `${action === 'delete' ? 'Delete' : 'Restore'} ${name}`;
    $('#environment-action-scope').textContent = action === 'delete' ? `Delete the ${name} deployment at ${lane.sha}. Type ${name} to confirm.` : `Replace ${name} at ${lane.sha} with checkpoint ${lane.restore_checkpoint_id} · ${lane.restore_sha}. Recorded deployment state will be restored.`;
    $('#environment-delete-label').hidden = action !== 'delete';
    $('#environment-delete-confirmation').value = '';
    $('#environment-action-confirm').textContent = `${action === 'delete' ? 'Delete' : 'Restore'} ${name}`;
    $('#environment-action-confirm').disabled = action === 'delete';
    $('#environment-action-review').hidden = false;
    $('#environment-action-review').scrollIntoView({block: 'nearest'});
    if (action === 'delete') $('#environment-delete-confirmation').focus();
  }
  $('#environment-delete-confirmation').oninput = () => { $('#environment-action-confirm').disabled = environmentBusy || !laneApproval || $('#environment-delete-confirmation').value !== laneApproval.lane; };
  $('#environment-action-cancel').onclick = () => { laneApproval = null; $('#environment-action-review').hidden = true; };
  $('#environment-action-confirm').onclick = async () => {
    if (environmentBusy || !laneApproval || (laneApproval.action === 'delete' && $('#environment-delete-confirmation').value !== laneApproval.lane)) return;
    const frozen = laneApproval; laneApproval = null; $('#environment-action-confirm').disabled = true;
    try {
      renderEnvironmentBoard(await api('/api/environments'));
      const current = environmentLane(frozen.lane);
      if (current?.sha !== frozen.sha || current.action_version !== frozen.action_version || (frozen.action === 'restore' && !(current.checkpoints || []).some(row => row.id === frozen.checkpoint_id) && current.restore_checkpoint_id !== frozen.checkpoint_id)) throw new Error('This lane changed. Review the action again.');
      const payload = {lane: frozen.lane, sha: frozen.sha, action_version: frozen.action_version};
      if (frozen.action === 'delete') payload.confirmation = frozen.lane;
      else { payload.checkpoint_id = frozen.checkpoint_id; if (frozen.lane === 'live') payload.confirmation = 'live'; }
      $('#environment-action-review').hidden = true;
      await environmentMutation('/api/environments/' + frozen.action, payload);
    } catch (error) { environmentError = error.message; $('#environments-error').textContent = error.message; }
  };
  $('#environment-live-confirm').onclick = async () => {
    if (environmentBusy || !liveApproval) return;
    const frozen = liveApproval;
    liveApproval = null; $('#environment-live-confirm').disabled = true;
    try {
      const fresh = await api('/api/environments');
      renderEnvironmentBoard(fresh);
      const stage = environmentLane('stage');
      if (stage?.sha !== frozen.sha || stage.status !== 'running' || stage.healthy !== true) throw new Error('Stage changed or is not healthy. Review live promotion again.');
      $('#environment-live-review').hidden = true;
      await environmentMutation('/api/environments/promote', {lane: 'live', sha: frozen.sha, confirmation: 'live'});
    } catch (error) { environmentError = error.message; $('#environments-error').textContent = error.message; }
  };
  $('#environment-live-cancel').onclick = () => { liveApproval = null; $('#environment-live-review').hidden = true; };
  $('#environment-branch').onchange = event => { chosenBranch = event.target.value; liveApproval = null; laneApproval = null; $('#environment-live-review').hidden = true; $('#environment-action-review').hidden = true; if (environmentBoard) renderEnvironmentBoard(environmentBoard); };
  $('#environment-preview-close').onclick = closeEnvironmentPreview;
  function clearEnvironmentHash() { if (/^#environments(?:\/(?:rapid-dev|rapid-test|stage|live))?$/.test(location.hash)) history.replaceState(null, '', location.pathname + location.search); }
  $('#environments-open').onclick = () => { history.replaceState(null, '', location.pathname + location.search + '#environments'); openEnvironments(); };
  $('#environments-close').onclick = () => { clearEnvironmentHash(); environments.close(); };
  environments.addEventListener('cancel', clearEnvironmentHash);
  environments.addEventListener('close', () => { if (environments.open) return; clearTimeout(environmentTimer); environmentRequest++; pendingPreview = null; liveApproval = null; laneApproval = null; closeEnvironmentPreview(); });
  addEventListener('hashchange', () => { if (/^#environments(?:\/(?:rapid-dev|rapid-test|stage|live))?$/.test(location.hash)) openEnvironments(); });
  pollRunningEnvironments();
  window.oiEnvironments = {
    open: openEnvironments,
    qualify: async runId => {
      if (environmentBusy) throw new Error('Wait for the current environment action.');
      history.replaceState(null, '', location.pathname + location.search + '#environments');
      await openEnvironments(false);
      await environmentMutation('/api/environments/change', {run_id: runId}, 'stage');
      if (environmentError) throw new Error(environmentError);
    }
  };
})();
