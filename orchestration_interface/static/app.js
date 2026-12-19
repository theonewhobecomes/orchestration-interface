"use strict";
const $ = (selector) => document.querySelector(selector);
const token = $('meta[name="oi-token"]').content;
const terminalStates = new Set(['completed', 'escalated', 'stopped', 'timed_out', 'failed', 'uncertain']);
const movingStates = new Set(['busy', 'running', 'evaluating', 'reviewing', 'archiving', 'thinking', 'working']);
let snapshot = null, lastMessages = "", lastOrders = "", lastRun = "", orderKey = null;
let sending = false, assessing = false, starting = false, proposal = null, displayedRun = null;
let lastRuntimeError = "", runObservedAt = 0;

async function api(path, body) {
  const options = body === undefined ? {} : {method: "POST", headers: {"Content-Type": "application/json", "X-OI-Token": token}, body: JSON.stringify(body)};
  const response = await fetch(projectUrl(path), options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Request failed");
  return result;
}
function projectUrl(path) {
  const prefix = location.pathname.match(/^\/p\/[a-f0-9]{32}\//)?.[0] || '/';
  return prefix + path.replace(/^\//, '');
}
function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

// Build semantic DOM directly. Message text never becomes HTML.
// Each secondary form keeps its live DOM and opens independently of the drawer.
function viewDialog(host) {
  return host.querySelector(':scope > dialog.section-view');
}
function showView(host) {
  const dialog = viewDialog(host);
  if (!dialog.open) {
    dialog.showModal();
    host.dispatchEvent(new Event('viewopen'));
  }
}
for (const host of document.querySelectorAll('[data-view]')) {
  const title = host.dataset.view;
  const dialog = node('dialog', undefined, 'section-view');
  dialog.setAttribute('aria-label', title);
  const header = node('div', undefined, 'panel-heading');
  const close = node('button', 'Close', 'quiet');
  close.type = 'button';
  close.onclick = () => dialog.close();
  header.append(node('h2', title), close);
  dialog.append(header, ...host.childNodes);
  const button = node('button', title, 'view-link');
  button.type = 'button';
  button.setAttribute('aria-haspopup', 'dialog');
  button.onclick = () => showView(host);
  host.append(button, dialog);
}
function detailButton(title, content, label = title) {
  const button = node('button', label, 'view-link');
  button.type = 'button';
  button.setAttribute('aria-haspopup', 'dialog');
  button.onclick = () => {
    $('#section-reader-title').textContent = title;
    $('#section-reader-content').replaceChildren(content);
    $('#section-reader').showModal();
    $('#section-reader').scrollTop = 0;
  };
  return button;
}
$('#section-reader-close').onclick = () => $('#section-reader').close();
function inlineText(parent, source) {
  const tokens = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\(https?:\/\/[^\s()]+\))/g;
  let start = 0;
  for (const match of source.matchAll(tokens)) {
    parent.append(source.slice(start, match.index));
    const part = match[0];
    if (part.startsWith('`')) parent.append(node('code', part.slice(1, -1)));
    else if (part.startsWith('**')) parent.append(node('strong', part.slice(2, -2)));
    else {
      const split = part.indexOf('](');
      let target;
      try { target = new URL(part.slice(split + 2, -1)); } catch (_) { parent.append(part); start = match.index + part.length; continue; }
      if (!['http:', 'https:'].includes(target.protocol) || target.username || target.password) { parent.append(part); start = match.index + part.length; continue; }
      const link = node('a', part.slice(1, split));
      link.href = target.href;
      link.rel = 'noopener noreferrer';
      link.target = '_blank';
      parent.append(link);
    }
    start = match.index + part.length;
  }
  parent.append(source.slice(start));
}

function formatMessage(source, documentMode = false) {
  const result = document.createDocumentFragment();
  let paragraph = [], list = null, code = null;
  const flush = () => {
    if (paragraph.length) {
      const p = node('p');
      inlineText(p, paragraph.join('\n'));
      result.append(p);
      paragraph = [];
    }
    list = null;
  };
  for (const line of source.replace(/\r\n?/g, '\n').split('\n')) {
    if (/^\s*```/.test(line)) {
      if (code) { code = null; }
      else { flush(); const pre = node('pre'); code = node('code'); pre.append(code); result.append(pre); }
      continue;
    }
    if (code) { code.append(line + '\n'); continue; }
    const hashes = line.match(/^(#{1,6})\s+(.+)/);
    const heading = hashes ? [hashes[0], hashes[2]] : line.match(/^\*\*([^*]+)\*\*\s*$/);
    const item = line.match(/^\s*([-*+]|\d+[.)])\s+(.+)/);
    if (heading) { flush(); const h = node(documentMode && hashes ? 'h' + hashes[1].length : 'h3'); inlineText(h, heading[1]); result.append(h); }
    else if (item) {
      const tag = /\d/.test(item[1]) ? 'ol' : 'ul';
      if (list?.localName !== tag) {
        flush(); list = node(tag);
        if (tag === 'ol') list.start = Number.parseInt(item[1], 10);
        result.append(list);
      }
      const li = node('li'); inlineText(li, item[2]); list.append(li);
    } else if (!line.trim()) flush();
    else { if (list) list = null; paragraph.push(line); }
  }
  flush();
  return result;
}

function copyMessage(button, source) {
  button.type = 'button';
  button.className = 'copy-message';
  button.textContent = 'Copy';
  button.setAttribute('aria-label', 'Copy message');
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(source());
      button.textContent = 'Copied';
      setTimeout(() => { button.textContent = 'Copy'; }, 1400);
    } catch { notice('Copy unavailable. Select the message text to copy it.', true); }
  };
}

let documentSource = '';
function openDocument(title, markdown, downloadUrl = null) {
  documentSource = String(markdown || '');
  $('#document-title').textContent = title;
  $('#document-content').replaceChildren(formatMessage(documentSource, true));
  $('#document-status').textContent = '';
  $('#document-download').hidden = !downloadUrl;
  $('#document-download').removeAttribute('href');
  if (downloadUrl) $('#document-download').href = downloadUrl;
  if (!$('#document-dialog').open) $('#document-dialog').showModal();
  $('#document-dialog').scrollTop = 0;
}
copyMessage($('#document-copy'), () => documentSource);
$('#document-copy').setAttribute('aria-label', 'Copy document');
$('#document-close').onclick = () => $('#document-dialog').close();
$('#project-brief-open').onclick = async () => {
  const button = $('#project-brief-open'); button.disabled = true;
  try { const value = await api('/api/assembly'); openDocument('Project brief', value.brief || 'No project brief saved.'); }
  catch (error) { notice(error.message, true); }
  finally { button.disabled = false; }
};
$('#proposal-read').onclick = () => {
  if (!proposal) return;
  const words = [`# Proposal`, proposal.objective, `## Acceptance`, ...(proposal.acceptance || []).map(check => '- ' + check), `## Bounds`, `- ${proposal.max_seconds} seconds`, `- ${proposal.max_agents} concurrent maximum`, `- ${proposal.max_retries} retries`, `- ${creditsText(proposal.estimate)} estimated credits`];
  openDocument('Proposal', words.join('\n\n'));
};
async function readBriefArtifact(runId, name) {
  const url = projectUrl(`/api/artifacts?run_id=${encodeURIComponent(runId)}&name=${encodeURIComponent(name)}`);
  const response = await fetch(url);
  const text = await response.text();
  if (!response.ok) { let error = 'Brief unavailable.'; try { error = JSON.parse(text).error || error; } catch (_) {} throw new Error(error); }
  if (text.length > 1048576) throw new Error('This brief is too large for the reader. Use its download link.');
  openDocument('Brief', text, url);
}

function notice(text, error = false) {
  $('#notice').textContent = text;
  $('#notice').classList.toggle('error', error);
}
function humanize(value) {
  const text = String(value || '').replace(/[_-]/g, ' ');
  return text ? text[0].toUpperCase() + text.slice(1) : '';
}
function activeRun(data = snapshot) {
  const run = data?.workflow?.active;
  return run && !terminalStates.has(run.status) ? run : null;
}
function directorBusy() {
  return ['busy', 'connecting'].includes(snapshot?.director?.status);
}
function controls() {
  const running = Boolean(activeRun()) || starting;
  const busy = directorBusy();
  $('#send').disabled = busy || sending || running;
  $('#prompt').disabled = running;
  $('#prompt').placeholder = running ? 'Your run is in progress…' : 'An idea, a question, a next step…';
  $('#prepare-run').disabled = busy || running || assessing || sending;
  $('#try-run').disabled = busy || running || assessing || sending;
  $('#connect').disabled = busy || running;
  $('#connect').textContent = snapshot?.director?.provider === 'unconfigured' ? 'Choose provider' : 'Check connection';
  $('#stop').hidden = !busy;
  $('#composer-state').textContent = running ? 'Workers · making' : snapshot?.mission?.status === 'running'
    ? 'Your team is working · keep talking' : 'Ask a question or describe the next change';
}
function fleet(open, focus = false) {
  $('#fleet-panel').hidden = !open;
  $('#fleet-toggle').setAttribute('aria-expanded', String(open));
  if (open) {
    $('#fleet-panel').scrollTop = 0;
    if ($('#fleet-hover-name')) $('#fleet-hover-name').textContent = '';
  }
  if (focus) $(open ? '#fleet-close' : '#fleet-toggle').focus({preventScroll: true});
}
$('#fleet-toggle').onclick = () => fleet($('#fleet-panel').hidden, true);
$('#fleet-close').onclick = () => fleet(false, true);
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && !document.querySelector('dialog[open]') && !$('#fleet-panel').hidden) fleet(false);
});
for (const button of document.querySelectorAll('[data-prompt]')) button.onclick = () => {
  $('#prompt').value = button.dataset.prompt;
  $('#prompt').focus();
};
$('#connect').onclick = async () => {
  if (snapshot?.director?.provider === 'unconfigured') return $('#setup-open').click();
  try { await api('/api/connect', {}); notice('Checking chat connection…'); await refresh(); }
  catch (error) { notice(error.message, true); }
};
$('#stop').onclick = async () => {
  try { await api('/api/stop', {}); notice('Stop requested. Waiting for the active turn.'); }
  catch (error) { notice(error.message, true); }
};
$('#chat-form').onsubmit = async (event) => {
  event.preventDefault();
  const text = $('#prompt').value.trim();
  if (!text || sending || activeRun() || starting || directorBusy()) return;
  if (snapshot?.director?.provider === 'unconfigured') return $('#setup-open').click();
  sending = true;
  controls();
  try { const result = await api('/api/chat', {text}); $('#prompt').value = ''; notice(''); await refresh(); if (result.addressed || result.mail) await window.oiCoordination?.addressed(); }
  catch (error) { notice(error.message, true); }
  finally { sending = false; controls(); }
};
$('#prompt').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && !matchMedia('(pointer: coarse)').matches) {
    event.preventDefault();
    if (!$('#send').disabled) $('#chat-form').requestSubmit();
  }
});

