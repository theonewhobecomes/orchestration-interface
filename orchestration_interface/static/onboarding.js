"use strict";

(() => {
  const el = id => document.getElementById(id);
  let saved = null, reviewed = null, working = false, editing = false;
  const dialog = el('setup-dialog');
  function error(text = '') { el('setup-error').textContent = text; }
  function providerFields() {
    const provider = el('setup-provider').value;
    const empty = provider === 'unconfigured';
    el('setup-review-button').disabled = empty;
    el('setup-provider-fields').hidden = empty || provider === 'codex';
    el('setup-local-fields').hidden = !['local', 'compatible'].includes(provider);
    el('setup-key-label').hidden = false;
    el('setup-provider-note').textContent = empty
      ? 'You can explore offline before choosing a provider.'
      : provider === 'codex'
      ? 'This conversation uses your Codex allowance. Reuse the account signed in here and choose its worker route below.'
      : provider === 'local' ? 'Chat uses your selected local server. Choose its worker route below. No model is downloaded or started by discovery.'
      : provider === 'compatible' ? 'Use your explicit HTTPS or loopback OpenAI-compatible endpoint and exact model. Keep its key out of chat.'
      : 'Chat uses your Featherless service and allowance. Choose its worker route below. Keep the key out of chat.';
    workerFields();
  }
  function workerFields() {
    const choice = el('setup-worker-provider').value;
    const same = choice === 'same';
    const actual = same ? el('setup-provider').value : choice;
    el('setup-worker-fields').hidden = same || ['codex', 'keep'].includes(choice);
    el('setup-worker-endpoint-label').hidden = actual === 'featherless';
    el('setup-worker-note').textContent = actual === 'unconfigured' ? 'Select the main conversation provider first.'
      : choice === 'keep' ? 'The existing worker route configuration is retained.'
      : actual === 'codex' ? 'Workers reuse the signed-in Codex account: Luna / low for general work and Sol / high for verification and adversarial review. Both models must be available; no fallback is made.'
      : 'Workers use this selected provider and model. Setup checks the catalog and two actual structured turns; it does not require Codex for this route.';
  }
  function render(value) {
    saved = value;
    const run = value.run;
    working = run?.status === 'running';
    const ready = run?.status === 'ready';
    el('setup-banner').hidden = ready || value.preview_only;
    el('setup-open').hidden = value.preview_only;
    el('setup-form').hidden = Boolean(run?.approved) && !editing;
    el('setup-review-button').textContent = run?.approved ? 'Save connection' : 'Review and continue';
    el('setup-change-provider').hidden = !run?.approved || working;
    for (const id of ['setup-name', 'setup-hosting', 'setup-identity']) el(id).disabled = Boolean(run?.approved);
    el('setup-ready').hidden = !ready;
    el('setup-progress').hidden = !run?.approved;
    el('setup-resume').hidden = !run?.approved || working || ready;
    el('setup-stop').hidden = !working;
    el('setup-summary').textContent = `${value.teams} teams · ${value.roles} role contracts · four independent environments`;
    el('setup-status').textContent = ready ? 'Your workspace is ready.' : working
      ? `Bringing your workspace online · ${run.current_step || 'starting'}`
      : run?.approved ? 'One step needs attention. Your completed work is saved.'
      : 'Connect your chat, then let the installer bring the workspace online.';
    el('setup-steps').replaceChildren();
    for (const [name, step] of Object.entries(run?.steps || {})) {
      const item = document.createElement('li');
      item.textContent = `${name === 'connection' ? 'Chat and worker connections' : name === 'managers' ? 'Managers and role contracts' : name === 'team-check' ? 'Two real worker replies' : name} · ${step.status.replaceAll('_', ' ')}`;
      item.dataset.state = step.status;
      el('setup-steps').append(item);
    }
    if (run?.error) error(run.error);
    el('setup-observer').textContent = value.observer
      ? `Installer ${value.observer.status} · ends ${new Date(value.observer.deadline_at * 1000).toLocaleTimeString()}`
      : 'Your local coding agent can stay alongside you for the first four hours.';
    const prefix = location.pathname.match(/^\/p\/[a-f0-9]{32}/)?.[0] || '';
    el('setup-watch-prompt').textContent = `Read INSTALL.md and docs/onboarding.md. Run python3 -m orchestration_interface watch --url ${location.origin}${prefix}/ --seconds 14400 --assist and keep stdin open. Check each addressed Manifest request against my scope and evidence. Reply on stdin with one JSON line per request using its actual sequence and your finding. Keep my identity and data local. Stop on disconnect or expiry.`;
    if (ready && typeof window.oiEnvironments?.refresh === 'function') window.oiEnvironments.refresh();
  }
  async function refresh() {
    try { render(await api('/api/onboarding')); }
    catch (err) { if (dialog.open) error(err.message); }
  }
  async function open() {
    error();
    await refresh();
    if (!saved) return;
    el('setup-provider').value = saved.provider;
    const keep = Boolean(saved.run?.approved || saved.worker_routes_saved);
    el('setup-worker-provider').querySelector('[value="keep"]').hidden = !keep;
    el('setup-worker-provider').value = keep ? 'keep' : 'same';
    el('setup-worker-key').value = '';
    el('setup-identity').value = saved.identity_context_saved ? 'existing' : 'new';
    el('setup-identity-fields').hidden = !saved.identity_context_saved;
    el('setup-identity-name').value = saved.identity_name || '';
    selectProvider();
    dialog.showModal();
  }
  el('setup-advanced').onclick = () => { dialog.close(); el('assembly-open').click(); };
  el('setup-open').onclick = open;
  el('setup-banner-start').onclick = open;
  el('setup-change-provider').onclick = () => { editing = true; render(saved); el('setup-provider').focus(); };
  el('setup-close').onclick = () => dialog.close();
  function selectProvider() {
    reviewed = null; el('setup-review').hidden = true;
    const provider = el('setup-provider').value;
    const profile = saved?.[provider];
    el('setup-model').value = profile?.model || '';
    el('setup-endpoint').value = profile?.endpoint || '';
    el('setup-key').value = '';
    el('setup-key').placeholder = profile?.key_available ? 'Saved for this endpoint · leave blank to keep' : 'Provider API key';
    providerFields();
  }
  el('setup-provider').onchange = selectProvider;
  el('setup-worker-provider').onchange = () => {
    reviewed = null; el('setup-review').hidden = true;
    for (const field of ['key', 'model', 'endpoint']) el('setup-worker-' + field).value = '';
    workerFields();
  };
  for (const prefix of ['setup-', 'setup-worker-']) {
    el(prefix + 'endpoint').oninput = () => {
      el(prefix + 'key').value = '';
      el(prefix + 'key').placeholder = 'Provider API key';
    };
  }
  el('setup-identity').onchange = () => { el('setup-identity-fields').hidden = el('setup-identity').value !== 'existing'; };
  el('setup-import-file').onchange = async event => {
    const file = event.target.files[0];
    if (!file) return;
    if (file.size > 96000) { error('Choose a short text identity profile, up to 24,000 characters. Ask your installer to prepare a profile from a larger archive.'); return; }
    const text = await file.text();
    if (text.length > 24000) { error('Identity profile is longer than 24,000 characters.'); return; }
    el('setup-identity-context').value = text;
  };
  el('setup-discover').onclick = async () => {
    error(); el('setup-discover').disabled = true;
    try {
      const result = await api('/api/onboarding/discover', {});
      const list = el('setup-discovery'); list.replaceChildren();
      if (!result.servers.length) list.textContent = 'No model catalog found on the three common local ports. Your installer can locate other servers or configure a local tunnel.';
      for (const server of result.servers) for (const model of server.models) {
        const button = document.createElement('button'); button.type = 'button'; button.className = 'quiet';
        button.textContent = `${model} · ${server.endpoint}`;
        button.onclick = () => { el('setup-provider').value = 'local'; selectProvider(); el('setup-model').value = model; el('setup-endpoint').value = server.endpoint; providerFields(); };
        list.append(button);
      }
    } catch (err) { error(err.message); }
    finally { el('setup-discover').disabled = false; }
  };
  el('setup-form').onsubmit = async event => {
    event.preventDefault(); error(); el('setup-review-button').disabled = true;
    try {
      const provider = el('setup-provider').value;
      if (provider === 'unconfigured') throw new Error('Choose a provider first.');
      const profile = {provider};
      if (provider !== 'codex') { profile.model = el('setup-model').value.trim(); profile.key = el('setup-key').value.trim(); }
      if (['local', 'compatible'].includes(provider)) profile.endpoint = el('setup-endpoint').value.trim();
      await api('/api/onboarding/provider', profile);
      const choice = el('setup-worker-provider').value;
      if (choice !== 'keep') {
        const workerProvider = choice === 'same' ? provider : choice;
        let routes;
        if (workerProvider === 'codex') {
          const configured = await api('/api/missions');
          routes = configured.provider_routes.default_routes;
          if (!Array.isArray(routes) || routes.length !== 2) throw new Error('The balanced native worker policy is unavailable. Refresh this installation before review.');
        } else {
          const route = {id: 'default', provider: workerProvider, model: choice === 'same' ? profile.model : el('setup-worker-model').value.trim(), effort: 'low'};
          route.key = choice === 'same' ? profile.key : el('setup-worker-key').value.trim();
          if (workerProvider !== 'featherless') route.endpoint = choice === 'same' ? profile.endpoint : el('setup-worker-endpoint').value.trim();
          routes = [route];
        }
        await api('/api/missions/providers', {routes});
      }
      el('setup-key').value = '';
      el('setup-worker-key').value = '';
      if (el('setup-identity').value === 'existing' && el('setup-identity-context').value.trim()) {
        await api('/api/onboarding/identity', {name: el('setup-identity-name').value.trim(), context: el('setup-identity-context').value});
        el('setup-identity-context').value = '';
      }
      if (saved?.run?.approved) { editing = false; await refresh(); return; }
      reviewed = await api('/api/onboarding/review', {name: el('setup-name').value.trim(), hosting: el('setup-hosting').value, identity: el('setup-identity').value});
      const policy = reviewed.worker_routes?.routes || [];
      el('setup-scope').textContent = reviewed.scope + (policy.length ? '\nWorker routes: ' + policy.map(route => `${route.model} / ${route.effort} (${route.team_ids.length ? route.team_ids.join(', ') : 'general'})`).join('; ') : '');
      el('setup-target').textContent = reviewed.project;
      el('setup-review').hidden = false;
      el('setup-launch').focus();
    } catch (err) { error(err.message); }
    finally { el('setup-review-button').disabled = el('setup-provider').value === 'unconfigured'; }
  };
  async function start(resume) {
    error();
    const id = resume ? saved?.run?.id : reviewed?.id;
    if (!id) return;
    el('setup-launch').disabled = el('setup-resume').disabled = true;
    try {
      await api('/api/onboarding/' + (resume ? 'resume' : 'start'), {id});
      el('setup-review').hidden = true; await refresh();
    } catch (err) { error(err.message); }
    finally { el('setup-launch').disabled = el('setup-resume').disabled = false; }
  }
  el('setup-launch').onclick = () => start(false);
  el('setup-resume').onclick = () => start(true);
  el('setup-stop').onclick = async () => { await api('/api/onboarding/stop', {}); await refresh(); };
  el('setup-login').onclick = async () => {
    try { const result = await api('/api/onboarding/login', {}); error(result.message); }
    catch (err) { error(err.message); }
  };
  el('setup-first-mission').onclick = () => { dialog.close(); window.oiMissions?.open(); };
  for (const button of document.querySelectorAll('[data-setup-example]')) button.onclick = () => {
    dialog.close(); el('prompt').value = button.dataset.setupExample; el('prompt').focus();
  };
  refresh();
  setInterval(() => { if (dialog.open || working) refresh(); }, 1500);
})();
