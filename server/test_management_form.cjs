// Run the actual Management draft/confirmation handlers in isolation. No network or browser session.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = file => fs.readFileSync(path.join(__dirname, '..', file), 'utf8');
const source = read('management.js');
const html = read('management.html');

function section(start, end) {
  const offset = source.indexOf(start);
  const next = source.indexOf(end, offset);
  assert.ok(offset >= 0 && next > offset, start);
  return source.slice(offset, next);
}

const fields = [...html.matchAll(/<(?:input|select) [^>]+name="[^"]+"[^>]*>/g)].map(([tag]) => ({
  ...Object.fromEntries([...tag.matchAll(/(\w+)="([^"]*)"/g)].map(([, key, value]) => [key, value])),
  get valueAsNumber() { return this.value === '' ? NaN : Number(this.value); },
  setAttribute(name, value) { this[name] = value; }
}));
const nodes = Object.fromEntries(fields.map(field => [field.name, field]));
nodes.save = {disabled: false};
for (const name of ['review-export', 'review-demo', 'review-values', 'review-routing', 'review-charging']) {
  assert.ok(html.includes('id="' + name + '"'));
  nodes[name] = {replaceChildren() {}, append() {}};
}
const review = {
  open: false,
  addEventListener(event, callback) { assert.equal(event, 'close'); this.onClose = callback; },
  showModal() { this.open = true; },
  querySelector() { return {}; },
  close(value) { this.returnValue = value; this.open = false; this.onClose(); }
};
const values = {
  output: 'PV-Battery-Utility', charge: 'PV Only', buzzer: 'Beeps Off',
  maxCharge: 100, maxAC: 30.5, cutoff: 10, grid: 35, return: 45,
  auxiliaryOutput: 'OFF', auxiliaryCharge: 'OFF', outputStart: '00:00', outputEnd: '00:00',
  chargeStart: '00:00', chargeEnd: '00:00', backlight: true, autoReturn: true
};
let submit, accepted = true;
const sent = [];
const session = {values, revision: 'a'.repeat(64), confirm: ['cutoff', 'charge', 'maxAC', 'maxCharge'], blocked: {},
                 connected: true, writable: true, charging: false};
const context = vm.createContext({
  fields, session, byId: name => nodes[name], settings: {addEventListener(key, fn) { submit = fn; }},
  window: {confirm: () => accepted}, document: {documentElement: {lang: 'en'},
    createElement() { return {append() {}, setAttribute() {}}; }},
  review, expires: Date.now() + 600000,
  render() {}, sync() {}, channel: null, generation: 0, busy: false, saving: false, saved: false,
  checkingExpiry: false, reconnecting: false, warning: '', outcome: null, unlock: 0, demo: false,
  async request(action, payload) {
    sent.push([action, JSON.parse(JSON.stringify(payload))]);
    return {authenticated: true, values};
  }
});
vm.runInContext(read('management-i18n.js'), context);
context.t = context.window.managementText;
vm.runInContext([
  section('const routing =', 'const fields ='),
  section('function read(field)', 'function showSection'),
  section('function validate(values)', 'function showWarning'),
  section('function formatted(', 'function render()'),
  section('function needsChargingReview(', 'function activity()')
].join('\n'), context);