function openRun(example = false) {
  if (activeRun() || starting || directorBusy()) return;
  $('#run-form').reset();
  $('#feature-scope').hidden = true;
  proposal = null;
  $('#run-error').textContent = '';
  $('#custom-duration-label').hidden = true;
  $('#custom-duration').disabled = true;
  $('#proposal-review').hidden = true;
  $('#run-form').hidden = false;
  $('#run-dialog-title').textContent = 'Prepare a run';
  $('#run-dialog-step').textContent = 'A SMALL, BOUNDED START';
  const previous = [...(snapshot?.messages || [])].reverse().find(message => message.role === 'user');
  $('#run-objective').value = example ? 'Create a small, calming focus timer with start, pause and reset controls.' : ($('#prompt').value.trim() || previous?.text || '');
  $('#run-acceptance').value = example ? 'Start, pause and reset controls have event handlers.\nResponsive CSS supports narrow and wide screens.\nThe page includes brief instructions for using the timer.' : '';
  if (example) $('#run-form').elements.workflow.value = 'scaffold';
  $('#run-dialog').showModal();
  $('#run-objective').focus();
}
$('#prepare-run').onclick = () => openRun();
$('#try-run').onclick = () => openRun(true);
$('#run-close').onclick = () => { if (!starting && !assessing) $('#run-dialog').close(); };
$('#run-dialog').addEventListener('cancel', event => { if (starting || assessing) event.preventDefault(); });
for (const input of document.querySelectorAll('[name="duration"]')) input.onchange = () => {
  $('#custom-duration-label').hidden = $('#run-form').elements.duration.value !== 'custom';
  $('#custom-duration').disabled = $('#custom-duration-label').hidden;
};
function lines(value) {
  return String(value || '').split('\n').map(line => line.trim()).filter(Boolean);
}
for (const input of document.querySelectorAll('[name="workflow"]')) input.onchange = () => {
  $('#feature-scope').hidden = $('#run-form').elements.workflow.value !== 'feature';
};
$('#run-form').onsubmit = async (event) => {
  event.preventDefault();
  if (assessing || starting) return;
  const form = new FormData(event.target);
  const duration = form.get('duration');
  const seconds = duration === 'custom' ? Math.round(Number($('#custom-duration').value) * 60) : Number(duration);
  if (!Number.isFinite(seconds) || seconds < 60 || seconds > 1800) {
    $('#run-error').textContent = 'Choose a time between 1 and 30 minutes.';
    return;
  }
  const request = {objective: String(form.get('run_objective')).trim(), acceptance: lines(form.get('run_acceptance')), workflow: form.get('workflow'), max_seconds: seconds, max_agents: Number(form.get('max_agents')), max_retries: Number(form.get('max_retries'))};
  if (request.workflow === 'feature') {
    request.base_sha = String(form.get('base_sha')).trim();
    request.paths = lines(form.get('paths'));
  }
  if (!request.objective || !request.acceptance.length) {
    $('#run-error').textContent = 'Add an objective and at least one acceptance check.';
    return;
  }
  assessing = true;
  $('#run-assess').disabled = true;
  $('#run-close').disabled = true;
  $('#run-assess').textContent = 'Preparing…';
  $('#run-error').textContent = '';
  controls();
  try {
    const result = await api('/api/runs/assess', request);
    proposal = JSON.parse(JSON.stringify(result.proposal || result));
    if (!proposal.id) throw new Error('The proposal did not include an ID. Please try again.');
    renderProposal(proposal);
  } catch (error) { $('#run-error').textContent = error.message; }
  finally {
    assessing = false;
    $('#run-assess').disabled = false;
    $('#run-close').disabled = false;
    $('#run-assess').textContent = 'Review run';
    controls();
  }
};
function creditsText(estimate) {
  if (estimate === null || estimate === undefined) return 'Unavailable';
  if (typeof estimate === 'number') return `~${estimate.toLocaleString()}`;
  if (typeof estimate === 'string') return estimate.replace(/\$/g, '');
  const low = estimate.credits_min ?? estimate.min_credits ?? estimate.low;
  const high = estimate.credits_max ?? estimate.max_credits ?? estimate.high;
  if (low !== undefined && high !== undefined) return `~${low}–${high}`;
  const credits = estimate.rough_credits ?? estimate.credits ?? estimate.estimated_credits ?? estimate.credit_range ?? estimate.range;
  if (Array.isArray(credits)) return `~${credits.join('–')}`;
  if (credits !== undefined && typeof credits !== 'object') return `~${String(credits).replace(/\$/g, '')}`;
  return 'Unavailable';
}
function renderProposal(value) {
  $('#proposal-objective').textContent = value.objective;
  $('#proposal-acceptance').replaceChildren(...(value.acceptance || []).map(check => node('li', check)));
  $('#proposal-workflow').textContent = value.workflow === 'feature' ? 'Feature change · ' + value.base_sha + ' · ' + value.paths.join(', ') : value.workflow === 'scaffold' ? 'Working page · HTML, CSS & JS' : 'Implementation brief';
  const minutes = Math.round(Number(value.max_seconds) / 6) / 10;
  const concurrency = value.selected_concurrency ? `${value.selected_concurrency} concurrent (cap ${value.max_agents})` : `up to ${value.max_agents} concurrent`;
  $('#proposal-budget').textContent = `${minutes} min · ${concurrency} · ${value.max_retries} ${Number(value.max_retries) === 1 ? 'retry' : 'retries'}`;
  $('#proposal-credits').textContent = creditsText(value.estimate);
  const risk = value.risk;
  $('#proposal-risk').textContent = typeof risk === 'object' && risk ? (risk.summary || risk.level || risk.description || 'Review required') : humanize(risk || 'Not provided');
  $('#proposal-roles').replaceChildren(...(value.roles || []).map(role => {
    const chip = node('span', undefined, 'role-chip');
    chip.append(node('strong', typeof role === 'string' ? humanize(role) : humanize(role.name || role.role || 'Agent')));
    const model = typeof role === 'string' ? value.model : role.model;
    const effort = typeof role === 'string' ? value.effort : role.effort;
    if (model || effort) chip.append(node('small', [model, effort].filter(Boolean).join(' · ')));
    return chip;
  }));
  $('#proposal-estimate-note').textContent = value.estimate?.note || value.estimate?.disclaimer || 'Rough credits are an estimate; actual usage may vary.';
  $('#run-form').hidden = true;
  $('#proposal-review').hidden = false;
  $('#run-dialog-title').textContent = 'Ready to run?';
  $('#run-dialog-step').textContent = 'YOUR PROPOSAL';
  $('#run-start').focus();
}
$('#run-edit').onclick = () => {
  proposal = null;
  $('#proposal-review').hidden = true;
  $('#run-form').hidden = false;
  $('#run-error').textContent = '';
  $('#run-dialog-title').textContent = 'Prepare a run';
  $('#run-dialog-step').textContent = 'A SMALL, BOUNDED START';
  $('#run-objective').focus();
};
$('#run-start').onclick = async () => {
  if (!proposal || starting || activeRun()) return;
  starting = true;
  $('#run-start').disabled = true;
  $('#run-edit').disabled = true;
  $('#run-close').disabled = true;
  $('#run-start').textContent = 'Starting…';
  $('#run-error').textContent = '';
  controls();
  try {
    await api('/api/runs/start', {proposal_id: proposal.id});
    $('#run-dialog').close();
    notice('');
    await refresh();
    $('#run-region').scrollIntoView({block: 'nearest'});
  } catch (error) { $('#run-error').textContent = error.message; }
  finally {
    starting = false;
    $('#run-start').disabled = false;
    $('#run-edit').disabled = false;
    $('#run-close').disabled = false;
    $('#run-start').textContent = 'Run';
    controls();
  }
};
function timestamp(value) {
  if (typeof value === 'number') return value < 1e12 ? value * 1000 : value;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : 0;
}
function currentRun(data) {
  if (data.workflow?.active) return data.workflow.active;
  return [...(data.workflow?.runs || [])].sort((a, b) => timestamp(b.started || b.created) - timestamp(a.started || a.created))[0] || null;
}
function light(status, label) {
  const dot = node('span', undefined, 'session-light');
  dot.dataset.state = movingStates.has(status) ? 'active' : status === 'completed' ? 'complete' : ['failed', 'uncertain', 'escalated', 'timed_out'].includes(status) ? 'attention' : 'idle';
  dot.title = label;
  dot.setAttribute('aria-label', label);
  return dot;
}
function phaseLabel(run) {
  const terminal = {completed: 'Ready to inspect', escalated: 'Needs your attention', stopped: 'Stopped', timed_out: 'Time limit reached', failed: 'Failed', uncertain: 'State uncertain'};
  return terminal[run.status] || humanize(run.phase || run.status || 'Preparing');
}
function updateRunClock() {
  const clock = $('#run-time');
  const progress = $('#run-progress');
  if (!clock || !displayedRun) return;
  const run = displayedRun;
  if (terminalStates.has(run.status)) { clock.textContent = ''; return; }
  const started = timestamp(run.started);
  if (!started && !Number.isFinite(run.remaining_seconds)) { clock.textContent = `Up to ${Math.round(run.max_seconds / 60)} min`; return; }
  const remaining = Math.max(0, Math.ceil(Number.isFinite(run.remaining_seconds) ? run.remaining_seconds - (Date.now() - runObservedAt) / 1000 : Number(run.max_seconds) - (Date.now() - started) / 1000));
  clock.textContent = remaining ? `${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, '0')} left` : 'Time limit reached';
  if (progress) progress.style.width = `${Math.max(0, Math.min(100, remaining / Number(run.max_seconds) * 100))}%`;
}
function renderRun(data) {
  const run = currentRun(data);
  displayedRun = run;
  runObservedAt = Date.now();
  const lesson = run?.status === 'completed' ? (data.workflow?.lessons || []).find(item => item.run_id === run.id && typeof item.text === 'string') : null;
  const serialized = JSON.stringify({run, lesson});
  if (serialized === lastRun) { updateRunClock(); return; }
  lastRun = serialized;
  const region = $('#run-region');
  region.replaceChildren();
  if (!run) return;
  const finished = terminalStates.has(run.status);
  const card = node('article', undefined, 'run-card');
  card.dataset.state = finished ? run.status : 'active';
  const header = node('div', undefined, 'run-heading');
  const label = node('div', undefined, 'run-phase');
  label.append(light(run.status, phaseLabel(run)), node('strong', phaseLabel(run)));
  const clock = node('span', '', 'run-time'); clock.id = 'run-time'; clock.setAttribute('aria-live', 'off');
  header.append(label, clock);
  card.append(header, node('p', run.objective, 'run-objective'));
  const agents = Array.isArray(run.agents) ? run.agents : [];
  const footer = node('div', undefined, 'run-footer');
  if (agents.length) {
    const list = node('div', undefined, 'agent-list');
    for (const agent of agents) {
      const row = node('div', undefined, 'agent-row');
      const title = node('div');
      title.append(node('strong', humanize(agent.role || agent.name || 'Agent')));
      if (agent.model) title.append(node('small', agent.model));
      row.append(title, node('span', humanize(agent.status || 'Pending')));
      list.append(row);
    }
    footer.append(detailButton('Sessions', list, agents.length + (agents.length === 1 ? ' session' : ' sessions')));
  } else if (!finished) footer.append(node('span', 'Preparing…', 'run-small'));
  if (!finished) {
    const stop = node('button', 'Stop run', 'quiet'); stop.id = 'run-stop';
    stop.onclick = async () => {
      stop.disabled = true;
      try { await api('/api/runs/stop', {}); notice('Stop requested. Waiting for the run to finish.'); await refresh(); }
      catch (error) { notice(error.message, true); stop.disabled = false; }
    };
    footer.append(stop);
  }
  card.append(footer);
  if (run.summary) card.append(node('p', typeof run.summary === 'string' ? run.summary : (run.summary.text || JSON.stringify(run.summary)), 'run-summary'));
  if (run.error) card.append(node('p', run.error, 'form-error'));
  if (Array.isArray(run.artifacts) && run.artifacts.length) {
    const brief = finished && run.artifacts.find(artifact => (typeof artifact === 'string' ? artifact : artifact.name) === 'brief.md');
    if (brief) {
      const actions = node('div', undefined, 'run-document-actions'), read = node('button', 'Read brief');
      read.onclick = async () => { read.disabled = true; try { await readBriefArtifact(run.id, 'brief.md'); } catch (error) { notice(error.message, true); } finally { read.disabled = false; } };
      actions.append(read); card.append(actions);
    }
    const artifacts = node('div', undefined, 'artifact-links');
    for (const artifact of run.artifacts) {
      const name = typeof artifact === 'string' ? artifact : artifact.name;
      if (!name) continue;
      const link = node('a', name);
      link.href = projectUrl(`/api/artifacts?run_id=${encodeURIComponent(run.id)}&name=${encodeURIComponent(name)}`);
      link.setAttribute('download', '');
      artifacts.append(link);
    }
    card.append(detailButton('Files', artifacts));
    if (run.proposal?.workflow === 'feature' && run.status === 'completed') {
      const local = node('button', 'Qualify locally', 'quiet');
      const localResult = node('p', '', 'form-footnote');
      local.onclick = async () => {
        local.disabled = true;
        try { await window.oiEnvironments.qualify(run.id); }
        catch (error) { localResult.textContent = error.message; }
        finally { local.disabled = false; }
      };
      card.append(local, localResult);
      const actions = node('div', undefined, 'view-actions');
      const result = node('p', '', 'form-footnote');
      for (const [lane,label] of [['system','System'], ['target','Target app']]) {
        const button = node('button', label, 'quiet');
        button.onclick = async () => {
          try {
            const order = await api('/api/delivery/prepare', {run_id: run.id, lane});
            result.textContent = 'Prepared for separate publication approval · ' + order.id;
          } catch (error) { result.textContent = error.message; }
        };
        actions.append(button);
      }
      actions.append(result); card.append(detailButton('Prepare for GitLab', actions));
    }
  }
  if (lesson) {
    card.append(detailButton('Lesson', node('p', lesson.text)));
  }
  if (!finished) {
    const track = node('div', undefined, 'run-progress-track'); track.setAttribute('aria-hidden', 'true');
    const progress = node('div'); progress.id = 'run-progress'; track.append(progress); card.append(track);
  }
  region.append(card);
  updateRunClock();
}
setInterval(updateRunClock, 1000);

