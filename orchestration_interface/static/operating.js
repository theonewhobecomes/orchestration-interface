"use strict";

(() => {
  const el = id => document.getElementById(id);
  const panel = el('operating-dialog');
  if (!panel) return;
  let data = null, selected = null, focus = '', tab = 'experiences';
  const make = (tag, value, className) => {
    const n = document.createElement(tag); if (value !== undefined) n.textContent = String(value);
    if (className) n.className = className; return n;
  };
  const button = (label, action) => { const n = make('button', label, 'quiet'); n.type = 'button'; n.onclick = action; return n; };
  const status = value => { el('operating-status').textContent = value || ''; };
  const stateLabel = value => ({candidate: 'Candidate guidance', evidence_verified: 'Proof checked',
    adopted: 'Adopted guidance', superseded: 'Superseded guidance', invalidated: 'Unavailable guidance'}[value] || value.replaceAll('_', ' '));
  const guarded = action => async () => { status(''); try { await action(); } catch (error) { status(error.message); } };
  const api = async (path, value) => {
    const prefix = location.pathname.match(/^\/p\/[^/]+/)?.[0] || '';
    const response = await fetch(prefix + path, value === undefined ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-OI-Token': document.querySelector('meta[name="oi-token"]').content},
      body: JSON.stringify(value)
    });
    const body = await response.json(); if (!response.ok) throw new Error(body.error || 'The operation could not complete'); return body;
  };
  function card(title, description) {
    const n = make('article', undefined, 'operating-card'); n.append(make('h3', title), make('p', description)); return n;
  }
  function details(label, value) {
    const n = make('details'); n.append(make('summary', label), make('pre', typeof value === 'string' ? value : JSON.stringify(value, null, 2))); return n;
  }
  async function refresh() {
    data = await api('/api/knowledge');
    if (selected) selected = data.lessons.find(lesson => lesson.id === selected.id) || null;
    const counts = data.counts || {};
    el('operating-summary').textContent = `${data.experiences.length} recorded experiences · ${counts.adopted || 0} adopted lessons · ${counts.candidate || 0} candidates`;
    await render();
  }
  async function render() {
    const body = el('operating-content'); body.replaceChildren();
    for (const item of panel.querySelectorAll('[data-operating-tab]')) item.setAttribute('aria-selected', String(item.dataset.operatingTab === tab));
    if (tab === 'experiences') {
      if (!data.experiences.length) body.append(make('p', 'Completed or held workflows will leave an experience here, linked to their original evidence.'));
      for (const experience of data.experiences.slice(0, 40)) {
        const n = card(experience.objective, `${experience.outcome.replaceAll('_', ' ')} · ${experience.scope.workflow}`);
        n.append(details('Outcome, scope and original evidence', experience), button('Draft a lesson', () => draft(experience)));
        body.append(n);
      }
    } else if (tab === 'lessons') {
      if (!data.lessons.length) body.append(make('p', 'Draft a lesson from an experience. Check its original evidence, then choose whether to adopt its bounded guidance.'));
      for (const lesson of data.lessons.slice(0, 80)) {
        const n = card(lesson.statement, stateLabel(lesson.state));
        n.dataset.lesson = lesson.id;
        n.append(button('Review evidence and limits', guarded(async () => { selected = await api('/api/knowledge/lesson?id=' + encodeURIComponent(lesson.id)); showLesson(); })));
        body.append(n);
      }
      if (selected) showLesson();
    } else if (tab === 'relations') {
      const form = make('form', undefined, 'operating-graph-form');
      const input = make('input'); input.value = focus; input.maxLength = 240; input.placeholder = 'A recorded actor, workflow, experience or lesson ID'; input.setAttribute('aria-label', 'Graph focus');
      const submit = make('button', 'Show relations'); form.append(input, submit); body.append(form);
      const graph = make('div', undefined, 'operating-graph'); const inspection = make('section', undefined, 'operating-node-detail'); body.append(graph, inspection);
      form.onsubmit = guarded(async event => { event?.preventDefault(); focus = input.value.trim(); await drawGraph(graph, inspection); });
      form.addEventListener('submit', event => event.preventDefault());
      await drawGraph(graph, inspection);
    } else {
      const catalog = await api('/api/runbooks');
      for (const book of catalog.runbooks) {
        const n = card(book.name || book.id, `${book.steps.length} registered controller operations · version ${book.version}`);
        n.append(details('Operations and dependencies', book), button('Ask in chat', () => {
          const prompt = el('prompt');
          if (prompt.value.trim()) { status('Your current chat draft is preserved. Finish it before starting this request.'); return; }
          prompt.value = 'Run the operational_review playbook: inspect this workspace and its environments, verify original evidence, retrieve relevant experiences and lessons, compare the accepted baseline, and propose next work without deploying a repair.';
          prompt.dispatchEvent(new Event('input', {bubbles: true})); panel.close(); prompt.focus();
        })); body.append(n);
      }
      for (const operation of catalog.registry.operations) {
        const n = card(operation.id, operation.qualified ? 'Locally observed at its cited bindings' : operation.implemented ? 'Implemented · awaiting execution proof here' : 'Requires an executor');
        n.append(make('p', `Owner: ${operation.owner_role_id}`), details('Capability, scope and qualification', operation)); body.append(n);
      }
    }
  }
  function draft(experience) {
    const body = el('operating-content'); body.replaceChildren(make('h3', 'A lesson from this experience'));
    body.append(make('p', experience.objective), make('p', 'Evidence checks establish the recorded sources and outcome. Adoption keeps this guidance inside its recorded scope.'));
    const form = make('form', undefined, 'operating-lesson-form');
    const field = (label, id, rows, value = '') => { const l = make('label', label); const t = make('textarea'); t.id = id; t.rows = rows; t.value = value; t.maxLength = id === 'lesson-statement' ? 4000 : 8000; t.required = id !== 'lesson-counterexamples'; l.append(t); form.append(l); return t; };
    const statement = field('What should future work remember?', 'lesson-statement', 3);
    const limits = field('When does this apply? One limit per line.', 'lesson-limits', 2, 'Applies only to the recorded workspace, workflow, provider profile and controller version.\nRecheck the original evidence before use.');
    const contrary = field('Counterexamples or uncertainties', 'lesson-counterexamples', 2);
    const save = make('button', 'Save candidate lesson'); form.append(save);
    form.onsubmit = event => { event.preventDefault(); guarded(async () => {
      const value = await api('/api/knowledge/propose', {experience_id: experience.id, statement: statement.value,
        limits: limits.value.split('\n').filter(s => s.trim()), counterexamples: contrary.value.split('\n').filter(s => s.trim())});
      tab = 'lessons'; selected = await api('/api/knowledge/lesson?id=' + encodeURIComponent(value.id)); await refresh();
    })(); };
    body.append(form);
  }
  function showLesson() {
    if (!selected || tab !== 'lessons') return;
    el('operating-selected')?.remove();
    const lesson = selected, n = card(lesson.statement, stateLabel(lesson.state)); n.id = 'operating-selected';
    n.append(make('p', 'Guidance applies only within the recorded scope and never expands the current workflow’s authority.'),
      details('Scope', lesson.scope), details('Limits and counterexamples', {limits: lesson.limits, counterexamples: lesson.counterexamples, contradicts: lesson.contradicts}),
      details('Original sources, check receipts and state history', {source_health: lesson.source_health, citations: lesson.citations, history: lesson.history}));
    if (lesson.claim_support === 'source_verified_fact') n.append(make('p', 'This historical fact is checked against its original source and recorded revision.'));
    else n.append(make('p', 'Source checks verify the recorded evidence and outcome. They do not establish that this guidance is generally correct.'));
    if (!lesson.source_health.valid) n.append(make('p', 'Original evidence is unavailable or changed. This lesson cannot be applied.', 'form-error'));
    const checks = (selected.available_checks || data.available_checks || []).filter(row => row.mission_id === lesson.citations.mission &&
      (row.step !== 'independent_review' || lesson.scope.workflow === 'environment_check'));
    if (lesson.state === 'candidate' && lesson.source_health.valid) {
      const select = make('select'); select.setAttribute('aria-label', 'Original independent check');
      checks.forEach(row => { const option = make('option', `${row.step} · receipt ${row.id}`); option.value = row.id; select.append(option); });
      if (checks.length) n.append(select, button('Check original evidence', guarded(async () => {
        await api('/api/knowledge/verify', {id: lesson.id, receipt_id: Number(select.value)});
        selected = await api('/api/knowledge/lesson?id=' + encodeURIComponent(lesson.id)); await refresh();
      })));
      else n.append(make('p', 'This experience has no eligible independent check. Complete a qualified workflow before adoption.'));
    }
    if (lesson.state === 'evidence_verified' && lesson.source_health.valid) {
      const label = make('label', undefined, 'operating-consent'), check = make('input'); check.type = 'checkbox';
      label.append(check, make('span', 'Use this guidance for future workflows matching this exact scope. I have reviewed its evidence and limits.'));
      const adopt = button('Adopt scoped guidance', guarded(async () => {
        if (!check.checked) return;
        await api('/api/knowledge/adopt', {id: lesson.id, sha256: lesson.sha256, decision: 'adopt'});
        selected = await api('/api/knowledge/lesson?id=' + encodeURIComponent(lesson.id)); await refresh();
      })); adopt.disabled = true; check.onchange = () => { adopt.disabled = !check.checked; }; n.append(label, adopt);
    }
    el('operating-content').prepend(n);
  }
  async function drawGraph(container, inspection) {
    const value = await api('/api/graph?depth=2&limit=60' + (focus ? '&focus=' + encodeURIComponent(focus) : ''));
    container.replaceChildren(); inspection.replaceChildren();
    const note = make('p', `${value.nodes.length} of ${value.totals.nodes} recorded nodes · ${value.edges.length} visible relations${value.truncated ? ' · bounded view' : ''}`); container.append(note);
    if (!value.nodes.length) { container.append(make('p', 'No recorded nodes for this focus yet.')); return; }
    const picker = make('select'); picker.setAttribute('aria-label', 'Inspect a recorded node');
    const label = make('label', 'Inspect a recorded node', 'operating-node-picker'); label.append(picker); container.append(label);
    for (const node of value.nodes) { const option = make('option', `${node.kind} · ${node.id}`); option.value = node.id; picker.append(option); }
    const openNode = node => { picker.value = node.id; inspection.replaceChildren(make('h3', node.kind), make('code', node.id), make('p', node.excerpt)); const list = make('ul'); value.edges.filter(e => e.src === node.id || e.dst === node.id).forEach(e => list.append(make('li', `${e.src} → ${e.rel} → ${e.dst}`))); inspection.append(list); };
    picker.onchange = () => openNode(value.nodes.find(node => node.id === picker.value));
    const NS = 'http://www.w3.org/2000/svg', svg = document.createElementNS(NS, 'svg'); svg.setAttribute('viewBox', '0 0 900 560'); svg.setAttribute('aria-label', 'Recorded nodes and relations');
    const positions = new Map(value.nodes.map((n, i) => { const angle = i * Math.PI * 2 / value.nodes.length; return [n.id, {x: 450 + 350 * Math.cos(angle), y: 280 + 220 * Math.sin(angle)}]; }));
    for (const edge of value.edges) {
      const a = positions.get(edge.src), b = positions.get(edge.dst); if (!a || !b) continue;
      const line = document.createElementNS(NS, 'line'); Object.entries({x1:a.x,y1:a.y,x2:b.x,y2:b.y}).forEach(([k,v]) => line.setAttribute(k,v)); line.classList.add('relation-edge'); svg.append(line);
    }
    for (const node of value.nodes) {
      const p = positions.get(node.id), g = document.createElementNS(NS, 'g'); g.setAttribute('transform', `translate(${p.x} ${p.y})`); g.setAttribute('tabindex', '0'); g.setAttribute('role', 'button'); g.setAttribute('aria-label', `${node.kind}: ${node.id}`);
      const circle = document.createElementNS(NS, 'circle'); circle.setAttribute('r', node.id === focus ? '10' : '6');
      const text = document.createElementNS(NS, 'text'); text.setAttribute('x', '11'); text.setAttribute('y', '4'); text.textContent = node.kind.replace('lesson_', 'lesson:'); g.append(circle, text);
      const open = () => openNode(node);
      g.onclick = open; g.onkeydown = event => { if (['Enter', ' '].includes(event.key)) { event.preventDefault(); open(); } }; svg.append(g);
    }
    container.append(svg);
    openNode(value.nodes.find(node => node.id === focus) || value.nodes[0]);
  }
  el('operating-open').onclick = guarded(async () => { panel.showModal(); await refresh(); });
  el('operating-close').onclick = () => panel.close();
  el('operating-refresh').onclick = guarded(refresh);
  for (const b of panel.querySelectorAll('[data-operating-tab]')) b.onclick = guarded(async () => { tab = b.dataset.operatingTab; await render(); });
  window.addEventListener('oi:actor-selected', event => { focus = 'actor:' + event.detail.id; });
})();
