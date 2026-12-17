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

const fields = [...html.matchAll(/<input [^>]+name="[^"]+"[^>]*>/g)].map(([tag]) => ({
  ...Object.fromEntries([...tag.matchAll(/(\w+)="([^"]*)"/g)].map(([, key, value]) => [key, value])),
  get valueAsNumber() { return this.value === '' ? NaN : Number(this.value); },
  setAttribute(name, value) { this[name] = value; }
}));
const nodes = Object.fromEntries(fields.map(field => [field.name, field]));
nodes.save = {disabled: false};
const values = {
  maxCharge: 100, maxAC: 30.5, cutoff: 10, grid: 35, return: 45,
  auxiliaryOutput: 'OFF', auxiliaryCharge: 'OFF', outputStart: '00:00', outputEnd: '00:00',
  chargeStart: '00:00', chargeEnd: '00:00', backlight: true, autoReturn: true
};
let submit, accepted = true;
const sent = [];
const session = {values, revision: 'a'.repeat(64), confirm: ['cutoff', 'maxAC', 'maxCharge'], blocked: {},
                 connected: true, writable: true};
const context = vm.createContext({
  fields, session, byId: name => nodes[name], settings: {addEventListener(key, fn) { submit = fn; }},
  window: {confirm: () => accepted}, document: {documentElement: {lang: 'en'}},
  render() {}, sync() {}, channel: null, generation: 0, busy: false, saving: false, saved: false,
  checkingExpiry: false, reconnecting: false, warning: '', unlock: 0, demo: false,
  async request(action, payload) {
    sent.push([action, JSON.parse(JSON.stringify(payload))]);
    return {authenticated: true, values};
  }
});
vm.runInContext(read('management-i18n.js'), context);
context.t = context.window.managementText;
vm.runInContext([
  section('function read(field)', 'function showSection'),
  section('function validate(values)', 'function showWarning'),
  section('function formatted(', 'function render()'),
  section('function confirmChanges(', 'function activity()')
].join('\n'), context);

async function testForm() {
  context.populate(values);
  assert.deepEqual(Object.keys(context.changes()), [], 'Unchanged decimal amperage is preserved');
  for (const lang of ['en', 'el', 'ru']) {
    context.document.documentElement.lang = lang;
    for (const key of ['currents', 'maxChargeError', 'maxACError', 'currentOrderError', 'cutoffError']) {
      assert.notEqual(context.t(key), key, lang + ' ' + key);
    }
  }
  for (const [draft, issue] of [
    [{maxCharge: 9}, 'maxChargeError'], [{maxCharge: 161}, 'maxChargeError'],
    [{maxCharge: 100.5}, 'maxChargeError'], [{maxAC: 101}, 'maxACError'],
    [{maxAC: 9}, 'maxACError'], [{maxAC: ''}, 'maxACError'], [{maxCharge: 20}, 'currentOrderError'],
    [{cutoff: 4}, 'cutoffError'], [{cutoff: 31}, 'cutoffError'], [{cutoff: 10.1}, 'cutoffError'],
    [{cutoff: 25, grid: 25}, 'gridError'], [{grid: 45}, 'gridError']
  ]) {
    context.populate({...values, ...draft});
    assert.equal(context.validate({...values, ...context.changes()}), issue);
    await submit({preventDefault() {}});
  }
  const limits = {maxCharge: 160, maxAC: 100, cutoff: 30};
  context.populate({...values, ...limits});
  assert.equal(context.validate({...values, ...limits}), '');
  assert.equal(nodes.grid.min, 31);
  assert.equal(nodes.return.min, 32);
  session.blocked.maxCharge = 'charging';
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
  console.log('Management draft limits, translations, safety locks, cooldown and confirmation payload passed.');
}
testForm().catch(error => { console.error(error); process.exitCode = 1; });