$('#new-order').onclick = () => {
  $('#order-form').reset(); $('#order-error').textContent = ''; orderKey = crypto.randomUUID();
  $('#order-dialog').showModal();
};
$('#order-close').onclick = () => $('#order-dialog').close();
$('#order-form').onsubmit = async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  const contract = {schema_version: 1, objective: form.get('objective'), team: form.get('team'), scope: lines(form.get('scope')), acceptance: lines(form.get('acceptance')), budget: {max_seconds: 900, max_turns: 6, max_tool_calls: 60}};
  $('#order-submit').disabled = true;
  try {
    await api('/api/orders', {contract, request_key: orderKey});
    $('#order-dialog').close(); notice('Work order queued.'); await refresh();
  } catch (error) { $('#order-error').textContent = error.message; }
  finally { $('#order-submit').disabled = false; }
};
let lastPartial = '';
copyMessage($('#stream-copy'), () => lastPartial || '');
function render(data) {
  snapshot = data;
  const runtime = data.director || {status: 'disconnected'};
  const busy = ['busy', 'connecting'].includes(runtime.status);
  const run = activeRun(data);
  const provider = {codex: 'Codex', featherless: 'Featherless', local: 'Local model', compatible: 'Compatible HTTP'}[runtime.provider];
  $('#connection-status').textContent = run ? 'Run in progress' : provider
    ? `${provider} chat · ${runtime.status === 'busy' ? 'thinking' : runtime.status}` : 'No chat provider selected';
  $('#connection-light').dataset.state = run || runtime.status === 'busy' ? 'active' : ['ready', 'connected'].includes(runtime.status) ? 'complete' : runtime.status === 'connecting' ? 'connecting' : 'idle';
  controls();
  window.oiCoordination?.render();
  if (runtime.error && runtime.error !== lastRuntimeError) notice(runtime.error, true);
  lastRuntimeError = runtime.error || '';
  const transcript = $('#transcript');
  const atBottom = transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 100;
  const messages = data.messages || [];
  const serialized = JSON.stringify(messages);
  if (serialized !== lastMessages) {
    lastMessages = serialized;
    $('#messages').replaceChildren(...messages.map(message => {
      const article = node('article', undefined, `message ${['user', 'assistant', 'system'].includes(message.role) ? message.role : 'system'}`);
      const head = node('div', undefined, 'message-head');
      head.append(node('span', {user: 'You', assistant: 'Orchestrator', system: 'Controller'}[message.role] || 'Controller', 'speaker'));
      const copy = node('button'); copyMessage(copy, () => message.text); head.append(copy);
      const body = node('div', undefined, 'message-body'); body.append(formatMessage(message.text));
      article.append(head, body);
      return article;
    }));
  }
  $('#welcome').hidden = messages.length > 0 || busy || Boolean(currentRun(data));
  $('#stream').hidden = !runtime.partial;
  if (lastPartial !== runtime.partial) {
    lastPartial = runtime.partial;
    $('#stream .message-body').replaceChildren(formatMessage(runtime.partial || ''));
  }
  renderRun(data);
  if (atBottom) transcript.scrollTop = transcript.scrollHeight;
  const teams = data.fleet?.teams || [];
  if (!$('#order-team').children.length) {
    for (const team of teams) {
      const option = node('option', team.name); option.value = team.id; $('#order-team').append(option);
    }
  }
  const orders = JSON.stringify(data.orders || []);
  if (orders !== lastOrders) {
    lastOrders = orders;
    $('#orders').replaceChildren();
    if (!data.orders?.length) $('#orders').append(node('p', 'No saved orders.', 'panel-note'));
    for (const order of data.orders || []) {
      const row = node('div', undefined, 'order');
      row.append(node('small', `${order.contract.team} · ${order.status}`), node('p', order.contract.objective));
      if (order.status === 'queued') {
        const cancel = node('button', 'Cancel order', 'quiet');
        cancel.onclick = async () => {
          try { await api('/api/orders/cancel', {id: order.id, revision: order.revision}); await refresh(); }
          catch (error) { notice(error.message, true); }
        };
        row.append(cancel);
      }
      $('#orders').append(row);
    }
  }
}
async function refresh() {
  try { render(await api('/api/state')); }
  catch (error) {
    $('#connection-status').textContent = 'Controller · unreachable';
    $('#connection-light').dataset.state = 'attention';
    notice(error.message, true);
  }
}
async function poll() {
  await refresh();
  setTimeout(poll, activeRun() || ['busy', 'connecting'].includes(snapshot?.director?.status) ? 450 : 1800);
}
let fleetBoard = null, selectedAgent = null, fleetSignature = '', openingAgent = false, stoppingFleet = false;
const sprintDuties = {'decomposition.dependency_mapper': 'Decomposer', 'execution.dependency_coordinator': 'Sprint planner', 'recomposition.interface_reviewer': 'Validator', 'verification.adversarial_reviewer': 'Truthsayer', 'standards.standards_reviewer': 'Teacher', 'decomposition.calendar_specialist': 'Scheduler'};
const fleetStates = new Set(['online', 'offline', 'warning', 'failed']);
const activityStates = new Set(['configured', 'idle', 'queued', 'working', 'checking', 'blocked', 'completed', 'uncertain']);
const activeEvidence = new Set(['worker.turn.started', 'operation.step.started', 'director.turn.started', 'legacy_session']);
if (!document.body.hasAttribute('data-full-catalog')) document.body.dataset.fullCatalog = 'true';
$('#full-catalog-toggle').setAttribute('aria-expanded', String(document.body.dataset.fullCatalog === 'true'));
$('#full-catalog-toggle').textContent = document.body.dataset.fullCatalog === 'true' ? 'Hide full catalog' : 'Full catalog';
function observedActivity(agent) {
  const value = agent.activity && activityStates.has(agent.activity.state) ? agent.activity : null;
  if (!value) return {state: ['warning', 'failed'].includes(agent.state) ? 'blocked' : 'configured', active: false,
    operation: ['warning', 'failed'].includes(agent.state) ? agent.detail || 'Inspect the last status' : 'Configured; no observed operation', evidence: []};
  const evidence = Array.isArray(value.evidence) ? value.evidence : [];
  const active = value.active === true && ['working', 'checking'].includes(value.state) &&
    evidence.some(row => row && activeEvidence.has(row.kind) && typeof row.id === 'string' && row.id);
  if ((value.active || ['working', 'checking'].includes(value.state)) && !active) return {...value, evidence, state: 'uncertain', active: false, operation: 'Active operation has no attributable start receipt'};
  if (!active && agent.state === 'warning') return {...value, evidence, state: 'blocked', active: false, operation: agent.detail || 'Inspect the role contract'};
  return {...value, evidence, active};
}
function activityLabel(activity) {
  if (activity.state === 'completed') return 'Completed · idle now';
  if (activity.active && activity.activity_kind === 'provider_request' && !activity.remote_execution_confirmed) return 'Awaiting provider';
  if (activity.active && activity.activity_kind === 'controller_operation') return activity.state === 'checking' ? 'Controller checking' : 'Controller working';
  return humanize(activity.state);
}
function activityDetails(agent, activity) {
  let panel = $('#agent-activity');
  if (!panel) {
    panel = node('section', undefined, 'agent-activity'); panel.id = 'agent-activity';
    panel.setAttribute('aria-label', 'Observed role activity'); $('#agent-card-detail').after(panel);
  }
  const rows = [];
  const append = (label, value) => { if (value !== undefined && value !== null && value !== '') rows.push(node('dt', label), node('dd', String(value))); };
  append('Current operation', activity.operation);
  if (agent.detail && agent.detail !== agent.responsibility) append('Contract / connection', agent.detail);
  if (Number.isFinite(activity.as_of)) append('Observed at', new Date(activity.as_of * 1000).toLocaleString());
  append('Run', activity.run_id); append('Task', activity.task_id); append('Receipt', activity.receipt_id);
  if (activity.provider || activity.model) append('Executor', [activity.provider, activity.model].filter(Boolean).join(' · '));
  const last = activity.last_result;
  if (last) {
    append('Last result', humanize(last.status));
    append('Result evidence', ({inference: 'Provider generation observed; acceptance is separate', controller: 'Controller or human evidence recorded', unverified: 'Generation unverified'})[last.verification] || 'Recorded evidence');
    append('Result receipt', last.receipt_id);
  }
  const counts = activity.counts || {};
  if (['completed', 'failed', 'uncertain'].some(key => Number.isInteger(counts[key]) && counts[key] > 0)) {
    append('Operation receipts', ['completed', 'failed', 'uncertain'].filter(key => Number.isInteger(counts[key])).map(key => `${counts[key]} ${key}`).join(' · '));
  }
  const knowledge = agent.knowledge;
  if (knowledge && typeof knowledge === 'object') {
    for (const [key, label] of [['experience_count', 'Retained experiences'], ['candidate_count', 'Candidate lessons'], ['evidence_verified_count', 'Evidence-backed lessons'], ['adopted_count', 'Adopted lessons'], ['invalidated_count', 'Invalidated lessons']]) {
      if (Number.isInteger(knowledge[key]) && knowledge[key] >= 0) append(label, knowledge[key]);
    }
  }
  const detail = node('dl'); detail.append(...rows);
  const evidence = node('p', (activity.evidence || []).map(row => row.id).filter(Boolean).join(' · '), 'activity-evidence');
  panel.replaceChildren(detail, ...(evidence.textContent ? [evidence] : []));
}
function fleetNumber(value) { return typeof value === 'number' && Number.isFinite(value) ? value.toLocaleString(undefined, {maximumFractionDigits: 4}) : typeof value === 'string' && /^\d+(?:\.\d+)?$/.test(value) ? value : null; }
function showFleetName(tile) {
  const tip = $('#fleet-hover-name');
  tip.textContent = tile?.title || '';
  if (!tile) return;
  const origin = $('.fleet-board-wrap').getBoundingClientRect(), bounds = tile.getBoundingClientRect();
  tip.style.left = Math.max(0, Math.min(bounds.left - origin.left, $('#teams').offsetWidth - tip.offsetWidth)) + 'px';
  tip.style.top = (bounds.top - origin.top - tip.offsetHeight - 5) + 'px';
}
function renderAgentCard() {
  const agent = fleetBoard?.agents?.find(row => row.id === selectedAgent);
  $('#agent-card').hidden = !agent;
  if (!agent) return;
  $('#agent-card-name').textContent = agent.name;
  $('#agent-card-role').textContent = [agent.team, agent.assignment, agent.role].filter(Boolean).join(' · ');
  $('#agent-card-tools').textContent = Array.isArray(agent.tools) && agent.tools.length ? 'Tools · ' + agent.tools.join(', ') : '';
  $('#agent-card-detail').textContent = agent.responsibility || agent.detail || '';
  const activity = observedActivity(agent);
  $('#agent-card-state').textContent = activityLabel(activity);
  $('#agent-card-state').dataset.activity = activity.state;
  activityDetails(agent, activity);
  $('#agent-open').disabled = openingAgent || agent.folder_available === false;
  for (const tile of $('#teams').querySelectorAll('.agent-tile')) tile.setAttribute('aria-pressed', String(tile.dataset.agent === selectedAgent));
}
let agentProfile = null, agentProfileRequest = 0, agentSettingsBusy = false;
let desktopState = null, desktopBusy = false, desktopStopping = false, desktopSession = null, desktopStepRequest = null;
function selectAgent(id, focus = false) {
  selectedAgent = id; agentProfile = null; desktopSession = null; desktopStepRequest = null;
  $('#agent-open-status').textContent = ''; $('#agent-settings-status').textContent = '';
  $('#agent-desktop-status').textContent = ''; $('#agent-desktop-image').hidden = true;
  $('#agent-desktop-image').removeAttribute('src'); $('#agent-desktop-consent').checked = false;
  $('#agent-desktop-task').value = ''; viewDialog($('#agent-desktop')).close();
  renderAgentCard(); loadAgentProfile(id); $('#agent-card').scrollIntoView({block: 'nearest'});
  window.dispatchEvent(new CustomEvent('oi:actor-selected', {detail: {id}}));
  if (focus) { $('#agent-card-close').focus({preventScroll: true}); }
}
async function loadAgentProfile(id) {
  const request = ++agentProfileRequest;
  $('#agent-settings-save').disabled = true;
  try {
    const profile = await api('/api/fleet/role?id=' + encodeURIComponent(id));
    if (request !== agentProfileRequest || selectedAgent !== id) return;
    agentProfile = profile;
    $('#agent-setting-name').value = profile.name || '';
    $('#agent-setting-instructions').value = profile.instructions || '';
    $('#agent-setting-desktop').value = profile.desktop || 'off';
    $('#agent-settings-save').disabled = agentSettingsBusy;
    $('#agent-open').disabled = openingAgent || profile.folder_available === false;
    if (viewDialog($('#agent-desktop')).open) renderDesktop();
  } catch (error) { if (selectedAgent === id) $('#agent-settings-status').textContent = error.message; }
}
$('#agent-settings-form').onsubmit = async event => {
  event.preventDefault();
  if (agentSettingsBusy || !agentProfile || !event.target.reportValidity()) return;
  const id = selectedAgent;
  agentSettingsBusy = true; $('#agent-settings-save').disabled = true;
  try {
    const value = await api('/api/fleet/role', {id, name: $('#agent-setting-name').value.trim(), instructions: $('#agent-setting-instructions').value.trim(), desktop: $('#agent-setting-desktop').value});
    if (selectedAgent === id) { agentProfile = value; $('#agent-settings-status').textContent = 'Saved · applies to future turns.'; renderDesktop(); }
    await refreshFleetBoard();
  } catch (error) { if (selectedAgent === id) $('#agent-settings-status').textContent = error.message; }
  finally { agentSettingsBusy = false; $('#agent-settings-save').disabled = !agentProfile; }
};
function desktopExpiry(value) {
  const numeric = Number(value), date = new Date(Number.isFinite(numeric) ? numeric * (numeric < 1e12 ? 1000 : 1) : value);
  return Number.isFinite(date.getTime()) ? date.toLocaleTimeString() : 'unreported';
}
function currentDesktopSession() { return desktopState?.sessions?.find(session => session.id === desktopSession && session.role_id === selectedAgent); }
function renderDesktop() {
  if (!viewDialog($('#agent-desktop')).open) return;
  const capabilities = desktopState || {}, available = capabilities.available === true;
  $('#agent-desktop-availability').textContent = available ? `${capabilities.backend || 'Desktop'} · ${capabilities.input_available ? 'scoped input available' : 'observation available'}` : capabilities.reason || 'Desktop is unavailable on this controller.';
  const monitor = $('#agent-desktop-monitor'), chosenMonitor = monitor.value;
  monitor.replaceChildren(...(capabilities.monitors || []).map(row => { const option = node('option', `${row.name || row.id} · ${row.width} × ${row.height}`); option.value = row.id; return option; }));
  if ([...monitor.options].some(option => option.value === chosenMonitor)) monitor.value = chosenMonitor;
  const sessions = (capabilities.sessions || []).filter(row => row.role_id === selectedAgent && !['stopped', 'expired', 'failed'].includes(row.status));
  const select = $('#agent-desktop-session');
  const fresh = node('option', 'New bound role session'); fresh.value = '';
  select.replaceChildren(fresh, ...sessions.map(row => { const option = node('option', `${String(row.id).slice(0, 8)} · ${row.monitor_id} · ${row.mode}`); option.value = row.id; return option; }));
  if (sessions.some(row => row.id === desktopSession)) select.value = desktopSession;
  else desktopSession = null;
  const active = currentDesktopSession(), permission = agentProfile?.desktop || 'off';
  $('#agent-desktop-task').placeholder = active?.mode === 'full-send' ? 'Click the Save button, or Move to the search field…' : 'Describe what is visible on this monitor…';
  const mode = $('#agent-desktop-mode');
  mode.querySelector('[value="full-send"]').disabled = permission !== 'full-send' || capabilities.input_available !== true;
  if (mode.value === 'full-send' && mode.querySelector('[value="full-send"]').disabled) mode.value = 'safe';
  $('#agent-desktop-scope').textContent = active ? `Role ${selectedAgent} · session ${active.worker_session_id || active.id} · monitor ${active.monitor_id} · ${active.mode}${active.expires_at ? ' · expires ' + desktopExpiry(active.expires_at) : ''}` : `Role ${selectedAgent} · a dedicated session will bind this monitor. ${permission === 'off' ? 'Save Safe or Full send permission in Agent settings to begin.' : 'Each step sends the selected monitor’s current frame to Codex. Full send permits one scoped pointer action.'}`;
  monitor.disabled = mode.disabled = desktopBusy || Boolean(active);
  select.disabled = desktopBusy;
  $('#agent-desktop-start').hidden = Boolean(active);
  $('#agent-desktop-start').disabled = desktopBusy || !available || !monitor.value || permission === 'off' || !agentProfile;
  $('#agent-desktop-stop').hidden = !active; $('#agent-desktop-stop').disabled = desktopStopping;
  $('#agent-desktop-instruction').hidden = !active;
  $('#agent-desktop-step').disabled = $('#agent-desktop-frame').disabled = desktopBusy || !active;
  $('.desktop-consent').hidden = Boolean(active);
}
async function refreshDesktop() {
  try { desktopState = await api('/api/desktop'); renderDesktop(); }
  catch (error) { $('#agent-desktop-availability').textContent = error.message; $('#agent-desktop-start').disabled = true; }
}
$('#agent-desktop').addEventListener('viewopen', () => { if (viewDialog($('#agent-desktop')).open) refreshDesktop(); });
$('#agent-desktop-session').onchange = event => { desktopSession = event.target.value || null; $('#agent-desktop-status').textContent = ''; $('#agent-desktop-image').hidden = true; $('#agent-desktop-image').removeAttribute('src'); renderDesktop(); };
$('#agent-desktop-form').onsubmit = async event => {
  event.preventDefault();
  if (desktopBusy || !agentProfile || !event.target.reportValidity() || $('#agent-desktop-start').disabled) return;
  const id = selectedAgent;
  desktopBusy = true; renderDesktop();
  try {
    const result = await api('/api/desktop/start', {role_id: id, monitor_id: $('#agent-desktop-monitor').value, mode: $('#agent-desktop-mode').value});
    if (selectedAgent === id) { desktopSession = result.session?.id || result.id; $('#agent-desktop-consent').checked = false; $('#agent-desktop-status').textContent = 'Bound session started · 5 minutes.'; }
    await refreshDesktop();
  } catch (error) { if (selectedAgent === id) $('#agent-desktop-status').textContent = error.message; }
  finally { desktopBusy = false; renderDesktop(); }
};
async function desktopAction(action) {
  const session = currentDesktopSession();
  if (!session || desktopStopping || (desktopBusy && action !== 'stop')) return;
  const task = $('#agent-desktop-task').value.trim();
  if (action === 'step' && !task) { $('#agent-desktop-status').textContent = 'Enter one instruction for this session.'; $('#agent-desktop-task').focus(); return; }
  const role = selectedAgent, id = session.id;
  if (action === 'stop') desktopStopping = true;
  else desktopBusy = true;
  renderDesktop();
  try {
    if (session.mode === 'full-send' && action !== 'stop') {
      $('#agent-desktop-status').textContent = 'Focus the target window. Capturing in 3 seconds…';
      await new Promise(resolve => setTimeout(resolve, 3000));
      if (desktopStopping || selectedAgent !== role || desktopSession !== id || !viewDialog($('#agent-desktop')).open) return;
    }
    if (action === 'step' && (desktopStepRequest?.id !== id || desktopStepRequest?.task !== task)) desktopStepRequest = {id, task, request_id: crypto.randomUUID()};
    const result = await api('/api/desktop/' + action, action === 'step' ? desktopStepRequest : {id});
    if (action === 'step') desktopStepRequest = null;
    if (selectedAgent !== role || desktopSession !== id) return;
    if (action === 'frame') {
      if (result.mime !== 'image/png' || typeof result.data !== 'string' || !/^[A-Za-z0-9+/=]+$/.test(result.data)) throw new Error('Desktop frame was not a PNG.');
      $('#agent-desktop-image').src = 'data:image/png;base64,' + result.data; $('#agent-desktop-image').hidden = false;
      $('#agent-desktop-status').textContent = result.input_ready === false && session.mode === 'full-send' ? result.input_reason : 'Frame captured from the selected session.';
    } else if (action === 'stop') {
      desktopSession = null; $('#agent-desktop-image').hidden = true; $('#agent-desktop-image').removeAttribute('src');
      $('#agent-desktop-status').textContent = result.stopped ? 'Session stopped.' : 'Stop was not confirmed.';
    } else $('#agent-desktop-status').textContent = result.summary || 'Step returned without a summary.';
    await refreshDesktop();
  } catch (error) { if (selectedAgent === role && desktopSession === id) $('#agent-desktop-status').textContent = error.message; }
  finally {
    if (action === 'stop') desktopStopping = false;
    else desktopBusy = false;
    renderDesktop();
  }
}
$('#agent-desktop-stop').onclick = () => desktopAction('stop');
$('#agent-desktop-step').onclick = () => desktopAction('step');
$('#agent-desktop-frame').onclick = () => desktopAction('frame');
function replicaLink(selector, replica) {
  const link = $(selector);
  link.hidden = true;
  link.removeAttribute('href');
  if (replica?.status !== 'ready' || typeof replica.url !== 'string') return;
  try {
    const url = new URL(replica.url);
    if (url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
      link.href = url.href;
      link.hidden = false;
    }
  } catch (_) { /* A malformed replica address is not an openable result. */ }
}
function renderFleetBoard(value) {
  if (!Array.isArray(value.agents)) throw new Error('Agent board unavailable');
  fleetBoard = value;
  const signature = JSON.stringify(value.agents);
  if (signature !== fleetSignature) {
    const focused = document.activeElement?.dataset.agent;
    fleetSignature = signature;
    const groups = new Map();
    for (const agent of value.agents) {
      const team = agent.team || 'Shared';
      if (!groups.has(team)) groups.set(team, []);
      groups.get(team).push(agent);
    }
    $('#teams').replaceChildren(...[...groups].map(([team, agents]) => {
      const group = node('section', undefined, 'fleet-team');
      group.setAttribute('aria-label', team);
      const title = node('h3', team); title.append(node('small', String(agents.length)));
      const tiles = node('div', undefined, 'fleet-team-tiles');
      tiles.append(...agents.map(agent => {
        const activity = observedActivity(agent);
        const tile = node('button', undefined, 'agent-tile');
        tile.type = 'button'; tile.dataset.agent = agent.id;
        tile.dataset.state = fleetStates.has(agent.state) ? agent.state : 'warning';
        tile.dataset.activity = activity.state;
        tile.dataset.active = String(activity.active);
        tile.title = `${agent.name} · ${activityLabel(activity)}${activity.operation ? ' · ' + activity.operation : ''}`;
        tile.setAttribute('aria-label', `${agent.name} · ${agent.responsibility || agent.assignment || agent.role || agent.kind || 'role'} · ${activityLabel(activity)}${activity.operation ? ' · ' + activity.operation : ''}`);
        tile.setAttribute('aria-controls', 'agent-card');
        tile.setAttribute('aria-describedby', 'fleet-hover-name');
        tile.setAttribute('aria-pressed', String(agent.id === selectedAgent));
        if (agent.kind === 'manager') { tile.classList.add('manager-tile'); tile.append(node('span', 'M', 'tile-kind')); }
        tile.onmouseenter = tile.onfocus = () => showFleetName(tile);
        tile.onmouseleave = tile.onblur = () => showFleetName(document.activeElement?.classList.contains('agent-tile') ? document.activeElement : null);
        tile.onclick = () => selectAgent(agent.id);
        return tile;
      }));
      group.append(title, tiles); return group;
    }));
    const duties = Object.entries(sprintDuties).map(([id, label]) => {
      const agent = value.agents.find(row => row.id === id || row.role === id);
      if (!agent) return null;
      const button = node('button', label, 'quiet sprint-duty'); button.type = 'button'; button.dataset.role = id;
      button.setAttribute('aria-controls', 'agent-card'); button.onclick = () => selectAgent(agent.id, true);
      return button;
    }).filter(Boolean);
    $('#fleet-sprint-duties').hidden = !duties.length; $('#fleet-sprint-duties').replaceChildren(...duties);
    if (focused) [...$('#teams').querySelectorAll('.agent-tile')].find(tile => tile.dataset.agent === focused)?.focus({preventScroll: true});
  }
  renderAgentCard();
  const legend = $('.fleet-legend');
  if (legend && !legend.dataset.activityLegend) {
    legend.dataset.activityLegend = 'true'; legend.setAttribute('aria-label', 'Observed role activity colors');
    legend.replaceChildren(...['configured', 'queued', 'working', 'checking', 'completed', 'blocked', 'uncertain'].map(state => {
      const label = node('span', humanize(state)); label.dataset.activity = state; return label;
    }));
  }
  const usage = value.usage || {};
  const percent = fleetNumber(usage.remaining_percent), credits = fleetNumber(usage.credits_remaining);
  $('#fleet-remaining').textContent = percent === null ? 'Usage —' : `Usage · ${percent}% left`;
  const balance = Number(usage.credits_remaining);
  const shortBalance = balance > 0 && balance < .01 ? '<0.01' : balance.toLocaleString(undefined, {maximumFractionDigits: 2});
  $('#fleet-credits').textContent = usage.unlimited === true ? 'Credits ∞' : credits === null ? 'Credits —' : `${shortBalance} credits left`;
  const detail = $('#fleet-usage-detail');
  detail.replaceChildren();
  if (credits !== null) detail.append(node('p', `Reported credit balance · ${usage.credits_remaining}`));
  if (usage.window_label) detail.append(node('p', usage.window_label));
  if (fleetNumber(usage.estimated_credits) !== null) detail.append(node('p', `Estimated use · ${fleetNumber(usage.estimated_credits)} credits`));
  else if (fleetNumber(usage.known_estimated_credits) !== null) detail.append(node('p', `Partial estimate · ${fleetNumber(usage.known_estimated_credits)} credits`));
  if (fleetNumber(usage.tokens) !== null) detail.append(node('p', `Observed tokens · ${fleetNumber(usage.tokens)}`));
  const windows = Array.isArray(usage.windows) ? usage.windows : Object.entries(usage.windows || {}).map(([name, row]) => ({name, ...row}));
  for (const row of windows) {
    const remaining = fleetNumber(row.remaining_percent);
    const name = row.name || row.label || row.window_label || (row.window_minutes ? `${row.window_minutes} min` : 'Usage window');
    detail.append(node('p', `${name} · ${remaining === null ? 'remaining unavailable' : remaining + '% left'}`));
  }
  const roles = Array.isArray(usage.by_role) ? usage.by_role : Object.entries(usage.by_role || {}).map(([role, row]) => ({role, ...(typeof row === 'object' && row ? row : {tokens: row})}));
  if (roles.length) {
    const list = node('ul');
    list.append(...roles.map(row => node('li', `${row.name || row.role || row.id || 'Role'} · ${fleetNumber(row.tokens) ?? '—'} tokens${fleetNumber(row.estimated_credits) === null ? '' : ' · ~' + fleetNumber(row.estimated_credits) + ' credits'}`)));
    detail.append(list);
  }
  if (!detail.children.length) detail.append(node('p', 'Usage not reported.'));
  const round = value.rollcall || {}, active = ['running', 'stopping'].includes(round.status);
  const progress = `Roster ${round.status || 'idle'}${Number.isInteger(round.total) && round.total > 0 ? ` · ${Number.isInteger(round.verified) ? round.verified : 0}/${round.total} verified` : ''}`;
  $('#fleet-rollcall').textContent = progress;
  $('#assembly-rollcall-status').textContent = progress;
  $('#fleet-round-error').textContent = round.error || '';
  $('#assembly-round-error').textContent = round.error || '';
  for (const selector of ['#fleet-stop', '#assembly-fleet-stop']) {
    $(selector).hidden = !active;
    $(selector).disabled = stoppingFleet || round.status === 'stopping';
    $(selector).textContent = round.status === 'stopping' ? 'Stopping…' : 'Stop';
  }
  replicaLink('#fleet-replica', value.replica);
  replicaLink('#assembly-replica', value.replica);
}
async function refreshFleetBoard() {
  try { const value = await api('/api/fleet-board'); renderFleetBoard(value); return value; }
  catch (error) {
    $('#fleet-rollcall').textContent = error.message;
    $('#fleet-remaining').textContent = 'Usage —';
    $('#fleet-credits').textContent = 'Credits —';
    $('#agent-card-state').textContent = 'Status unavailable';
    for (const tile of $('#teams').querySelectorAll('.agent-tile')) { tile.dataset.state = 'warning'; tile.setAttribute('aria-label', `${tile.title} · status unavailable`); }
    return null;
  }
}
$('#fleet-usage-refresh').onclick = async () => {
  const button = $('#fleet-usage-refresh');
  if (button.disabled) return;
  button.disabled = true;
  $('#fleet-usage-status').textContent = 'Reading account usage…';
  try { await api('/api/fleet/usage', {}); await refreshFleetBoard(); $('#fleet-usage-status').textContent = 'Usage refresh requested.'; }
  catch (error) { $('#fleet-usage-status').textContent = error.message; }
  finally { button.disabled = false; }
};
$('#agent-card-close').onclick = () => {
  const id = selectedAgent;
  selectedAgent = null;
  $('#agent-card').hidden = true;
  for (const tile of $('#teams').querySelectorAll('.agent-tile')) {
    tile.setAttribute('aria-pressed', 'false');
    if (tile.dataset.agent === id) tile.focus();
  }
};
$('#agent-card').addEventListener('keydown', event => { if (event.key === 'Escape') { event.stopPropagation(); $('#agent-card-close').click(); } });
$('#agent-open').onclick = async () => {
  if (!selectedAgent || openingAgent) return;
  const id = selectedAgent;
  openingAgent = true;
  $('#agent-open').disabled = true;
  try {
    const result = await api('/api/agents/open', {id});
    if (selectedAgent === id) $('#agent-open-status').textContent = result.opened === true ? `Opened · ${result.path}` : 'Open was not confirmed.';
  } catch (error) { if (selectedAgent === id) $('#agent-open-status').textContent = error.message; }
  finally { openingAgent = false; renderAgentCard(); }
};
async function stopFleet() {
  if (stoppingFleet || !['running', 'stopping'].includes(fleetBoard?.rollcall?.status)) return;
  stoppingFleet = true;
  renderFleetBoard(fleetBoard);
  try { await api('/api/fleet/stop', {}); }
  catch (error) { notice(error.message, true); }
  finally { stoppingFleet = false; await refreshFleetBoard(); }
}
$('#fleet-stop').onclick = stopFleet;
$('#assembly-fleet-stop').onclick = stopFleet;
window.oiFleetBoard = {refresh: refreshFleetBoard};
let coordinationState = null, coordinationPlan = null, coordinationBusy = false, coordinationTimer = null;
let coordinationManagerSignature = '', coordinationActivitySignature = '';
function managerEntries() {
  const teams = new Set((snapshot?.fleet?.teams || []).map(team => team.id));
  return (coordinationState?.aliases || []).filter(item => teams.has(item.alias) && item.kind !== 'worker' && item.addressable === true);
}
function coordinationValue(value) { return typeof value === 'string' ? value : value == null ? '' : JSON.stringify(value); }
function renderMeeting(meeting) {
  const card = node('article', undefined, 'coordination-meeting');
  card.append(node('strong', meeting.topic || meeting.kind || 'Meeting'), node('p', meeting.status || 'unreported'));
  if (meeting.status === 'running' || meeting.status === 'queued') {
    const clock = node('p', '', 'coordination-timer'); clock.dataset.deadline = meeting.deadline_at || ''; clock.setAttribute('aria-live', 'off'); card.append(clock);
  }
  const result = meeting.result;
  if (result) {
    card.append(node('p', 'Model opinions · advisory', 'form-footnote'));
    if (result.decision || result.confidence != null) card.append(node('p', [humanize(result.decision), result.confidence != null ? 'Confidence ' + coordinationValue(result.confidence) : ''].filter(Boolean).join(' · ')));
    if (Array.isArray(result.peer_ratings) && result.peer_ratings.length) {
      const list = node('ul');
      list.append(...result.peer_ratings.map(row => node('li', [row.reviewer ? row.reviewer + ' → ' + row.alias : row.alias, row.score !== undefined ? 'Score ' + row.score : '', row.recommendation, row.rationale].filter(Boolean).join(' · ')))); card.append(detailButton('Peer review', list));
    }
    if (Array.isArray(result.improvements) && result.improvements.length) {
      const list = node('ul');
      list.append(...result.improvements.map(value => node('li', typeof value === 'string' ? value : [value.alias, value.improvement || value.text || value.summary].filter(Boolean).join(' · ')))); card.append(detailButton('Improvements', list));
    }
  }
  if (meeting.error) card.append(node('p', meeting.error, 'form-error'));
  return card;
}
function updateCoordinationClocks() {
  for (const clock of document.querySelectorAll('.coordination-timer')) {
    const numeric = Number(clock.dataset.deadline);
    const deadline = Number.isFinite(numeric) && numeric > 0 ? timestamp(numeric) : timestamp(clock.dataset.deadline);
    const seconds = deadline ? Math.max(0, Math.ceil((deadline - Date.now()) / 1000)) : null;
    clock.textContent = seconds === null ? 'Waiting for the meeting clock' : seconds ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')} left` : 'Awaiting final receipt';
  }
}
function renderCoordination() {
  if (!coordinationState) return;
  const entries = managerEntries(), registered = entries.filter(item => item.registered === true);
  $('#coordination-summary').textContent = `${registered.length} registered · ${entries.length - registered.length} unregistered`;
  const managerSignature = JSON.stringify(entries);
  if (managerSignature !== coordinationManagerSignature) {
    const selected = new Set([...$('#coordination-participants').querySelectorAll('input:checked')].map(input => input.value));
    coordinationManagerSignature = managerSignature;
    $('#coordination-managers').replaceChildren(...entries.map(manager => {
      const row = node('div', undefined, 'coordination-manager');
      if (manager.registered === true) {
        const button = node('button', '@' + manager.alias, 'text-button'); button.type = 'button';
        button.onclick = () => {
          const prompt = $('#prompt'), old = prompt.value, prefix = old.match(/^\s*@([a-z0-9_.-]+)\s+/i);
          const body = prefix && entries.some(item => item.alias === prefix[1]) ? old.slice(prefix[0].length) : old;
          prompt.value = '@' + manager.alias + ' ' + body;
          if (matchMedia('(max-width: 1049px)').matches) fleet(false);
          viewDialog($('#coordination-panel')).close();
          prompt.focus();
        };
        row.append(button);
      } else row.append(node('span', manager.name || manager.alias));
      row.append(node('small', manager.registered ? 'Registered' : 'Unregistered'));
      return row;
    }));
    $('#coordination-participants').replaceChildren(node('legend', 'Managers'), ...entries.map(manager => {
      const label = node('label'), input = node('input'); input.type = 'checkbox'; input.value = manager.alias; input.checked = selected.has(manager.alias);
      input.onchange = () => { coordinationPlan = null; $('#coordination-review-panel').hidden = true; };
      label.append(input, node('span', manager.name || manager.alias)); return label;
    }));
  }
  const watching = coordinationState.watching === true || coordinationState.watcher?.enabled === true;
  $('#coordination-watch').textContent = watching ? 'Stop watch' : 'Register managers';
  $('#coordination-watch').disabled = coordinationBusy;
  $('#coordination-watch-status').textContent = coordinationState.watcher?.running ? 'Watch running' : watching ? 'Watch enabled' : '';
  const active = coordinationState.active;
  const activitySignature = JSON.stringify({active, mail: coordinationState.mail, meetings: coordinationState.meetings, sessions: coordinationState.sessions});
  if (activitySignature !== coordinationActivitySignature) {
    coordinationActivitySignature = activitySignature;
    $('#coordination-active').replaceChildren(...(active ? [renderMeeting(active)] : []));
    const activity = $('#coordination-activity'); activity.replaceChildren();
    for (const mail of (coordinationState.mail || []).slice(0, 5)) {
      const card = node('article', undefined, 'coordination-mail');
      card.append(node('strong', [mail.alias, mail.status].filter(Boolean).join(' · ')));
      const message = node('div');
      if (mail.text) message.append(node('p', mail.text));
      if (mail.reply) { const reply = node('div'); reply.append(formatMessage(mail.reply)); message.append(reply); }
      card.append(detailButton('Message', message));
      if (mail.error) card.append(node('p', mail.error, 'form-error'));
      activity.append(card);
    }
    for (const meeting of (coordinationState.meetings || []).filter(item => item.id !== active?.id).slice(0, 3)) activity.append(renderMeeting(meeting));
    const workers = (coordinationState.sessions || []).filter(item => item.kind === 'worker' || item.addressable === false || (item.alias == null && item.role_id));
    if (workers.length) activity.append(node('p', `${workers.length} internal worker ${workers.length === 1 ? 'session' : 'sessions'}`, 'form-footnote'));
    if (!activity.children.length) activity.append(node('p', 'No activity.', 'form-footnote'));
  }
  $('#coordination-review').disabled = coordinationBusy;
  $('#coordination-start').disabled = coordinationBusy || !coordinationPlan || Boolean(active) || coordinationState.busy === true || !coordinationPlan.participants.every(alias => registered.some(manager => manager.alias === alias));
  updateCoordinationClocks();
}
async function refreshCoordination() {
  try { coordinationState = await api('/api/coordination'); renderCoordination(); return coordinationState; }
  catch (error) { $('#coordination-summary').textContent = 'Coordination unavailable.'; $('#coordination-error').textContent = error.message; return null; }
  finally {
    clearTimeout(coordinationTimer);
    if (viewDialog($('#coordination-panel')).open || coordinationState?.active || coordinationState?.watching) coordinationTimer = setTimeout(refreshCoordination, coordinationState?.active ? 800 : 3000);
  }
}
$('#coordination-panel').addEventListener('viewopen', () => { if (viewDialog($('#coordination-panel')).open) refreshCoordination(); });
$('#coordination-watch').onclick = async () => {
  if (coordinationBusy) return;
  coordinationBusy = true; $('#coordination-error').textContent = ''; renderCoordination();
  try { await api('/api/coordination/watch', {enabled: !(coordinationState?.watching === true || coordinationState?.watcher?.enabled === true)}); await refreshCoordination(); }
  catch (error) { $('#coordination-error').textContent = error.message; }
  finally { coordinationBusy = false; renderCoordination(); }
};
for (const id of ['coordination-kind', 'coordination-topic']) $('#' + id).addEventListener('input', () => { coordinationPlan = null; $('#coordination-review-panel').hidden = true; });
$('#coordination-form').onsubmit = async event => {
  event.preventDefault();
  if (coordinationBusy || !event.target.reportValidity()) return;
  const participants = [...$('#coordination-participants').querySelectorAll('input:checked')].map(input => input.value);
  if (!participants.length || participants.length > 3) { $('#meeting-error').textContent = 'Choose one to three managers.'; return; }
  coordinationBusy = true; $('#meeting-error').textContent = ''; renderCoordination();
  try {
    coordinationPlan = await api('/api/coordination/review', {kind: $('#coordination-kind').value, topic: $('#coordination-topic').value.trim(), participants});
    if (!coordinationPlan.id || !Array.isArray(coordinationPlan.participants)) throw new Error('Meeting review incomplete.');
    $('#coordination-review-text').textContent = `${coordinationPlan.topic} · ${coordinationPlan.participants.join(', ')} · ${coordinationPlan.deadline_seconds}s · ${coordinationPlan.max_turns} turns · quorum ${coordinationPlan.quorum}`;
    $('#coordination-review-panel').hidden = false;
  } catch (error) { coordinationPlan = null; $('#meeting-error').textContent = error.message; }
  finally { coordinationBusy = false; renderCoordination(); }
};
$('#coordination-start').onclick = async () => {
  if (coordinationBusy || !coordinationPlan || $('#coordination-start').disabled) return;
  const id = coordinationPlan.id; coordinationPlan = null; coordinationBusy = true; renderCoordination();
  try { await api('/api/coordination/start', {id}); $('#coordination-review-panel').hidden = true; viewDialog($('#meeting-settings')).close(); await refreshCoordination(); }
  catch (error) { $('#meeting-error').textContent = error.message; }
  finally { coordinationBusy = false; renderCoordination(); }
};
window.oiCoordination = {render: renderCoordination, refresh: refreshCoordination, addressed: refreshCoordination};
setInterval(updateCoordinationClocks, 1000);
refreshCoordination();
async function pollFleetBoard() {
  await refreshFleetBoard();
  setTimeout(pollFleetBoard, ['running', 'stopping'].includes(fleetBoard?.rollcall?.status) ? 750 : 3500);
}
poll();
pollFleetBoard();
