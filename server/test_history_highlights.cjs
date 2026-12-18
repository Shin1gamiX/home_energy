'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../history.js'), 'utf8');
const start = source.indexOf('function createHistoryHighlights() {');
const end = source.indexOf('\nfunction ', start + 1);
assert.ok(start >= 0 && end > start);
const { scan, visible } = vm.runInNewContext(source.slice(start, end) + '\ncreateHistoryHighlights()');

// Use absolute times across midnight in Athens. Clone VM results into this realm for strict assertions.
const midnight = Date.parse('2026-11-16T00:00:00+02:00') / 1000;
const at = minute => midnight + minute * 60;
const range = (start, end) => ({ from: at(start), to: at(end) });
const event = (kind, start, end) => ({ kind, ...range(start, end) });
const jump = (minute, before, after) => ({ ...event('jump', minute, minute + 1), before, after });
const row = (minute, values, counts = {}) => ({
  t: at(minute), values, counts: { ...Object.fromEntries(Object.keys(values).map(key => [key, 1])), ...counts },
});
const charge = (minute, soc) => row(minute, { soc });
const detect = (rows, view, cutoff = view.to, earlier = false) => structuredClone(scan(rows, view, cutoff, earlier));

const unsorted = [charge(1, 0), charge(-2, 30.5), charge(0, 50), charge(-1, 40), charge(2, 10)];
const original = structuredClone(unsorted);
assert.deepEqual(detect(unsorted, range(-2, 3)), [
  jump(0, 40, 50), jump(1, 50, 0), jump(2, 0, 10),
], 'Flag each adjacent change of at least ten percentage points in either direction, including across dates');
assert.deepEqual(unsorted, original, 'Scanning preserves the original rows, order and sample counts');

const interrupted = [
  charge(0, 95), row(1, { soc: null }), row(2, { soc: NaN }), charge(3, 35),
  row(4, { load: 0 }), row(5, { soc: 100, load: 400 }, { soc: 0 }), charge(6, 90),
];
assert.deepEqual(detect(interrupted, range(0, 7)), [
  event('gap', 1, 3), event('missing', 4, 6),
], 'Missing all readings and missing only battery percentage are distinct. Neither implies a jump');
assert.deepEqual(detect([charge(0, 100), charge(4, 30)], range(0, 5)), [event('gap', 1, 4)],
  'Absent rows also break the charge comparison');

const day = range(0, 1440);
assert.deepEqual(detect([], day), [], 'No gap before monitoring began');
assert.deepEqual(detect([], day, day.to, true), [event('gap', 0, 1440)], 'Entire missing day after recording began');
assert.deepEqual(detect([charge(2, 40)], day, at(5) + 35), [event('gap', 3, 5)],
  'Do not mark unrecorded time before the first sample, the unfinished minute or future minutes');
assert.deepEqual(detect([charge(2, 40)], day, at(5) + 35, true), [event('gap', 0, 2), event('gap', 3, 5)]);
assert.deepEqual(detect([charge(0, 100), charge(1, 60), charge(2, 20)], range(0.5, 3), at(2) + 59), [],
  'A partial start and a partial end cannot participate in a jump');
assert.deepEqual(detect([charge(-1, 70), charge(0, 50), charge(1, 20)], range(0, 1), at(10)), [],
  'The requested range excludes both neighboring readings even when the snapshot is newer');
assert.deepEqual(detect([], day, at(-1), true), [], 'A wholly future range is empty');

const rows = [
  charge(0, 55), row(1, { soc: 45, charging_discrepancy_w: 250 }),
  row(2, { soc: 45, charging_discrepancy_w: 300 }), row(3, { soc: 45, charging_discrepancy_w: 0 }),
  row(4, { soc: 45, charging_discrepancy_w: 500 }, { charging_discrepancy_w: 0 }),
  row(5, { pv: 100 }), charge(9, 15),
];
const events = detect(rows, range(0, 10));
const expected = [jump(1, 55, 45), event('mismatch', 1, 3), event('missing', 5, 6), event('gap', 6, 9)];
assert.deepEqual(events, expected, 'Group adjacent positive, counted charging flags independently of battery jumps');
const show = (group, keys, view = range(0, 10)) => structuredClone(visible(events, group, keys, view));
assert.deepEqual(show('soc', ['soc']), [expected[0], expected[2], expected[3]]);
for (const key of ['battery', 'grid', 'grid_battery', 'pv']) {
  assert.deepEqual(show('power', ['load', key]), [expected[1], expected[3]], key);
}
assert.deepEqual(show('power', ['load', 'grid_house']), [expected[3]]);
assert.deepEqual(show('voltage', ['battery_voltage']), [expected[3]]);
assert.deepEqual(show('power', ['pv'], range(2, 8)), [event('mismatch', 2, 3), event('gap', 6, 8)],
  'Clip intervals to the zoom window at both edges');
assert.deepEqual(show('soc', ['soc'], range(2, 5)), [], 'Events touching a zoom boundary are outside the view');
assert.deepEqual(show('soc', ['soc'], range(1, 2)), [jump(1, 55, 45)], 'Zoom retains the original before/after pair');
assert.deepEqual(events, expected, 'Changing charts and zoom does not edit the cached events');

console.log('History highlights passed: jumps, gaps, missing charge, time boundaries, charging flags and zoom.');
