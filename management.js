// The owner session is an HTTP-only cookie. Home Assistant credentials stay server-side.
(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const t = window.managementText;
  const login = byId('login');
  const signInStatus = byId('signin-status');
  const settings = byId('settings');
  const review = byId('route-review');
  const routing = new Set(['output', 'grid', 'return', 'auxiliaryOutput', 'auxiliaryCharge']);
  const chargingSettings = new Set(['charge', 'maxCharge', 'maxAC']);
  const fields = [...byId('panels').querySelectorAll('select, input')];
  const categories = [...byId('categories').querySelectorAll('button')];
  const steps = [...settings.querySelectorAll('button[data-step]')];
  for (const field of fields) {
    const note = document.createElement('small');
    note.id = field.name + '-reason';
    note.className = 'field-reason';
    note.hidden = true;
    field.closest('label, .setting').append(note);
    const hint = byId(field.name + '-hint');
    field.setAttribute('aria-describedby', hint ? hint.id + ' ' + note.id : note.id);
    field.setAttribute('aria-errormessage', 'warning');
  }
  // Keep the native picker and keyboard behaviour, but allow long translated
  // selections to wrap instead of truncating the distinction between modes.
  const pickers = [...byId('editor').querySelectorAll('select')].map(select => {
    const wrapper = document.createElement('div');
    const caption = document.createElement('span');
    wrapper.className = 'picker';
    caption.setAttribute('aria-hidden', 'true');
    select.replaceWith(wrapper);
    wrapper.append(select, caption);
    return {select, caption};
  });
  // Only the loopback preview server supplies the training controls and credentials.
  const demo = location.hostname === '127.0.0.1' && window.managementDemo;
  const scenario = byId('scenario');
  const loopback = ['127.0.0.1', 'localhost', '[::1]'].includes(location.hostname);
  if ((!loopback && location.protocol !== 'https:') || Boolean(demo) !== Boolean(scenario && byId('fill'))) {
    byId('connecting').textContent = t('unreachable');
    return;
  }
  const channel = window.BroadcastChannel && new BroadcastChannel(demo ? 'management-demo' : 'management');
  let session = null;
  let section = 'power';
  let expires = 0;
  let unlock = 0;
  let busy = false;
  let saving = false;
  let checkingExpiry = false;
  let reconnecting = false;
  let saved = false;
  let warning = '';
  let loginError = '';
  let outcome = null;
  let generation = 0;
  let lastActivity = 0;
  let lastTick = 0;

  async function request(action, data) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), action === 'save' ? 115000 : 15000);
    const headers = demo ? {} : {'X-Management-Request': '1'};
    if (data) headers['Content-Type'] = 'application/json';
    try {
      const response = await fetch((demo ? '/api/preview/' : '/api/management/') + action, {
        method: data ? 'POST' : 'GET',
        mode: 'same-origin', redirect: 'error', signal: controller.signal, cache: 'no-store',
        referrerPolicy: 'same-origin', credentials: 'same-origin',
        headers, body: data ? JSON.stringify(data) : undefined
      });
      if (response.status === 429 && action === 'login') return {error: 'throttled'};
      const result = await response.json();
      if (!result || (!response.ok && !result.error)) throw new Error('Unexpected response');
      if (action === 'login' && !response.ok && response.status !== 401) throw new Error('Sign-in unavailable');
      return result;
    } finally {
      clearTimeout(timer);
    }
  }

  function read(field) {
    if (field.type === 'checkbox') return field.checked;
    if (field.type === 'number') return field.valueAsNumber;
    return field.value;
  }

  function changes() {
    if (!session?.values) return {};
    return Object.fromEntries(fields.map(field => [field.name, read(field)])
      .filter(([name, value]) => value !== session.values[name]));
  }

  function populate(values) {
    for (const field of fields) {
      if (field.type === 'checkbox') field.checked = values[field.name];
      else field.value = Number.isNaN(values[field.name]) ? '' : values[field.name];
    }
  }

  function showSection(name) {
    section = name;
    byId('heading').textContent = t(name);
    for (const button of categories) {
      const active = name === button.dataset.panel;
      button.setAttribute('aria-pressed', String(active));
      byId(button.getAttribute('aria-controls')).hidden = !active;
    }
  }

  function showLogin(error = '') {
    if (signInStatus?.open && signInStatus.dataset.state !== 'pending') signInStatus.close();
    if (review.open) review.close('cancel');
    byId('review-values').replaceChildren();
    generation++;
    session = null;
    saved = false;
    unlock = expires = 0;
    warning = '';
    outcome = null;
    loginError = error;
    login.reset();
    settings.reset();
    for (const {caption} of pickers) caption.textContent = '';
    for (const item of settings.querySelectorAll('dd')) item.textContent = '';
    for (const note of settings.querySelectorAll('.field-reason')) note.textContent = '';
    const track = settings.querySelector('.charge-range');
    track.style.removeProperty('--low');
    track.style.removeProperty('--high');
    byId('warning').replaceChildren();
    delete byId('warning').dataset.message;
    byId('status').textContent = '';
    byId('workspace').hidden = byId('no-data').hidden = true;
    byId('password').type = 'password';
    byId('connecting').hidden = byId('editor').hidden = true;
    byId('signin').hidden = false;
    updateLogin();
  }

  function updateLogin() {
    const visible = byId('password').type === 'text';
    byId('reveal').setAttribute('aria-pressed', String(visible));
    byId('reveal').setAttribute('aria-label', t(visible ? 'hide' : 'show'));
    byId('login-error').hidden = !loginError;
    byId('login-error').textContent = t(loginError);
  }

  function sync(result, keepDraft) {
    const opening = !session;
    const firstReading = !session?.values;
    const edits = keepDraft ? changes() : {};
    const changed = session?.values && result.revision !== session.revision;
    const connected = demo ? result.connected !== false : result.connected === true;
    const writable = Boolean(demo) || result.writable === true;
    if (!(result.idleRemaining > 0) || (connected && !result.values)) throw new Error('Missing session data');
    if (!demo && connected && typeof result.charging !== 'boolean') throw new Error('Missing charging state');
    // Keep an existing draft visible, but locked, until the inverter can be read again.
    const values = result.values ?? session?.values;
    const revision = result.values ? result.revision : session?.revision;
    session = {values, revision, connected, writable, charging: result.charging,
      blocked: result.blocked ?? {}, confirm: result.confirm ?? []};
    if (demo) session.previewBlocks = result.previewBlocks;
    expires = Date.now() + result.idleRemaining * 1000;
    if (Number.isFinite(result.remaining)) unlock = Date.now() + result.remaining * 1000;
    if (result.values && (firstReading || changed || !keepDraft || result.error === 'partial')) {
      populate({...values, ...edits});
      saved = false;
      warning = (changed || result.error === 'conflict') && Object.keys(changes()).length ? 'conflict' : '';
    }
    // Keep the original request separate from the editable draft. A delayed
    // reading can verify a write, but can never prove we sent a skipped command.
    if (outcome) {
      if (connected) {
        outcome.applied = Object.keys(outcome.requested).filter(key =>
          !outcome.unsent.includes(key) && values[key] === outcome.requested[key]);
      }
      warning = 'interrupted';
    }
    if (connected && ['unreachable', 'disconnected', 'noData', 'otherSave'].includes(warning)) warning = '';
    if (!connected && !warning) warning = 'noData';
    if (opening) {
      if (demo) scenario.value = 'online';
      login.reset();
      byId('connecting').hidden = byId('signin').hidden = true;
      byId('editor').hidden = false;
      showSection('power');
      byId('editor').querySelector('h1').focus({preventScroll: true});
    }
    render();
  }

  async function refresh(activity = false) {
    if (busy) return;
    const attempt = ++generation;
    try {
      const result = await (activity ? request('activity', {}) : request('session'));
      if (attempt !== generation) return;
      if (result.error === 'session' || result.authenticated === false) return showLogin(session ? 'expired' : '');
      if (!result.authenticated) throw new Error('Session unavailable');
      sync(result, true);
    } catch {
      if (attempt !== generation) return;
      if (!session) return showLogin('unreachable');
      if (expires <= Date.now()) return showLogin('expired');
      session.connected = false;
      if (!outcome) warning = 'unreachable';
      render();
    }
  }

  async function reconnect() {
    if (reconnecting || busy) return;
    if (demo && !session.connected) scenario.value = 'online';
    reconnecting = true;
    render();
    try {
      await refresh();
    } finally {
      reconnecting = false;
      render();
    }
  }

  function validate(values) {
    // Keep existing readings, including decimal amps, intact until explicitly edited.
    const validLimit = key => {
      const field = byId(key);
      const value = values[key];
      return value === session.values[key] ||
        (Number.isInteger(value) && value >= Number(field.min) && value <= Number(field.max));
    };
    const cutoffOK = validLimit('cutoff');
    const floor = cutoffOK ? values.cutoff : session.values.cutoff;
    byId('grid').min = floor + 1;
    byId('return').min = floor + 2;
    const gridOK = Number.isInteger(values.grid) && values.grid > floor && values.grid <= 100;
    const returnOK = Number.isInteger(values.return) && values.return > floor + 1 && values.return <= 100;
    const wrongOrder = gridOK && returnOK && values.grid >= values.return;
    const totalOK = validLimit('maxCharge');
    const acOK = validLimit('maxAC');
    const invalidCurrentOrder = totalOK && acOK && values.maxAC >= values.maxCharge;
    byId('maxCharge').setAttribute('aria-invalid', String(!totalOK || invalidCurrentOrder));
    byId('maxAC').setAttribute('aria-invalid', String(!acOK || invalidCurrentOrder));
    byId('cutoff').setAttribute('aria-invalid', String(!cutoffOK));
    byId('grid').setAttribute('aria-invalid', String(!gridOK || wrongOrder));
    byId('return').setAttribute('aria-invalid', String(!returnOK || wrongOrder));
    let timesError = '';
    for (const key of ['output', 'charge']) {
      const start = byId(key + 'Start');
      const end = byId(key + 'End');
      const priority = key === 'output' ? 'auxiliaryOutput' : 'auxiliaryCharge';
      const active = values[priority] !== 'OFF';
      const modified = start.value !== session.values[start.name] || end.value !== session.values[end.name];
      const mustStop = session.values[priority] !== 'OFF' && active && modified;
      const invalid = !start.value || !end.value || (active && start.value === end.value) || mustStop;
      for (const field of [start, end]) field.setAttribute('aria-invalid', String(invalid));
      if (invalid) timesError = mustStop ? 'stopSchedule' : 'timeError';
    }
    if (!totalOK) return 'maxChargeError';
    if (!acOK) return 'maxACError';
    if (invalidCurrentOrder) return 'currentOrderError';
    if (!cutoffOK) return 'cutoffError';
    if (!gridOK || !returnOK || wrongOrder) return 'gridError';
    return timesError;
  }

  const secondsLeft = () => Math.max(0, Math.ceil((unlock - Date.now()) / 1000));
  const blocked = () => busy || checkingExpiry || reconnecting || !session?.writable
    || !session.connected || secondsLeft() > 0 || warning === 'otherSave';

  const requiresReview = () => Boolean(outcome) || warning === 'conflict';
  const blockedEdits = edits => Object.keys(edits).filter(name => session.blocked[name]);

  function saveRows() {
    const {requested, applied, unsent} = outcome;
    const uncertain = Object.keys(requested).filter(key => !applied.includes(key) && !unsent.includes(key));
    return [['applied', applied], ['uncertain', uncertain], ['unsent', unsent]].flatMap(
      ([status, keys]) => keys.map(key => [status, t(status), t(key), formatted(key, requested[key])]));
  }

  function showWarning(problem, edits) {
    const box = byId('warning');
    box.hidden = !problem;
    const rows = outcome ? saveRows() : [];
    const lines = [];
    if (outcome) {
      lines.push(t('saveCount').replace('{count}', outcome.applied.length).replace('{total}', rows.length));
      const reason = !session.connected && outcome.reason !== 'unknown' ? 'connection' : outcome.reason;
      lines.push(t('stopped-' + reason));
      if (session.connected && blockedEdits(edits).length) lines.push(t('policy'));
    } else if (problem) lines.push(t(problem).replace('{cutoff}', edits.cutoff ?? session.values.cutoff));
    if (problem === 'policy') lines.push(blockedEdits(edits).map(t).join(', '));
    if (problem === 'conflict') {
      for (const name of Object.keys(edits)) {
        lines.push(t(name), t('previousValue') + ' · ' + formatted(name, session.values[name]),
          t('nextValue') + ' · ' + formatted(name, edits[name]));
      }
    }
    const message = lines.join('\n');
    const retry = !session.connected || ['unreachable', 'otherSave'].includes(problem);
    const review = !retry && requiresReview() && problem === warning;
    const signature = JSON.stringify([message, rows, retry, review, reconnecting]);
    if (box.dataset.message === signature) return;
    box.dataset.message = signature;
    box.classList.toggle('save-result', Boolean(outcome));
    box.replaceChildren();
    if (outcome) {
      const heading = document.createElement('strong');
      heading.textContent = lines[0];
      const detail = document.createElement('div');
      detail.textContent = lines.slice(1).join(' ');
      const list = document.createElement('ul');
      for (const [status, label, name, value] of rows) {
        const row = document.createElement('li');
        const state = document.createElement('strong');
        state.className = status;
        state.textContent = label;
        const field = document.createElement('span');
        field.textContent = name + ' · ' + value.replace(/ A$/, '\u00a0A');
        row.append(state, field);
        list.append(row);
      }
      box.append(heading, detail, list);
    } else box.textContent = message;
    function addAction(label, handler) {
      const action = document.createElement('button');
      action.type = 'button';
      action.className = 'text-action';
      action.disabled = reconnecting;
      action.textContent = t(label);
      action.addEventListener('click', handler);
      box.append(action);
    }
    if (retry || rows.some(([status]) => status === 'uncertain')) addAction('reconnect', reconnect);
    if (review) addAction('reviewed', () => {
      outcome = null;
      warning = '';
      render();
    });
  }

  function formatted(key, value) {
    if (Number.isNaN(value)) return '—';
    if (typeof value === 'boolean') return t(value ? 'on' : 'off');
    if (['grid', 'return', 'cutoff'].includes(key)) return value + '%';
    if (['maxCharge', 'maxAC'].includes(key)) return value + ' A';
    return t(value === 'OFF' ? 'off' : value);
  }

  function render() {
    if (!session) return;
    byId('logout').disabled = busy || reconnecting;
    byId('refresh').disabled = busy || reconnecting;
    byId('refresh').hidden = Boolean(demo) || !session.connected;
    byId('access-mode').textContent = t(demo ? 'preview' : session.writable ? 'inverter' : 'monitor');
    byId('workspace').hidden = !session.values;
    byId('no-data').hidden = Boolean(session.values);
    if (!session.values) {
      byId('no-data-message').textContent = t(warning || 'noData');
      byId('reconnect').disabled = busy || reconnecting;
      return;
    }
    const edits = changes();
    const dirty = Object.keys(edits).length > 0;
    const values = {...session.values, ...edits};
    const invalid = validate(values);
    const locked = blocked();
    lastTick = secondsLeft();
    for (const {select, caption} of pickers) {
      const label = select.selectedOptions[0]?.textContent ?? '—';
      if (caption.textContent !== label) caption.textContent = label;
    }
    if (demo) {
      scenario.disabled = busy;
      session.blocked = session.previewBlocks[scenario.value];
    }
    const previewMode = demo && ['charging', 'standby', 'offline'].includes(scenario.value);
    const mode = !session.connected ? 'offline' : previewMode ? scenario.value : 'online';
    byId('connection').dataset.mode = mode;
    byId('connection').querySelector('span').textContent = t(mode);
    for (const field of fields) {
      const reason = session.blocked[field.name];
      const note = byId(field.name + '-reason');
      note.hidden = !reason;
      note.textContent = reason ? t('blocked-' + reason) : '';
      field.disabled = locked || Boolean(reason);
      field.closest('label, .setting').classList.toggle('edited', field.name in edits);
    }
    for (const button of steps) {
      const field = byId(button.dataset.target);
      const limit = button.dataset.step === '1' ? field.max : field.min;
      button.disabled = field.disabled || read(field) === Number(limit);
    }
    for (const button of categories) {
      const panel = byId(button.getAttribute('aria-controls'));
      button.classList.toggle('edited', Boolean(panel.querySelector('.edited')));
    }
    for (const item of settings.querySelectorAll('dd')) item.textContent = formatted(item.id, values[item.id]);
    const track = settings.querySelector('.charge-range');
    track.hidden = Boolean(settings.querySelector('.threshold input[aria-invalid="true"], #cutoff[aria-invalid="true"]'));
    track.style.setProperty('--low', values.grid + '%');
    track.style.setProperty('--high', values.return + '%');
    const restricted = blockedEdits(edits).length > 0;
    byId('save').disabled = locked || !dirty || Boolean(invalid) || restricted || requiresReview();
    if (review.open && byId('save').disabled) review.close('cancel');
    byId('save').textContent = t(saving ? 'saving' : 'save');
    byId('cancel').disabled = !dirty || busy || reconnecting || (Boolean(outcome) && !session.connected);
    const status = byId('status');
    let message = t(saving ? 'verifying' : dirty ? 'dirty' : !session.writable ? 'readOnly' : saved ? 'saved' : 'clean');
    if (lastTick) {
      const clock = Math.floor(lastTick / 60) + ':' + String(lastTick % 60).padStart(2, '0');
      message += ' · ' + t('cooldown') + ' ' + clock;
    }
    status.setAttribute('aria-live', lastTick && lastTick < 60 ? 'off' : 'polite');
    if (status.textContent !== message) status.textContent = message;
    status.classList.toggle('success', saved);
    const issue = outcome ? 'interrupted' : !session.connected ? warning || 'noData' : restricted ? 'policy' : invalid || warning;
    showWarning(issue, edits);
  }

  function translate() {
    for (const node of document.querySelectorAll('[data-copy]')) node.textContent = t(node.dataset.copy);
    byId('categories').setAttribute('aria-label', t('settings'));
    for (const step of steps) {
      const verb = step.dataset.step === '1' ? 'increase' : 'decrease';
      step.setAttribute('aria-label', t(verb) + ' · ' + t(step.dataset.target));
    }
    updateLogin();
    showSection(section);
    render();
  }

  byId('fill')?.addEventListener('click', () => {
    for (const [key, value] of Object.entries(demo)) byId(key).value = value;
    loginError = '';
    updateLogin();
    byId('submit-login').focus();
  });
  byId('reveal').addEventListener('click', () => {
    const field = byId('password');
    field.type = field.type === 'password' ? 'text' : 'password';
    updateLogin();
  });
  let dismissTimer;
  function showSignInStatus(state) {
    // A page loaded across a release can still have the previous login form.
    if (!signInStatus?.showModal) return;
    clearTimeout(dismissTimer);
    signInStatus.dataset.state = state;
    for (const card of signInStatus.querySelectorAll('.auth-state')) {
      card.hidden = card.dataset.state !== state;
    }
    if (state === 'denied') {
      const reason = signInStatus.querySelector('.auth-state[data-state=denied] p');
      reason.dataset.copy = loginError === 'throttled' ? 'throttled' : 'signinRetry';
      reason.textContent = t(reason.dataset.copy);
    }
    if (!signInStatus.open) signInStatus.showModal();
    // The full two seconds start at the result, regardless of network latency.
    if (state !== 'pending') dismissTimer = setTimeout(() => signInStatus.close(), 2000);
  }

  signInStatus?.addEventListener('cancel', event => {
    if (signInStatus.dataset.state === 'pending') event.preventDefault();
  });
  signInStatus?.addEventListener('click', event => {
    if (event.target !== signInStatus || signInStatus.dataset.state === 'pending') return;
    const {left, top, right, bottom} = signInStatus.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) {
      signInStatus.close();
    }
  });
  signInStatus?.addEventListener('close', () => {
    if (signInStatus.open) return;
    clearTimeout(dismissTimer);
    const target = session ? byId('editor').querySelector('h1') : byId('username');
    target.focus({preventScroll: true});
  });

  window.addEventListener('languagechange', translate);
  translate();
  // The local gallery shares the dialog, but never starts a session or polls the API.
  if (demo && window.previewSignIn) return window.previewSignIn(showSignInStatus);

  login.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || signInStatus?.open) return;
    const username = byId('username').value;
    const password = byId('password').value;
    const code = byId('code').value;
    // The local training form must never transmit a visitor's own credentials.
    const valid = demo
      ? username === demo.username && password === demo.password && code === demo.code
      : /^[a-zA-Z0-9._@-]{1,64}$/.test(username) && password.length >= 15 && /^[0-9]{6}$/.test(code);
    if (!valid) {
      loginError = demo ? 'demoCredentials' : 'credentials';
      updateLogin();
      return;
    }
    generation++;
    busy = byId('submit-login').disabled = true;
    showSignInStatus('pending');
    try {
      const pending = request('login', {username, password, code});
      byId('password').value = byId('code').value = '';
      byId('password').type = 'password';
      loginError = '';
      updateLogin();
      const result = await pending;
      if (result.error === 'credentials' || result.error === 'throttled') {
        showLogin(result.error);
        showSignInStatus('denied');
      } else {
        if (result.authenticated !== true || result.error) throw new Error('Sign-in unavailable');
        lastActivity = Date.now();
        sync(result, false);
        channel?.postMessage('session');
        showSignInStatus('granted');
      }
    } catch {
      showLogin('unreachable');
      showSignInStatus('unavailable');
    } finally {
      busy = byId('submit-login').disabled = false;
      render();
    }
  });
  byId('logout').addEventListener('click', async () => {
    if (Object.keys(changes()).length && !window.confirm(t('discard'))) return;
    generation++;
    busy = true;
    render();
    try {
      const result = await request('logout', {});
      if (result.authenticated !== false) throw new Error('Sign out failed');
      showLogin();
      channel?.postMessage('session');
      byId('username').focus();
    } catch {
      if (!outcome) warning = 'logoutError';
    } finally {
      busy = false;
      render();
    }
  });

  function edited() {
    saved = false;
    if (!outcome && (!requiresReview() || !Object.keys(changes()).length)) warning = '';
    render();
  }

  for (const button of categories) {
    button.addEventListener('click', () => showSection(button.dataset.panel));
  }
  for (const button of steps) {
    button.addEventListener('click', () => {
      if (blocked()) return;
      const field = byId(button.dataset.target);
      field.stepUp(Number(button.dataset.step));
      edited();
    });
  }
  byId('panels').addEventListener('input', edited);
  byId('reconnect').addEventListener('click', reconnect);
  byId('refresh').addEventListener('click', reconnect);
  scenario?.addEventListener('change', () => {
    if (warning === 'disconnected') warning = '';
    render();
  });
  byId('cancel').addEventListener('click', () => {
    outcome = null;
    populate(session.values);
    edited();
  });

  function needsChargingReview(edits) {
    const charging = demo ? scenario.value === 'charging' : session.charging;
    return charging && Object.keys(edits).some(name => chargingSettings.has(name));
  }

  function reviewChanges(edits, routingChange, chargingChange) {
    const list = byId('review-values');
    list.replaceChildren();
    for (const [key, value] of Object.entries(edits)) {
      const label = document.createElement('dt');
      label.textContent = t(key);
      const pair = document.createElement('dd');
      const before = document.createElement('span');
      const arrow = document.createElement('span');
      const after = document.createElement('strong');
      before.textContent = formatted(key, session.values[key]);
      after.textContent = formatted(key, value);
      arrow.textContent = '→';
      arrow.setAttribute('aria-hidden', 'true');
      pair.append(before, arrow, after);
      list.append(label, pair);
    }
    byId('review-demo').hidden = !demo;
    byId('review-charging').hidden = !chargingChange;
    byId('review-routing').hidden = !routingChange;
    byId('review-export').hidden = edits.output !== 'PV-Utility-Battery (Grid-Tied PV)' && edits.auxiliaryOutput !== 'SUF';
    review.returnValue = 'cancel';
    return new Promise(resolve => {
      review.addEventListener('close', () => {
        list.replaceChildren();
        resolve(review.returnValue === 'apply');
      }, {once: true});
      review.showModal();
      review.querySelector('.review-body').scrollTop = 0;
    });
  }

  function confirmChanges(edits, sensitive, chargingChange) {
    const names = Object.keys(edits);
    const routingChange = names.some(name => routing.has(name));
    if (routingChange || chargingChange) return reviewChanges(edits, routingChange, chargingChange);
    const lines = names.map(name => t(name) + ' · ' + formatted(name, session.values[name])
      + ' → ' + formatted(name, edits[name]));
    const prompts = [t(demo ? 'demoConfirm' : 'confirmChanges'), lines.join('\n')];
    if (sensitive.length) prompts.push(t('confirmSensitive') + ' · ' + sensitive.map(t).join(', '));
    return window.confirm(prompts.join('\n\n'));
  }

  settings.addEventListener('submit', async event => {
    event.preventDefault();
    if (!session || blocked() || byId('save').disabled || review.open) return;
    const payload = {revision: session.revision, changes: changes()};
    if (!Object.keys(payload.changes).length || validate({...session.values, ...payload.changes})
        || blockedEdits(payload.changes).length || requiresReview()) return render();
    if (demo) payload.scenario = scenario.value;
    const sensitive = Object.keys(payload.changes).filter(name => session.confirm.includes(name));
    const chargingChange = needsChargingReview(payload.changes);
    if (!await confirmChanges(payload.changes, sensitive, chargingChange)) return;
    // The session or inverter state can change while the review is open.
    if (!session || blocked() || byId('save').disabled || session.revision !== payload.revision
        || Date.now() >= expires || blockedEdits(payload.changes).length || requiresReview()) return render();
    if (chargingChange !== needsChargingReview(payload.changes)) {
      warning = 'conflict';
      return render();
    }
    payload.confirmed = sensitive;
    if (chargingChange) payload.chargingConfirmed = true;
    generation++;
    saving = busy = true;
    warning = '';
    render();
    try {
      const result = await request('save', payload);
      if (result.error === 'session') return showLogin('expired');
      if (result.error === 'busy') {
        warning = 'otherSave';
      } else if (result.error === 'offline') {
        session.connected = false;
        warning = 'disconnected';
      } else if (result.error === 'readonly') {
        session.writable = false;
        warning = 'readOnly';
      } else if (result.error === 'invalid') warning = 'invalid';
      else if (result.authenticated && result.values) {
        if (result.error === 'partial') {
          outcome = {requested: payload.changes, applied: result.applied ?? [],
                     unsent: result.unsent ?? [], reason: result.reason ?? 'unknown'};
        }
        sync(result, Boolean(result.error));
        if (result.error === 'policy') {
          warning = 'policy';
        } else if (result.error === 'conflict') {
          warning = 'conflict';
        } else if (!result.error) {
          saved = true;
        }
        channel?.postMessage('settings');
      } else {
        warning = 'unknown';
      }
    } catch {
      // A transport failure after a request leaves its outcome unknown. Never auto-replay.
      warning = 'unknown';
    } finally {
      if (warning === 'unknown') {
        outcome = {requested: payload.changes, applied: [], unsent: [], reason: 'unknown'};
        warning = 'interrupted';
        session.connected = false;
      }
      saving = busy = false;
      render();
    }
  });

  function activity() {
    if (!session?.connected || busy || reconnecting || Date.now() - lastActivity < 30000) return;
    lastActivity = Date.now();
    refresh(true);
  }
  for (const type of ['pointerdown', 'keydown', 'input']) {
    document.addEventListener(type, activity, {passive: true});
  }
  if (channel) channel.onmessage = event => {
    if (event.data === 'session' || session?.connected) refresh();
  };
  window.addEventListener('pagehide', event => {
    // History navigation can restore an old document after sign-out in another tab.
    if (!event.persisted || busy) return;
    showLogin();
    byId('signin').hidden = true;
    byId('connecting').hidden = false;
  });
  window.addEventListener('pageshow', event => { if (event.persisted) refresh(); });
  document.addEventListener('visibilitychange', () => {
    if (session?.connected && !document.hidden) refresh();
  });
  setInterval(async () => {
    if (!session || busy || checkingExpiry || reconnecting) return;
    if (Date.now() >= expires) {
      checkingExpiry = true;
      render();
      try {
        await refresh();
      } finally {
        checkingExpiry = false;
        render();
      }
    } else if (secondsLeft() !== lastTick) {
      render();
    }
  }, 500);

  refresh();
})();