async function testForm() {
  context.populate(values);
  assert.deepEqual(Object.keys(context.changes()), [], 'Unchanged decimal amperage is preserved');
  for (const lang of ['en', 'el', 'ru']) {
    context.document.documentElement.lang = lang;
    for (const key of ['currents', 'maxChargeError', 'maxACError', 'currentOrderError', 'cutoffError',
      'reviewTitle', 'routingRisk', 'chargingRisk', 'reviewDelay', 'keepEditing', 'confirmSave', 'notCharging', 'charging',
      'saveCount', 'applied', 'uncertain', 'unsent', 'verifying', 'stopped-connection', 'stopped-timeout',
      'stopped-deadline', 'stopped-policy', 'stopped-changed', 'stopped-unknown']) {
      assert.notEqual(context.t(key), key, lang + ' ' + key);
    }
  }
  for (const [draft, issue] of [
    [{maxCharge: 9}, 'maxChargeError'], [{maxCharge: 161}, 'maxChargeError'],
    [{maxCharge: 100.5}, 'maxChargeError'], [{maxAC: 101}, 'maxACError'],
    [{maxAC: 9}, 'maxACError'], [{maxAC: ''}, 'maxACError'], [{maxCharge: 20}, 'currentOrderError'],
    [{maxAC: 100}, 'currentOrderError'], [{maxAC: 30, maxCharge: 30}, 'currentOrderError'],
    [{cutoff: 4}, 'cutoffError'], [{cutoff: 31}, 'cutoffError'], [{cutoff: 10.1}, 'cutoffError'],
    [{cutoff: 25, grid: 25}, 'gridError'], [{grid: 45}, 'gridError']
  ]) {
    context.populate({...values, ...draft});
    assert.equal(context.validate({...values, ...context.changes()}), issue);
    await submit({preventDefault() {}});
  }
  assert.equal(context.validate({...values, maxAC: 99}), '');
  const limits = {maxCharge: 160, maxAC: 100, cutoff: 30};
  context.populate({...values, ...limits});
  assert.equal(context.validate({...values, ...limits}), '');
  assert.equal(nodes.grid.min, 31);
  assert.equal(nodes.return.min, 32);
  session.blocked.maxCharge = 'fault';
  await submit({preventDefault() {}});
  delete session.blocked.maxCharge;
  context.unlock = Date.now() + 60000;
  await submit({preventDefault() {}});
  context.unlock = 0;
  accepted = false;
  await submit({preventDefault() {}});
  assert.equal(sent.length, 0, 'Invalid, restricted, cooling down or cancelled drafts never leave the form');
  accepted = true;
  await submit({preventDefault() {}});
  assert.deepEqual(sent, [['save', {changes: limits, revision: session.revision, confirmed: Object.keys(limits)}]]);
  sent.length = 0;
  session.confirm.push('grid', 'return');
  context.populate({...values, grid: 40, return: 50});
  for (const outcome of ['cancel', 'locked', 'expired', 'apply']) {
    const pending = submit({preventDefault() {}});
    assert.equal(review.open, true);
    assert.equal(sent.length, 0);
    if (outcome === 'locked') session.blocked.grid = 'fault';
    if (outcome === 'expired') context.expires = Date.now() - 1;
    review.close(outcome === 'cancel' ? 'cancel' : 'apply');
    await pending;
    delete session.blocked.grid;
    context.expires = Date.now() + 600000;
  }
  assert.deepEqual(sent, [['save', {changes: {grid: 40, return: 50}, revision: session.revision,
                                    confirmed: ['grid', 'return']}]]);
  for (const key of ['output', 'grid', 'return', 'auxiliaryOutput', 'auxiliaryCharge']) {
    const pending = context.confirmChanges({[key]: key === 'auxiliaryOutput' ? 'SUF' : values[key]}, [key], false);
    assert.equal(review.open, true);
    assert.equal(nodes['review-routing'].hidden, false);
    assert.equal(nodes['review-charging'].hidden, true);
    assert.equal(nodes['review-export'].hidden, key !== 'auxiliaryOutput');
    review.close('cancel');
    assert.equal(await pending, false);
  }

  session.charging = true;
  session.confirm.push('output');
  for (const draft of [{charge: 'PV and Utility'}, {maxCharge: 125}, {maxAC: 15},
    {output: 'PV-Utility-Battery (Grid-Tied PV)', charge: 'PV Priority', maxAC: 50, maxCharge: 120}]) {
    sent.length = 0;
    context.populate({...values, ...draft});
    for (const outcome of ['cancel', 'fault', 'stopped', 'apply']) {
      const pending = submit({preventDefault() {}});
      assert.equal(review.open, true);
      assert.equal(nodes['review-charging'].hidden, false);
      assert.equal(nodes['review-routing'].hidden, !draft.output);
      assert.equal(nodes['review-export'].hidden, !draft.output);
      if (outcome === 'fault') session.blocked[Object.keys(draft)[0]] = 'fault';
      if (outcome === 'stopped') session.charging = false;
      review.close(outcome === 'cancel' ? 'cancel' : 'apply');
      await pending;
      if (outcome !== 'apply') assert.equal(sent.length, 0);
      session.blocked = {};
      session.charging = true;
      context.warning = '';
    }
    assert.deepEqual(sent, [['save', {changes: draft, revision: session.revision,
      confirmed: fields.map(field => field.name).filter(name => name in draft), chargingConfirmed: true}]]);
  }
  sent.length = 0;
  context.populate({...values, grid: 40});
  const routingOnly = submit({preventDefault() {}});
  assert.equal(nodes['review-charging'].hidden, true);
  review.close('apply');
  await routingOnly;
  assert.equal('chargingConfirmed' in sent[0][1], false);

  session.charging = false;
  context.populate({...values, grid: 40, maxAC: 15});
  const started = submit({preventDefault() {}});
  assert.equal(nodes['review-charging'].hidden, true);
  session.charging = true;
  review.close('apply');
  await started;
  assert.equal(context.warning, 'conflict');
  assert.equal(sent.length, 1, 'Starting to charge during review needs fresh consent');
  context.warning = '';
  session.charging = false;
  context.demo = true;
  context.scenario = {value: 'charging'};
  context.populate({...values, maxAC: 25});
  const preview = submit({preventDefault() {}});
  assert.equal(review.open, true);
  assert.equal(nodes['review-charging'].hidden, false);
  assert.equal(nodes['review-demo'].hidden, false);
  review.close('apply');
  await preview;
  assert.deepEqual(sent.at(-1), ['save', {changes: {maxAC: 25}, revision: session.revision,
    confirmed: ['maxAC'], scenario: 'charging', chargingConfirmed: true}]);
  context.demo = false;

  // A delayed report must reconcile only the submitted draft and keep skipped fields visible.
  vm.runInContext(section('function sync(', 'async function refresh('), context);
  const original = {...values, maxAC: 40};
  const draft = {output: 'PV-Utility-Battery', charge: 'PV and Utility', maxAC: 50};
  const snapshot = {...session, authenticated: true, idleRemaining: 800, values: original, remaining: 0};
  for (const charging of [undefined, 'off', null]) {
    assert.throws(() => context.sync({...snapshot, charging}, false), /Missing charging state/);
  }
  context.sync(snapshot, false);
  context.populate({...original, ...draft});
  let dispatches = 0;
  context.request = async () => {
    dispatches++;
    return {...snapshot, error: 'partial', reason: 'timeout', applied: [], unconfirmed: ['maxAC'],
            unsent: ['charge', 'output'], remaining: 60};
  };
  const save = submit({preventDefault() {}});
  review.close('apply');
  await save;
  const states = () => Array.from(context.saveRows(), row => row[0]);
  assert.deepEqual(states(), ['uncertain', 'unsent', 'unsent']);
  const latest = {...snapshot, values: {...original, maxAC: 50}, revision: 'b'.repeat(64)};
  context.sync({...latest, connected: false, values: undefined}, true);
  assert.equal(context.session.connected, false);
  assert.deepEqual(states(), ['uncertain', 'unsent', 'unsent']);
  context.sync(latest, true);
  assert.equal(context.warning, 'interrupted');
  assert.deepEqual(states(), ['applied', 'unsent', 'unsent']);
  assert.deepEqual({...context.changes()}, {output: draft.output, charge: draft.charge});
  await submit({preventDefault() {}});
  assert.equal(dispatches, 1, 'An explicit review is still required after cooldown');
  context.sync({...latest, revision: 'c'.repeat(64), values: {...latest.values, charge: draft.charge}}, true);
  assert.deepEqual(states(), ['applied', 'unsent', 'unsent'], 'An external change is not our write');
  assert.deepEqual(Object.keys(context.changes()), ['output']);
  context.outcome = null;
  context.warning = '';
  context.request = async () => { throw new Error('Lost browser response'); };
  const lost = submit({preventDefault() {}});
  review.close('apply');
  await lost;
  assert.equal(context.session.connected, false);
  assert.deepEqual(states(), ['uncertain'], 'A lost response cannot identify unsent fields');
  console.log('Management limits, translations, locks, cooldown, charging review and interrupted saves passed.');
}
testForm().catch(error => { console.error(error); process.exitCode = 1; });
