'use strict';
const { t } = window.energyI18n;
if (location.hostname === '127.0.0.1' && location.port === '8766') {
  const notice = document.createElement('p');
  notice.dataset.i18n = 'Design preview · simulated history, not live inverter data.';
  notice.textContent = t(notice.dataset.i18n);
  document.querySelector('.intro').append(notice);
}
const metrics = {
  pv: { get label() { return t('Solar total'); }, get color() { return historyColor('#c39232'); }, unit: 'W', group: 'power' },
  pv1_power: { get label() { return t('PV1 power'); }, get color() { return historyColor('#b56610'); }, unit: 'W', group: 'power' },
  pv2_power: { get label() { return t('PV2 power'); }, get color() { return historyColor('#365dc1'); }, unit: 'W', group: 'power' },
  pv1_voltage: { get label() { return t('PV1 voltage'); }, get color() { return historyColor('#337eb9'); }, unit: 'V', group: 'voltage' },
  pv2_voltage: { get label() { return t('PV2 voltage'); }, get color() { return historyColor('#c27019'); }, unit: 'V', group: 'voltage' },
  pv1_current: { get label() { return t('PV1 current'); }, get color() { return historyColor('#b56610'); }, unit: 'A', group: 'current' },
  pv2_current: { get label() { return t('PV2 current'); }, get color() { return historyColor('#365dc1'); }, unit: 'A', group: 'current' },
  grid: { get label() { return t('Grid import'); }, get color() { return historyColor('#8861ba'); }, unit: 'W', group: 'power' },
  grid_house: { get label() { return t('Grid → House'); }, get color() { return historyColor('#24678a'); }, unit: 'W', group: 'power', gridDestination: true },
  grid_battery: { get label() { return t('Grid → Battery'); }, get color() { return historyColor('#aa4e91'); }, unit: 'W', group: 'power', gridDestination: true },
  load: { get label() { return t('House'); }, get color() { return historyColor('#168b8a'); }, unit: 'W', group: 'power' },
  battery: { get label() { return t('Battery power'); }, get color() { return historyColor('#d65c66'); }, unit: 'W', group: 'power' },
  soc: { get label() { return t('Battery %'); }, get color() { return historyColor('#80a57c'); }, unit: '%', group: 'soc' },
  pv_voltage: { get label() { return t('PV voltage (legacy)'); }, get color() { return historyColor('#337eb9'); }, unit: 'V', group: 'voltage', legacy: true },
  grid_voltage: { get label() { return t('Grid voltage'); }, get color() { return historyColor('#aa4e91'); }, unit: 'V', group: 'voltage' },
  battery_voltage: { get label() { return t('Battery voltage'); }, get color() { return historyColor('#577d50'); }, unit: 'V', group: 'voltage' },
  pv_current: { get label() { return t('Solar current'); }, get color() { return historyColor('#c39232'); }, unit: 'A', group: 'current', legacy: true },
  battery_current: { get label() { return t('Battery current (avg.)'); }, get color() { return historyColor('#d65c66'); }, unit: 'A', group: 'current' },
  load_current: { get label() { return t('House current'); }, get color() { return historyColor('#168b8a'); }, unit: 'A', group: 'current' },
};
const historyDarkPalette = {
  '#c39232': '#e9b65d', '#b56610': '#f4a65a', '#365dc1': '#91adff',
  '#337eb9': '#79baff', '#c27019': '#f3ad65', '#8861ba': '#b893ed',
  '#24678a': '#81cce8',
  '#168b8a': '#5fd4bb', '#d65c66': '#ff939d', '#80a57c': '#a3ce95',
  '#577d50': '#a3ce95',
  '#aa4e91': '#e49ccb', '#596cb0': '#a5b6ed', '#869b98': '#a9beb4',
  '#adb8b4': '#8fa69d', '#c3ccc8': '#718b80', '#60776c': '#9cb4a8',
  '#284e43': '#80d4b3',
};
// Start with the everyday readings; every other metric remains selectable.
const selected = new Set(['load', 'pv', 'grid', 'battery', 'soc']);
const timezone = 'Europe/Athens';
const dateInput = document.querySelector('#history-date');
const dateDisplay = document.querySelector('#date-display');
const statusElement = document.querySelector('#history-status');
const dateFormat = new Intl.DateTimeFormat('en-GB', { timeZone: timezone, day: '2-digit', month: '2-digit', year: 'numeric' });
const timeFormat = new Intl.DateTimeFormat('en-GB', { timeZone: timezone, hour: '2-digit', minute: '2-digit' });
const refreshButton = document.querySelector('#refresh-history');
const refreshCooldown = 5 * 60 * 1000;
let nextRefreshAt = 0;
let retryAt = 0;
let rangeRequest;
let indexPromise;
let allTimeSummary = null;
let summaryUnavailable = false;
const summaryLabels = { pv: 'Solar generated', grid: 'Grid consumed', grid_house: 'Grid → House', grid_battery: 'Grid → Battery',
  load: 'House usage', battery: 'Battery supplied', battery_charged: 'Battery charged', solar_to_house: 'Solar to house' };
const summaryMetricKeys = { solar_to_house: 'pv', battery_charged: 'soc' };
const historyData = createHistoryDataCache();
const historyHighlights = createHistoryHighlights();
let aggregationCache = { rows: null, from: null, to: null, steps: new Map() };
let summaryCache = null;
let rawRows = [];
let readingEvents = [];
let modeRows = [];
let modeRecordedFrom = null;
let showMode = true;
let activeChartView = 'power';
let modeSelectedTime = null;
let snapshotTime = 0;
let snapshotObservedAt = 0;
let zoom = null;
let inspectedTime = null;
let period = 'day';
let points = [];
let range;
let requestId = 0;
let loading = false;
let hasError = false;
let linkedContext = parseHistoryLink(location.search);
const historyCalendar = new window.HistoryCalendar({
  trigger: document.querySelector('#open-calendar'),
  dialog: document.querySelector('#history-calendar'),
  input: dateInput, t, locale: () => window.energyI18n.locale, today,
  onSelect: day => { dateInput.value = day; load(); },
});
const customRange = createCustomRange();
const peaksToggle = document.querySelector('#show-peaks');
try { peaksToggle.checked = localStorage.getItem('homeenergy-show-peaks') !== 'false'; } catch {}

// Stable tie handling: retain the earliest interval with an equal value.
function findPeaks(rows, key) {
  let min = null, max = null;
  for (const point of rows) {
    const value = point.values[key];
    if (!Number.isFinite(value)) continue;
    if (!min || value < min.values[key]) min = point;
    if (!max || value > max.values[key]) max = point;
  }
  return min ? { min, max } : null;
}

function historyColor(lightColor) {
  if (document.documentElement.dataset.theme !== 'dark') return lightColor;
  // SVG attributes and inline series colours cannot inherit the surface theme.
  return historyDarkPalette[lightColor] || lightColor;
}

function seriesLegend(keys) {
  const legend = document.createElement('p');
  legend.className = 'series-key';
  for (const key of keys) {
    const label = document.createElement('span');
    label.className = key;
    label.style.setProperty('--series-color', metrics[key].color);
    label.textContent = metrics[key].label;
    legend.append(label);
  }
  return legend;
}

function renderPeaks(card, area, svg, keys, x, y, width, inspect) {
  if (!peaksToggle.checked || loading || hasError) return;
  let highlightTimer;
  function selectPeak(point, key) {
    inspect(point.t);
    clearTimeout(highlightTimer);
    const series = [...svg.querySelectorAll('[data-series]')];
    for (const line of series) line.style.opacity = line.dataset.series === key ? '1' : '.18';
    // Raise the selected series so coincident lines cannot cover it.
    const chosen = series.find(line => line.dataset.series === key);
    if (chosen) svg.insertBefore(chosen, svg.querySelector('.cursor'));
    highlightTimer = setTimeout(() => {
      for (const line of series) { line.style.opacity = ''; svg.insertBefore(line, svg.querySelector('.cursor')); }
    }, 2500);
  }
  const summary = document.createElement('div');
  summary.className = 'peak-summary';
  const note = document.createElement('p');
  note.textContent = t('Peaks of displayed averages · visible range');
  summary.append(note);
  for (const key of keys) {
    const peaks = findPeaks(points, key);
    if (!peaks) continue;
    const row = document.createElement('div');
    row.className = 'peak-row';
    row.style.setProperty('--peak-color', metrics[key].color);
    const name = document.createElement('strong');
    name.textContent = metrics[key].label;
    row.append(name);
    for (const [kind, point] of Object.entries(peaks)) {
      const label = `${kind === 'max' ? '↑' : '↓'} ${t(kind === 'max' ? 'Max' : 'Min')} ${display(point.values[key], key)}`;
      const timestamp = `${dateFormat.format(point.t * 1000)} · ${timeFormat.format(point.t * 1000)}`;
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = label;
      button.title = timestamp;
      button.setAttribute('aria-label', `${metrics[key].label}: ${label} · ${timestamp}`);
      button.addEventListener('click', () => selectPeak(point, key));
      row.append(button);
      // Multi-series charts use the summary, avoiding ambiguous overlapping dots.
      if (keys.length !== 1 || (kind === 'max' && peaks.min.t === peaks.max.t)) continue;
      const position = { x: x(point.t), y: y(point.values[key]) };
      const marker = svgElement('g', { 'data-peak-time': point.t, class: 'peak-marker' });
      marker.append(svgElement('title', {}, `${metrics[key].label}: ${label} · ${timestamp}`));
      marker.append(svgElement('circle', { cx: position.x, cy: position.y, r: 10, fill: 'transparent' }));
      marker.append(svgElement('circle', { cx: position.x, cy: position.y, r: 4, class: 'peak-dot', fill: metrics[key].color, stroke: 'white', 'stroke-width': 2 }));
      marker.addEventListener('click', () => selectPeak(point, key));
      svg.append(marker);
      if (keys.length === 1) {
        const badge = button.cloneNode(true);
        badge.tabIndex = -1; // The same action is keyboard-accessible in the peak summary.
        badge.className = `peak-label peak-${kind}`;
        badge.style.setProperty('--peak-color', metrics[key].color);
        badge.style.left = `clamp(70px, ${position.x / width * 100}%, calc(100% - 70px))`;
        badge.style.top = `${position.y / 240 * 100}%`;
        badge.dataset.peakTime = point.t;
        badge.addEventListener('click', () => selectPeak(point, key));
        area.append(badge);
      }
    }
    summary.append(row);
  }
  if (summary.children.length > 1) card.append(summary);
}

function today() {
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(new Date());
  const part = name => parts.find(p => p.type === name).value;
  return `${part('year')}-${part('month')}-${part('day')}`;
}
function shift(day, count) {
  const date = new Date(day + 'T12:00:00Z');
  date.setUTCDate(date.getUTCDate() + count);
  return date.toISOString().slice(0, 10);
}
function midnight(day) {
  const utc = new Date(day + 'T00:00:00Z');
  const offset = new Intl.DateTimeFormat('en', { timeZone: timezone, timeZoneName: 'shortOffset' }).formatToParts(utc).find(p => p.type === 'timeZoneName').value;
  const parts = /^GMT([+-])(\d{1,2})(?::(\d{2}))?(?::(\d{2}))?$/.exec(offset);
  const seconds = parts ? (Number(parts[2]) * 3600 + Number(parts[3] || 0) * 60 + Number(parts[4] || 0)) * (parts[1] === '-' ? -1 : 1) : 0;
  return utc.getTime() / 1000 - seconds;
}
function parseHistoryLink(search, now = Date.now() / 1000) {
  const params = new URLSearchParams(search);
  const allowed = new Set(['pv', 'grid', 'load', 'battery', 'soc', 'mode']);
  if (!['from', 'to', 'metric'].every(key => params.getAll(key).length === 1)) return null;
  if (!/^\d{1,10}$/.test(params.get('from')) || !/^\d{1,10}$/.test(params.get('to'))) return null;
  const from = Number(params.get('from')), to = Number(params.get('to')), metric = params.get('metric');
  if (!allowed.has(metric) || from < 946684800 || to > 4102444800 || from >= to || from >= now || to - from > 31 * 86400) return null;
  return { from, to: Math.min(to, Math.floor(now)), metric };
}
function athensDay(seconds) {
  const values = Object.fromEntries(new Intl.DateTimeFormat('en-GB', { timeZone: timezone,
    year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(seconds * 1000).map(part => [part.type, part.value]));
  return `${values.year}-${values.month}-${values.day}`;
}
function getRange() {
  if (linkedContext) {
    const { from, to } = linkedContext;
    return { start: athensDay(from), end: shift(athensDay(to - 1), 1), from, to,
      step: to - from <= 2 * 86400 ? 60 : to - from <= 10 * 86400 ? 900 : 3600 };
  }
  if (period === 'custom') return window.HistoryCustomRange.bounds(customRange.applied, midnight);
  let start = dateInput.value;
  let end = shift(start, 1);
  if (period === 'week') {
    const weekday = new Date(start + 'T12:00:00Z').getUTCDay();
    start = shift(start, -((weekday + 6) % 7));
    end = shift(start, 7);
  } else if (period === 'month') {
    start = start.slice(0, 7) + '-01';
    const next = new Date(start + 'T12:00:00Z');
    next.setUTCMonth(next.getUTCMonth() + 1);
    end = next.toISOString().slice(0, 10);
  }
  return { start, end, from: midnight(start), to: midnight(end), step: period === 'day' ? 60 : period === 'week' ? 900 : 3600 };
}
function aggregate(rows, step) {
  const buckets = new Map();
  for (const row of rows) {
    if (!Number.isFinite(row.t) || row.t < range.from || row.t >= range.to) continue;
    const t = Math.floor(row.t / step) * step;
    const bucket = buckets.get(t) || { t, sums: {}, counts: {} };
    for (const key of Object.keys(metrics)) {
      const value = row.values?.[key];
      const count = row.counts?.[key];
      if (!Number.isFinite(value) || !Number.isFinite(count) || count <= 0) continue;
      bucket.sums[key] = (bucket.sums[key] || 0) + value * count;
      bucket.counts[key] = (bucket.counts[key] || 0) + count;
    }
    buckets.set(t, bucket);
  }
  return [...buckets.values()].sort((a, b) => a.t - b.t).map(b => ({ t: b.t, values: Object.fromEntries(Object.keys(b.sums).map(k => [k, b.sums[k] / b.counts[k]])) }));
}
async function json(url) {
  const response = await fetch(url, { cache: 'no-store', signal: AbortSignal.timeout(10000) });
  if (!response.ok) throw new Error('History unavailable');
  return response.json();
}
// Annotations only. Neither averages nor totals are derived from these events.
function createHistoryHighlights() {
  const jumpThreshold = 10;
  const messages = {
    en: {
      jump: 'Charge jumps', gap: 'Monitoring gaps', missing: 'Battery % missing',
      mismatch: 'Charging mismatch', next: 'Inspect next interval',
      jumpInfo: 'The reported charge changed by at least {n} percentage points in one minute.',
      gapInfo: 'No measurements were recorded during this interval.',
      missingInfo: 'Other readings continued while the battery percentage was unavailable.',
      mismatchInfo: 'The recorded charging readings disagree.',
    },
    el: {
      jump: 'Απότομες μεταβολές', gap: 'Κενά καταγραφής', missing: 'Χωρίς ένδειξη φόρτισης',
      mismatch: 'Ασυμφωνία φόρτισης', next: 'Προβολή επόμενου διαστήματος',
      jumpInfo: 'Το ποσοστό φόρτισης που καταγράφηκε άλλαξε κατά τουλάχιστον {n} ποσοστιαίες μονάδες σε ένα λεπτό.',
      gapInfo: 'Δεν καταγράφηκαν μετρήσεις σε αυτό το διάστημα.',
      missingInfo: 'Οι υπόλοιπες μετρήσεις συνεχίστηκαν χωρίς ένδειξη του ποσοστού φόρτισης.',
      mismatchInfo: 'Οι καταγεγραμμένες μετρήσεις φόρτισης διαφέρουν μεταξύ τους.',
    },
    ru: {
      jump: 'Скачки заряда', gap: 'Перерывы в записи', missing: 'Нет данных о заряде',
      mismatch: 'Расхождение показаний', next: 'Показать следующий интервал',
      jumpInfo: 'За минуту показание заряда изменилось как минимум на {n} процентных пунктов.',
      gapInfo: 'В этот период показания не записывались.',
      missingInfo: 'Процент заряда был недоступен, остальные показания продолжали записываться.',
      mismatchInfo: 'Записанные показания зарядки расходятся.',
    },
  };

  function valid(row, key) {
    return Number.isFinite(row.values?.[key]) && Number.isFinite(row.counts?.[key]) && row.counts[key] > 0;
  }

  // Scan once per snapshot, before display averaging. A missing minute is not
  // a zero. Do not compare two charge readings on opposite sides of a gap.
  function scan(rows, range, cutoff, hasEarlierDay) {
    const start = Math.ceil(range.from / 60) * 60;
    const end = Math.floor(Math.min(range.to, cutoff) / 60) * 60;
    if (!(end > start)) return [];
    const events = [];
    const tails = {};
    function add(kind, from, to) {
      if (from >= to) return;
      if (tails[kind]?.to === from) tails[kind].to = to;
      else {
        tails[kind] = { kind, from, to };
        events.push(tails[kind]);
      }
    }
    let next = hasEarlierDay ? start : null;
    let previous = null;
    // Day files are ordinarily in chronological order. Keep the source intact.
    if (rows.some((row, i) => i && row.t < rows[i - 1].t)) rows = [...rows].sort((a, b) => a.t - b.t);
    for (const row of rows) {
      const t = row.t;
      if (!Number.isFinite(t) || t < start || t >= end || (next !== null && t < next)) continue;
      const charge = valid(row, 'soc') ? row.values.soc : null;
      if (charge === null && !Object.keys(row.values || {}).some(key => valid(row, key))) continue;
      if (next !== null) add('gap', next, t);
      if (charge === null) add('missing', t, t + 60);
      else if (t === next && previous !== null && Math.abs(charge - previous) >= jumpThreshold) {
        events.push({ kind: 'jump', from: t, to: t + 60, before: previous, after: charge });
      }
      if (valid(row, 'charging_discrepancy_w') && Number.isInteger(row.counts.charging_discrepancy_w)
          && row.values.charging_discrepancy_w > 0) {
        add('mismatch', t, t + 60);
      }
      previous = charge;
      next = t + 60;
    }
    if (next !== null) add('gap', next, end);
    return events;
  }

  function visible(events, group, keys, view) {
    const kinds = new Set(['gap']);
    if (group === 'soc') { kinds.add('jump'); kinds.add('missing'); }
    if (group === 'power' && keys.some(key => ['battery', 'grid', 'grid_battery', 'pv'].includes(key))) kinds.add('mismatch');
    return events.filter(e => kinds.has(e.kind) && e.from < view.to && e.to > view.from)
      .map(e => ({ ...e, from: Math.max(e.from, view.from), to: Math.min(e.to, view.to) }));
  }

  function duration(seconds) {
    const minutes = Math.round(seconds / 60);
    const unit = (value, name) => new Intl.NumberFormat(window.energyI18n.locale, {
      style: 'unit', unit: name, unitDisplay: 'short',
    }).format(value);
    return [minutes >= 60 && unit(Math.floor(minutes / 60), 'hour'),
      minutes % 60 && unit(minutes % 60, 'minute')].filter(Boolean).join(' ');
  }

  function mount({ events, group, keys, view, step, card, area, svg, tip, x, y, top, bottom,
    svgElement, display, timeFormat, dateFormat, inspect }) {
    const items = visible(events, group, keys, view);
    if (!items.length) return null;
    const copy = messages[document.documentElement.lang] || messages.en;
    const legend = document.createElement('div');
    legend.className = 'history-highlights';
    card.insertBefore(legend, area);
    const bands = svgElement('g', { 'aria-hidden': 'true' });
    svg.insertBefore(bands, svg.querySelector('[data-series]'));
    const marks = svgElement('g', { 'aria-hidden': 'true' });
    svg.append(marks);
    const buttons = new Map();
    let current = null;

    for (const kind of ['jump', 'mismatch', 'gap', 'missing']) {
      const list = items.filter(e => e.kind === kind);
      if (!list.length) continue;
      const spike = kind === 'jump' || kind === 'mismatch';
      const patternId = 'stripe-' + group + '-' + kind;
      if (!spike) {
        const pattern = svgElement('pattern', { id: patternId, width: 7, height: 7,
          patternUnits: 'userSpaceOnUse', patternTransform: kind === 'gap' ? 'rotate(35)' : 'rotate(-35)' });
        pattern.append(svgElement('rect', { width: 7, height: 7, fill: 'currentColor', opacity: .10 }),
          svgElement('path', { d: 'M 0 0 V 7', stroke: 'currentColor', 'stroke-width': 2, opacity: .45 }));
        pattern.dataset.highlight = kind;
        bands.append(pattern);
      }
      let lastX = -Infinity;
      const drawnHeights = new Set();
      for (const e of list) {
        const px = x(e.from);
        const w = x(e.to) - px;
        const cy = kind === 'jump' && step === 60 ? y(e.after) : top + 8;
        // Keep both ends of a short spike even at month zoom. Only combine
        // symbols at the same height. The buttons still visit every event.
        const nearby = w < 2 && px - lastX < 2;
        if (!nearby) {
          lastX = px;
          drawnHeights.clear();
        }
        const band = Math.round(cy / 12);
        if (drawnHeights.has(band)) continue;
        drawnHeights.add(band);
        const mark = svgElement('g', { 'data-highlight': kind });
        if (spike) {
          if (!nearby) mark.append(svgElement('path', { d: 'M ' + px + ' ' + top + ' V ' + bottom, class: 'jump-guide' }));
          mark.append(svgElement('path', { d: 'M 0 -7 L 7 0 0 7 -7 0 Z', transform: 'translate(' + px + ' ' + cy + ')', class: 'jump-diamond' }),
            svgElement('circle', { cx: px, cy, r: 10, fill: 'transparent' }));
          marks.append(mark);
        } else {
          mark.append(svgElement('rect', { x: px, width: Math.max(w, 2), y: top, height: bottom - top,
            fill: 'url(#' + patternId + ')', class: 'gap-band' }));
          bands.append(mark);
        }
        if (spike || w < 3) mark.dataset.eventTime = e.from;
      }

      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.highlight = kind;
      button.dataset.historyFocus = 'highlight-' + kind;
      button.setAttribute('aria-controls', tip.id);
      const value = document.createElement('b');
      value.textContent = spike ? String(list.length) : duration(list.reduce((sum, e) => sum + e.to - e.from, 0));
      button.title = copy.next;
      button.setAttribute('aria-label', [copy[kind], value.textContent, copy.next].join(' · '));
      button.append(copy[kind], value);
      button.addEventListener('click', () => inspect(list[(list.indexOf(current) + 1) % list.length].from));
      legend.append(button);
      buttons.set(kind, button);
    }

    function describe(timestamp, bucket) {
      // The selected average may cover multiple events. Prefer the actual
      // pointer minute or selected marker over the first event in the bucket.
      const e = items.find(event => event.from <= timestamp && timestamp < event.to)
        || items.find(event => event.from < bucket + step && event.to > bucket);
      if (current !== e) {
        current = e;
        for (const [kind, button] of buttons) button.classList.toggle('is-inspected', kind === e?.kind);
      }
      if (!e) return;
      const line = document.createElement('div');
      line.className = 'highlight-detail';
      line.dataset.highlight = e.kind;
      const label = document.createElement('b');
      const jump = e.kind === 'jump';
      const start = jump ? e.from - 60 : e.from;
      const end = jump ? e.from : e.to;
      const date = t => dateFormat.format(t * 1000).slice(0, 5);
      const time = t => (date(start) !== date(end) ? date(t) + ' ' : '') + timeFormat.format(t * 1000);
      const detail = jump ? display(e.before, 'soc') + ' → ' + display(e.after, 'soc') : duration(end - start);
      label.textContent = time(start) + '–' + time(end) + ' · ' + detail;
      line.append(label, copy[e.kind + 'Info'].replace('{n}', jumpThreshold));
      tip.append(line);
    }
    return {
      describe,
      target(event) {
        const marker = event.target.closest('[data-event-time]');
        return marker ? Number(marker.dataset.eventTime) : undefined;
      },
    };
  }
  return { scan, visible, mount };
}

function createHistoryDataCache() {
  if (window.HistoryDataCache) return new window.HistoryDataCache();
  // Older open HTML may request the updated script during deployment without
  // the new helper. Persistence is optional; ordinary network loading still works.
  return { get: day => json(`/history/${day}.json`), invalidate() {} };
}
function createCustomRange() {
  const form = document.querySelector('#history-custom-range');
  // An older open HTML page may fetch the updated script during a release.
  // Its existing date controls must work without the new form/helper script.
  if (!form) return { opened: false, hide() {}, closeCalendars() {}, setAvailability() {} };
  return new window.HistoryCustomRange({ form, today,
    onApply: () => { period = 'custom'; load(); } });
}
async function load({ refresh = false, keepContext = false } = {}) {
  const id = ++requestId;
  if (!refresh && !keepContext && linkedContext) {
    linkedContext = null;
    const url = new URL(location.href);
    for (const key of ['from', 'to', 'metric']) url.searchParams.delete(key);
    if (url.hash === '#history-context') url.hash = '';
    history.replaceState(null, '', url);
  }
  updateRangeNavigation();
  rangeRequest?.abort();
  const controller = new AbortController();
  rangeRequest = controller;
  historyCalendar.close();
  customRange.closeCalendars();
  if (refresh) {
    indexPromise = undefined;
    historyData.invalidate();
    historyCalendar.setAvailability(null, 'loading');
    customRange.setAvailability(null, 'loading');
  }
  let indexReady = false;
  const previousRange = range;
  range = getRange();
  dateDisplay.value = dateInput.value.split('-').reverse().join('/');
  dateDisplay.setCustomValidity('');
  if (previousRange?.from !== range.from || previousRange?.to !== range.to || previousRange?.step !== range.step) {
    zoom = null;
    rawRows = [];
    readingEvents = [];
    modeRows = [];
    inspectedTime = null;
  }
  const current = range;
  document.querySelector('#next').disabled = current.end > today();
  statusElement.textContent = t('Loading history…');
  loading = true;
  hasError = false;
  summaryUnavailable = false;
  if (period === 'all') allTimeSummary = null;
  updateRefreshButton();
  if (!rawRows.length || period === 'all') render();
  try {
    indexPromise ??= json('/history/index.json').then(data => ({ data, observedAt: Date.now() / 1000 }))
      .catch(error => { indexPromise = undefined; throw error; });
    const { data: index, observedAt } = await indexPromise;
    if (id !== requestId) return;
    if (!Array.isArray(index.days)) throw new Error('Invalid history');
    historyCalendar.setAvailability(index.days);
    customRange.setAvailability(index.days);
    indexReady = true;
    if (period === 'all') {
      summaryUnavailable = !index.energy_summary;
      allTimeSummary = validateEnergySummary(index.energy_summary, index.updated_at);
      snapshotTime = index.updated_at;
      snapshotObservedAt = observedAt;
      loading = false;
      if (refresh || !nextRefreshAt) nextRefreshAt = Date.now() + refreshCooldown;
      render();
      return;
    }
    const days = [...historyCalendar.recordedDays].filter(d => d >= current.start && d < current.end);
    const files = await Promise.all(days.map(day => historyData.get(day, { signal: controller.signal })));
    if (id !== requestId) return;
    if (files.some(file => !Array.isArray(file.points))) throw new Error('Invalid history');
    rawRows = files.flatMap(file => file.points);
    modeRows = files.flatMap(file => Array.isArray(file.modes) ? file.modes : []);
    modeRecordedFrom = Number.isFinite(index.mode_recorded_from) ? index.mode_recorded_from : null;
    snapshotTime = Number.isFinite(index.updated_at) ? index.updated_at : Date.now() / 1000;
    snapshotObservedAt = observedAt;
    readingEvents = historyHighlights.scan(rawRows, current, Math.min(snapshotTime, observedAt),
      index.days.some(day => day < current.start));
    loading = false;
    if (refresh || !nextRefreshAt) nextRefreshAt = Date.now() + refreshCooldown;
    render();
  } catch {
    if (id !== requestId) return;
    controller.abort();
    if (!indexReady) {
      historyCalendar.setAvailability(null, 'error');
      customRange.setAvailability(null, 'error');
    }
    loading = false;
    hasError = true;
    retryAt = Date.now() + 5000;
    statusElement.textContent = t('History is unavailable. Please try again shortly.');
    render();
  } finally {
    if (id === requestId) updateRefreshButton();
  }
}
function refreshWait(now = Date.now()) {
  return Math.max(0, Math.ceil(((hasError ? retryAt : nextRefreshAt) - now) / 1000));
}
function updateRefreshButton() {
  const seconds = refreshWait();
  refreshButton.disabled = loading || seconds > 0;
  const time = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  refreshButton.textContent = loading ? t('Refreshing…') : seconds ? t(hasError ? 'Retry in {time}' : 'Refresh available in {time}', { time }) : t(hasError ? 'Try again' : 'Refresh');
  const updated = document.querySelector('#history-updated');
  if (updated) updated.textContent = hasError ? t('History unavailable.') : snapshotObservedAt
    ? t('Snapshot loaded {time} · manual refresh', { time: timeFormat.format(snapshotObservedAt * 1000) }) : '';
}
function svgElement(name, attributes = {}, text) {
  const element = document.createElementNS('http://www.w3.org/2000/svg', name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  if (text !== undefined) element.textContent = text;
  return element;
}
function display(value, key) {
  if (!Number.isFinite(value)) return t('No report');
  const kilo = metrics[key].unit === 'W' && Math.abs(value) >= 1000;
  return `${new Intl.NumberFormat(window.energyI18n.locale, { maximumFractionDigits: kilo ? 2 : 1 }).format(kilo ? value / 1000 : value)} ${kilo ? 'kW' : metrics[key].unit}`;
}
// Rounded, outward-facing bounds with zero on an actual labelled tick.
function chartScale(minimum, maximum) {
  const low = Math.min(0, minimum), high = Math.max(0, maximum);
  const extent = high - low || 1;
  const paddedLow = low < 0 ? low - extent * .05 : 0;
  const paddedHigh = high > 0 ? high + extent * .05 : low < 0 ? 0 : 1;
  const roughStep = (paddedHigh - paddedLow) / 5;
  const magnitude = 10 ** Math.floor(Math.log10(roughStep));
  const step = [1, 2, 2.5, 5, 10].find(n => n * magnitude >= roughStep) * magnitude;
  const first = Math.floor(paddedLow / step), last = Math.ceil(paddedHigh / step);
  const ticks = Array.from({ length: last - first + 1 }, (_, i) => Number(((first + i) * step).toPrecision(12)));
  return { low: ticks[0], high: ticks[ticks.length - 1], ticks };
}
function aggregatedRows(step) {
  if (aggregationCache.rows !== rawRows || aggregationCache.from !== range.from || aggregationCache.to !== range.to) {
    aggregationCache = { rows: rawRows, from: range.from, to: range.to, steps: new Map() };
  }
  if (!aggregationCache.steps.has(step)) aggregationCache.steps.set(step, aggregate(rawRows, step));
  return aggregationCache.steps.get(step);
}
function periodSummary() {
  if (!summaryCache || summaryCache.rows !== rawRows || summaryCache.from !== range.from
      || summaryCache.to !== range.to || summaryCache.cutoff !== snapshotTime) {
    summaryCache = { rows: rawRows, from: range.from, to: range.to, cutoff: snapshotTime,
      totals: energyTotals(rawRows, range.from, range.to, snapshotTime),
      chargingDiscrepancy: chargingDiscrepancySummary(rawRows, range.from, range.to, snapshotTime) };
  }
  return summaryCache;
}
function chargingDiscrepancySummary(rows, from, to, cutoff) {
  let peak = null;
  const flagged = new Set();
  for (const row of rows) {
    const watts = row.values?.charging_discrepancy_w;
    const observations = row.counts?.charging_discrepancy_w;
    if (!Number.isFinite(watts) || watts <= 0 || !Number.isInteger(observations) || observations < 1) continue;
    if (!Number.isFinite(row.t) || row.t < from || row.t >= to || row.t > cutoff) continue;
    flagged.add(row.t);
    if (!peak || watts > peak.watts || (watts === peak.watts && row.t < peak.t)) peak = { watts, t: row.t };
  }
  return peak && { minutes: flagged.size, ...peak };
}
// Dense series already have a path through every sample. Keep a dot for sparse
// views and isolated readings, which an SVG move command alone cannot show.
function needsSampleMarker(rows, index, key, step) {
  if (rows.length < 10) return true;
  const linked = neighbour => neighbour && Number.isFinite(neighbour.values[key])
    && Math.abs(neighbour.t - rows[index].t) <= step;
  return !linked(rows[index - 1]) && !linked(rows[index + 1]);
}
function render() {
  const active = document.activeElement;
  const cardId = active?.closest?.('.chart-card')?.id;
  const focusKey = active?.dataset?.historyFocus;
  renderHistoryContext();
  renderView();
  if (cardId && !active.isConnected) {
    const card = document.getElementById(cardId);
    const replacement = [...(card?.querySelectorAll('[data-history-focus]') || [])]
      .find(node => node.dataset.historyFocus === focusKey && !node.disabled);
    (replacement || card?.querySelector('.chart-area, h2'))?.focus({ preventScroll: true });
  }
}
function renderHistoryContext() {
  const section = document.querySelector('#history-context');
  section.hidden = !linkedContext;
  section.replaceChildren();
  if (!linkedContext) return;
  section.setAttribute('aria-label', t('Report window'));
  const label = document.createElement('strong');
  label.textContent = `${t('Report window')} · ${linkedContext.metric === 'mode' ? t('House supply') : metrics[linkedContext.metric].label}`;
  const times = document.createElement('p');
  const stamp = value => `${dateFormat.format(value * 1000)} · ${timeFormat.format(value * 1000)}`;
  times.textContent = `${stamp(linkedContext.from)} – ${stamp(linkedContext.to)} · ${t('Athens time')}`;
  const hint = document.createElement('p'); hint.textContent = t('Showing the report interval. Date controls return to normal browsing.');
  section.append(label, times, hint);
}
function renderView() {
  const allTime = period === 'all';
  document.body.classList.toggle('all-time-view', allTime);
  document.querySelectorAll('.history-view-controls, .chart-settings, .chart-options, #chart-jumps, #fit-history, #charts').forEach(element => { element.hidden = allTime; });
  updateRangeNavigation();
  document.querySelector('#monthly-breakdown').hidden = !allTime;
  if (allTime) { renderAllTime(); return; }
  renderChartViews();
  document.querySelector('#range-label').textContent = `${dateFormat.format(range.from * 1000)} – ${dateFormat.format((range.to - 1) * 1000)} · ${t('Athens time')}`;
  peaksToggle.nextElementSibling.textContent = t('Show peaks');
  document.querySelector('#fit-history').disabled = loading || hasError || !recordedRange(rawRows, modeRows, range, snapshotTime);
  renderSummary();
  const scrollPosition = window.scrollY;
  const requestedView = zoom || range;
  const requestedSpan = requestedView.to - requestedView.from;
  const averaging = document.querySelector('#averaging').value;
  const automaticStep = zoom ? requestedSpan <= 2 * 86400 ? 60 : requestedSpan <= 10 * 86400 ? 900 : 3600 : range.step;
  const step = averaging === 'auto' ? automaticStep : Number(averaging);
  // Align the visible range to complete averaging intervals, including after zoom.
  const view = { from: Math.max(range.from, Math.floor(requestedView.from / step) * step), to: Math.min(range.to, Math.ceil(requestedView.to / step) * step) };
  const span = view.to - view.from;
  points = aggregatedRows(step).filter(p => p.t >= view.from && p.t < view.to);
  if (loading) statusElement.textContent = t('Loading history…');
  else if (hasError) statusElement.textContent = t('History is unavailable. Please try again shortly.');
  else statusElement.textContent = points.length ? step === 21600 ? window.HistoryCustomRange.t('6-hour averages') : step === 3600 ? t('Hourly averages') : step === 60 ? t('1-minute averages') : t('{n}-minute averages', { n: step / 60 }) : t('No readings for this period.');
  const container = document.querySelector('#charts');
  container.replaceChildren();
  const jumps = document.querySelector('#chart-jumps');
  jumps.replaceChildren();
  for (const [group, title] of Object.entries({ supply: 'House supply', power: 'Power', soc: 'Battery charge', voltage: 'Voltage', current: 'Current' })) {
    if (group === 'supply' ? !showMode : ![...selected].some(key => metrics[key].group === group)) continue;
    const link = document.createElement('a'); link.href = `#chart-${group}`; link.textContent = t(title); jumps.append(link);
  }
  const inspectors = [];
  const byTime = new Map(points.map(p => [p.t, p]));
  function inspectTogether(timestamp, group) {
    // Keep the exact minute of an event even when inspecting an hourly average.
    inspectedTime = Math.max(view.from, Math.min(view.to - 1, timestamp));
    for (const update of inspectors) update(inspectedTime);
    if (group) {
      const announcement = document.querySelector('#history-inspection');
      if (announcement) announcement.textContent = document.querySelector(`#chart-${group} .chart-tip`)?.textContent || '';
    }
  }
  if (!selected.size && !showMode) {
    container.textContent = t('Select one or more statistics to display their graphs.');
    return;
  }
  for (const [group, title] of Object.entries({ power: 'Power', soc: 'Battery charge', voltage: 'Voltage', current: 'Current' })) {
    if (activeChartView !== 'all' && activeChartView !== group) continue;
    const keys = [...selected].filter(key => metrics[key].group === group);
    if (!keys.length) continue;
    const card = document.createElement('article');
    card.className = 'chart-card';
    card.id = `chart-${group}`;
    const heading = document.createElement('h2');
    heading.textContent = t(title);
    heading.tabIndex = -1;
    const cardHeader = document.createElement('div');
    cardHeader.className = 'chart-header';
    cardHeader.append(heading);
    const reset = document.createElement('button');
    reset.textContent = t('Reset zoom');
    reset.className = 'reset-zoom';
    reset.dataset.historyFocus = 'reset';
    reset.disabled = !zoom;
    reset.addEventListener('click', () => { zoom = null; render(); });
    cardHeader.append(reset);
    card.append(cardHeader, seriesLegend(keys));
    if (keys.includes('battery') || keys.includes('battery_current')) {
      const direction = document.createElement('p'); direction.className = 'battery-direction';
      direction.textContent = t('Battery: + charging · − discharging'); card.append(direction);
    }
    const area = document.createElement('div');
    area.className = 'chart-area';
    area.tabIndex = 0;
    area.dataset.historyFocus = 'plot';
    area.setAttribute('role', 'group');
    area.setAttribute('aria-label', t('{title} chart. Use left and right arrows to inspect values.', { title: t(title) }));
    const width = Math.max(300, Math.min(900, document.documentElement.clientWidth - 90));
    const height = 240, left = 48, right = width - 12, top = 12, bottom = 210;
    const svg = svgElement('svg', { viewBox: `0 0 ${width} ${height}`, preserveAspectRatio: 'none', role: 'img', 'aria-label': t('{title} over time', { title: t(title) }) });
    let low = 0, high = group === 'soc' ? 100 : 0;
    for (const p of points) for (const k of keys) if (Number.isFinite(p.values[k])) { low = Math.min(low, p.values[k]); high = Math.max(high, p.values[k]); }
    const scale = group === 'soc' ? { low: 0, high: 100, ticks: [0, 25, 50, 75, 100] } : chartScale(low, high);
    ({ low, high } = scale);
    const x = t => left + (t - view.from) / span * (right - left);
    const y = v => bottom - (v - low) / (high - low) * (bottom - top);
    const present = historyCutoffs(view, snapshotObservedAt, Date.now() / 1000).present;
    if (present < view.to) {
      svg.append(svgElement('rect', { x: x(present), y: top, width: right - x(present), height: bottom - top, class: 'chart-future' }));
      if (right - x(present) > 80) svg.append(svgElement('text', { x: (right + x(present)) / 2, y: (top + bottom) / 2, 'text-anchor': 'middle', class: 'axis-label' }, t(period === 'day' ? 'Later today' : 'Upcoming')));
    }
    for (const value of scale.ticks) {
      svg.append(svgElement('line', { x1: left, x2: right, y1: y(value), y2: y(value), class: 'chart-grid' }));
      const unitScale = group === 'power' && Math.max(high, Math.abs(low)) >= 1000 ? 1000 : 1;
      const label = new Intl.NumberFormat(window.energyI18n.locale, { maximumFractionDigits: 6 }).format(value / unitScale);
      svg.append(svgElement('text', { x: left - 7, y: y(value) + 4, 'text-anchor': 'end', class: 'axis-label' }, label));
    }
    const unit = group === 'soc' ? '%' : group === 'voltage' ? 'V' : group === 'current' ? 'A' : Math.max(high, Math.abs(low)) >= 1000 ? 'kW' : 'W';
    svg.append(svgElement('text', { x: 0, y: 10, class: 'axis-label' }, unit));
    if (low < 0) svg.append(svgElement('line', { x1: left, x2: right, y1: y(0), y2: y(0), class: 'chart-zero', stroke: '#a8b9af', 'stroke-dasharray': '4 4' }));
    for (let i = 0; i <= 4; i++) {
      const t = view.from + span * i / 4;
      const label = !linkedContext && !zoom && period === 'day' && i === 4 ? '24:00' : new Intl.DateTimeFormat('en-GB', span <= 86400 ? { timeZone: timezone, hour: '2-digit', minute: '2-digit' } : { timeZone: timezone, day: '2-digit', month: '2-digit' }).format(t * 1000);
      svg.append(svgElement('text', { x: x(t), y: 234, 'text-anchor': i === 0 ? 'start' : i === 4 ? 'end' : 'middle', class: 'axis-label' }, label));
    }
    // Paint the dashed destinations last so matching solid traces remain visible through the gaps.
    const drawOrder = [...keys.filter(key => !metrics[key].gridDestination), ...keys.filter(key => metrics[key].gridDestination)];
    for (const key of drawOrder) {
      const series = svgElement('g', { 'data-series': key });
      let path = '', previous = null;
      for (const [index, p] of points.entries()) {
        if (!Number.isFinite(p.values[key])) { previous = null; continue; }
        path += `${previous !== null && p.t - previous <= step ? 'L' : 'M'}${x(p.t)},${y(p.values[key])} `;
        if (needsSampleMarker(points, index, key, step)) {
          series.append(svgElement('circle', { cx: x(p.t), cy: y(p.values[key]), r: 2.5, fill: metrics[key].color }));
        }
        previous = p.t;
      }
      series.append(svgElement('path', { d: path, fill: 'none', stroke: metrics[key].color, 'stroke-width': 2, 'stroke-linejoin': 'round' }));
      svg.append(series);
    }
    const cursor = svgElement('line', { x1: left, x2: left, y1: top, y2: bottom, class: 'cursor', visibility: 'hidden' });
    svg.append(cursor);
    area.append(svg);
    const tip = document.createElement('div');
    tip.className = 'chart-tip';
    tip.id = `chart-${group}-tip`;
    area.setAttribute('aria-describedby', tip.id);
    tip.textContent = t(loading ? 'Loading…' : hasError ? 'History unavailable.' : points.length ? 'Hover or touch the chart to inspect an interval.' : 'No data collected in this period.');
    const inspectionMarkers = new Map(keys.map(key => {
      const marker = svgElement('circle', { r: 3, fill: metrics[key].color, class: 'inspection-dot', visibility: 'hidden', 'pointer-events': 'none' });
      svg.querySelector(`[data-series="${key}"]`).append(marker);
      return [key, marker];
    }));
    let active = points.length ? points[points.length - 1].t : view.from;
    function updateInspection(t) {
      active = Math.max(view.from, Math.min(view.to - step, Math.floor(t / step) * step));
      cursor.setAttribute('x1', x(active)); cursor.setAttribute('x2', x(active)); cursor.setAttribute('visibility', 'visible');
      tip.replaceChildren();
      const time = document.createElement('strong');
      time.textContent = `${dateFormat.format(active * 1000)} · ${timeFormat.format(active * 1000)} – ${timeFormat.format((active + step) * 1000)}`;
      tip.append(time);
      for (const key of keys) {
        const value = byTime.get(active)?.values[key];
        const marker = inspectionMarkers.get(key);
        marker.setAttribute('visibility', Number.isFinite(value) ? 'visible' : 'hidden');
        if (Number.isFinite(value)) { marker.setAttribute('cx', x(active)); marker.setAttribute('cy', y(value)); }
        const item = document.createElement('span'); item.className = 'tip-value'; item.style.setProperty('--series', metrics[key].color);
        item.textContent = `${metrics[key].label}: ${display(value, key)}`;
        tip.append(item);
      }
      highlights?.describe(t, active);
    }
    inspectors.push(updateInspection);
    const inspect = (timestamp, announce = false) => inspectTogether(timestamp, announce ? group : null);
    card.append(area, tip);
    const highlights = loading || hasError ? null : historyHighlights.mount({
      events: readingEvents, group, keys, view, step, card, area, svg, tip, x, y, top, bottom,
      svgElement, display, timeFormat, dateFormat, inspect: timestamp => inspect(timestamp, true),
    });
    const selection = svgElement('rect', { y: top, height: bottom - top, class: 'zoom-selection', visibility: 'hidden' });
    svg.append(selection);
    let drag = null;
    const pointerTime = event => {
      const rect = svg.getBoundingClientRect();
      const px = (event.clientX - rect.left) / rect.width * width;
      return view.from + Math.max(0, Math.min(1, (px - left) / (right - left))) * span;
    };
    area.addEventListener('pointermove', event => {
      const peak = event.target.closest('[data-peak-time]');
      if (peak && !drag) { inspect(Number(peak.dataset.peakTime)); return; }
      const t = pointerTime(event);
      if (drag && event.pointerId === drag.id) {
        selection.setAttribute('x', x(Math.min(drag.time, t)));
        selection.setAttribute('width', Math.abs(x(t) - x(drag.time)));
        selection.setAttribute('visibility', 'visible');
      } else if (!drag) inspect(highlights?.target(event) ?? t);
    });
    area.addEventListener('pointerdown', event => {
      if (event.target.closest('[data-peak-time]')) return;
      if (event.button !== 0 || loading || hasError) return;
      drag = { id: event.pointerId, time: pointerTime(event), clientX: event.clientX, eventTime: highlights?.target(event) };
      area.setPointerCapture(event.pointerId);
      inspect(drag.eventTime ?? drag.time);
    });
    area.addEventListener('pointerup', event => {
      if (!drag || event.pointerId !== drag.id) return;
      const start = drag;
      drag = null;
      if (area.hasPointerCapture(event.pointerId)) area.releasePointerCapture(event.pointerId);
      selection.setAttribute('visibility', 'hidden');
      const end = pointerTime(event);
      if (Math.abs(event.clientX - start.clientX) < 12) { inspect(start.eventTime ?? end); return; }
      const from = Math.max(view.from, Math.floor(Math.min(start.time, end) / 60) * 60);
      const to = Math.min(view.to, Math.ceil(Math.max(start.time, end) / 60) * 60);
      if (to - from < 120) return;
      zoom = { from, to };
      render();
    });
    area.addEventListener('pointercancel', () => { drag = null; selection.setAttribute('visibility', 'hidden'); });
    area.addEventListener('keydown', event => {
      if (event.target.closest('[data-peak-time]')) return;
      if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
        event.preventDefault();
        inspect(event.key === 'Home' ? view.from : event.key === 'End' ? view.to - step : active + (event.key === 'ArrowLeft' ? -step : step), true);
      }
    });
    renderPeaks(card, area, svg, keys, x, y, width, timestamp => inspect(timestamp, true));
    container.append(card);
  }
  if (showMode) renderModeTimeline(container, view);
  if (inspectedTime !== null && inspectedTime >= view.from && inspectedTime < view.to) inspectTogether(inspectedTime);
  window.scrollTo({ top: scrollPosition, behavior: 'instant' });
}
// Integrate the original minute averages, never the zoomed or smoothed graph.
// A recorded minute represents up to 60 seconds; missing minutes contribute nothing.
function energyTotals(rows, from, to, cutoff) {
  const totals = Object.fromEntries(['pv', 'grid', 'grid_house', 'grid_battery', 'load', 'battery', 'battery_charged'].map(key => [key, { kwh: 0, seconds: 0 }]));
  const solarToHouse = { kwh: 0, seconds: 0 };
  const minutes = new Map(rows.filter(row => Number.isFinite(row.t)).map(row => [row.t, row]));
  for (const row of minutes.values()) {
    const seconds = Math.max(0, Math.min(row.t + 60, to, cutoff) - Math.max(row.t, from));
    if (!seconds) continue;
    for (const key of Object.keys(totals)) {
      const reading = row.values?.[key === 'battery_charged' ? 'battery' : key];
      if (!Number.isFinite(reading)) continue;
      // Count each direction separately; neither cancels the other out.
      const watts = key === 'battery' ? Math.max(0, -reading)
        : key === 'battery_charged' ? Math.max(0, reading) : reading;
      if (!Number.isFinite(watts) || watts < 0) continue;
      totals[key].kwh += watts * seconds / 3600000;
      totals[key].seconds += seconds;
    }
    const values = row.values || {};
    // New minutes keep the estimate from simultaneous readings before averaging.
    if (Object.hasOwn(values, 'solar_house')) {
      if (Number.isFinite(values.solar_house) && values.solar_house >= 0) {
        solarToHouse.kwh += values.solar_house * seconds / 3600000;
        solarToHouse.seconds += seconds;
      }
      continue;
    }
    const { load, battery, pv, grid_house, grid_battery } = values;
    if (![load, battery, pv].every(Number.isFinite) || load < 0 || pv < 0) continue;
    const split = Object.hasOwn(values, 'grid_house') || Object.hasOwn(values, 'grid_battery');
    // The old estimate used total grid import. Keep it for legacy minutes only.
    const gridToHouse = split ? grid_house : values.grid;
    if (!Number.isFinite(gridToHouse) || gridToHouse < 0) continue;
    const charging = split && battery >= 0.5 && Number.isFinite(grid_battery) && grid_battery >= 0;
    const solarToBattery = charging ? Math.min(pv, Math.max(0, battery - grid_battery)) : 0;
    const discharge = !split || battery <= -0.5 ? Math.max(0, -battery) : 0;
    const watts = Math.min(pv - solarToBattery, Math.max(0, load - gridToHouse - discharge));
    solarToHouse.kwh += watts * seconds / 3600000;
    solarToHouse.seconds += seconds;
  }
  totals.solar_to_house = solarToHouse;
  return totals;
}
function formatRecordedDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '—';
  // Round before splitting so the hour remainder never displays as 24 h.
  const tenths = Math.round(seconds / 360);
  const days = Math.floor(tenths / 240);
  const format = new Intl.NumberFormat(window.energyI18n.locale, { maximumFractionDigits: 1 });
  const values = { days: format.format(days), hours: format.format((tenths % 240) / 10) };
  return t(days ? '{days} d - {hours} h' : '{hours} h', values);
}
function renderSummary() {
  const section = document.querySelector('#energy-summary');
  section.replaceChildren();
  const heading = document.createElement('h2');
  heading.textContent = t(linkedContext || period === 'custom' ? 'Selected period summary' : period === 'day' ? 'Daily summary' : period === 'week' ? 'Weekly summary' : 'Monthly summary');
  section.append(heading);
  const cards = document.createElement('div'); cards.className = 'summary-cards';
  const { totals, chargingDiscrepancy } = periodSummary();
  const format = value => new Intl.NumberFormat(window.energyI18n.locale, { maximumFractionDigits: 2 }).format(value);
  for (const [key, name] of Object.entries(summaryLabels)) {
    const card = document.createElement('article'); card.className = 'summary-card'; card.style.setProperty('--summary-color', metrics[summaryMetricKeys[key] || key].color);
    card.dataset.energy = key;
    const label = document.createElement('h3'); label.textContent = t(name);
    const value = document.createElement('div'); value.className = 'summary-value';
    const number = document.createElement('strong'); number.textContent = !loading && !hasError && totals[key].seconds ? format(totals[key].kwh) : '—';
    const unit = document.createElement('span'); unit.textContent = ' kWh'; value.append(number, unit);
    const coverage = document.createElement('p');
    coverage.textContent = loading ? t('Loading…') : hasError ? t('History unavailable.') : totals[key].seconds ? t('{duration} recorded', { duration: formatRecordedDuration(totals[key].seconds) }) : t('No report');
    card.append(label, value, coverage); cards.append(card);
  }
  const note = document.createElement('p'); note.className = 'summary-note';
  note.textContent = `${t('Estimated from recorded readings only; missing periods are excluded.')} ${t('Grid destinations are estimates. Total import can include inverter losses. Earlier readings retain their original estimates.')} ${t('Battery charged: energy into the battery (solar or grid), not remaining capacity.')}`;
  section.append(cards, note);
  if (chargingDiscrepancy && !loading && !hasError) {
    const warning = document.createElement('p'); warning.className = 'charging-discrepancy';
    const label = document.createElement('strong'); label.textContent = t('Charging readings disagree');
    const detail = t('Flagged minutes: {count}. Largest average difference: {power} on {date} at {time} (Athens time).', {
      count: format(chargingDiscrepancy.minutes), power: display(chargingDiscrepancy.watts, 'battery'),
      date: dateFormat.format(chargingDiscrepancy.t * 1000), time: timeFormat.format(chargingDiscrepancy.t * 1000),
    });
    warning.append(label, ' ', detail);
    section.append(warning);
  }
}
// An older exporter can still serve day/week/month while awaiting this feature.
// Reject inconsistent totals instead of presenting partial results as complete.
function validateEnergySummary(summary, cutoff) {
  const keys = ['pv', 'grid', 'load', 'battery', 'solar_to_house'];
  if (!summary || ![1, 2].includes(summary.version) || !Array.isArray(summary.months)) throw new Error('Invalid energy summary');
  if (summary.version === 2) keys.push('battery_charged');
  const branches = ['grid_house', 'grid_battery'];
  const hasSplit = summary.version === 2 && branches.some(key => Object.hasOwn(summary.totals || {}, key));
  if (hasSplit) keys.push(...branches);
  const empty = summary.from === null && summary.to === null && summary.months.length === 0;
  if (!empty && (!Number.isFinite(summary.from) || !Number.isFinite(summary.to) || summary.to < summary.from || summary.to !== cutoff)) throw new Error('Invalid summary range');
  function validTotals(totals, span) {
    if (summary.version === 2 && !hasSplit && branches.some(key => Object.hasOwn(totals || {}, key))) return false;
    return keys.every(key => Number.isFinite(totals?.[key]?.kwh) && totals[key].kwh >= 0
      && Number.isFinite(totals[key].seconds) && totals[key].seconds >= 0 && totals[key].seconds <= span + .001
      && (totals[key].seconds > 0 || totals[key].kwh === 0));
  }
  if (!validTotals(summary.totals, empty ? 0 : summary.to - summary.from)) throw new Error('Invalid totals');
  let end = summary.from;
  let previousMonth = '';
  const sums = Object.fromEntries(keys.map(key => [key, { kwh: 0, seconds: 0 }]));
  for (const row of summary.months) {
    if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(row.month) || row.month <= previousMonth || row.from !== end
      || !Number.isFinite(row.to) || row.to < row.from || row.to > summary.to || !validTotals(row.totals, row.to - row.from)) throw new Error('Invalid monthly totals');
    for (const key of keys) for (const field of ['kwh', 'seconds']) sums[key][field] += row.totals[key][field];
    end = row.to;
    previousMonth = row.month;
  }
  if (end !== summary.to || keys.some(key => ['kwh', 'seconds'].some(field => Math.abs(sums[key][field] - summary.totals[key][field]) > Math.max(1, summary.totals[key][field]) * 1e-9))) throw new Error('Summary does not reconcile');
  if (summary.version === 1) {
    // A legacy cache never proves zero charging. Ignore any unvalidated extra field.
    const unavailable = { battery_charged: null, grid_house: null, grid_battery: null };
    return { ...summary, totals: { ...summary.totals, ...unavailable },
      months: summary.months.map(row => ({ ...row, totals: { ...row.totals, ...unavailable } })) };
  }
  return summary;
}
function renderAllTime() {
  const section = document.querySelector('#energy-summary');
  const breakdown = document.querySelector('#monthly-breakdown');
  section.replaceChildren();
  breakdown.replaceChildren();
  const ready = !loading && !hasError && allTimeSummary;
  const hasData = ready && allTimeSummary.months.length > 0;
  const format = value => new Intl.NumberFormat(window.energyI18n.locale, { maximumFractionDigits: 2 }).format(value);
  const percent = (value, span) => new Intl.NumberFormat(window.energyI18n.locale, { style: 'percent', maximumFractionDigits: 1 }).format(span > 0 ? value.seconds / span : 0);
  const coverageText = (value, span) => t('{percent} recorded · {duration}', { percent: percent(value, span), duration: formatRecordedDuration(value.seconds) });
  const error = t(summaryUnavailable ? 'All-time totals are not available yet. Day, week and month still work.' : 'History is unavailable. Please try again shortly.');
  document.querySelector('#range-label').textContent = hasData
    ? `${dateFormat.format(allTimeSummary.from * 1000)} – ${dateFormat.format(allTimeSummary.to * 1000)} · ${t('Athens time')}`
    : t('All available recorded history');
  const heading = document.createElement('h2'); heading.textContent = t('Total recorded'); section.append(heading);
  const cards = document.createElement('div'); cards.className = 'summary-cards';
  for (const [key, name] of Object.entries(summaryLabels)) {
    const value = hasData ? allTimeSummary.totals[key] : null;
    const card = document.createElement('article'); card.className = 'summary-card';
    card.dataset.energy = key;
    card.style.setProperty('--summary-color', metrics[summaryMetricKeys[key] || key].color);
    const label = document.createElement('h3'); label.textContent = t(name);
    const reading = document.createElement('div'); reading.className = 'summary-value';
    const number = document.createElement('strong'); number.textContent = value?.seconds ? format(value.kwh) : '—';
    const unit = document.createElement('span'); unit.textContent = ' kWh'; reading.append(number, unit);
    const coverage = document.createElement('p'); coverage.textContent = loading ? t('Loading…') : hasError ? t('History unavailable.') : value?.seconds
      ? coverageText(value, allTimeSummary.to - allTimeSummary.from) : t(hasData && !value ? 'Not available' : 'No report');
    card.append(label, reading, coverage); cards.append(card);
  }
  const note = document.createElement('p'); note.className = 'summary-note';
  note.textContent = `${t('Totals since recording began, not inverter lifetime totals. Missing periods are excluded; coverage is shown for each reading.')} ${t('Grid destinations are estimates. Total import can include inverter losses. Earlier readings retain their original estimates.')} ${t('Battery charged: energy into the battery (solar or grid), not remaining capacity.')}`;
  section.append(cards, note);
  statusElement.textContent = loading ? t('Loading history…') : hasError ? error : hasData ? t('Recorded energy · kWh') : t('No recorded energy yet.');
  if (!hasData) return;
  const header = document.createElement('div'); header.className = 'monthly-heading';
  const title = document.createElement('h2'); title.id = 'monthly-title'; title.textContent = t('Monthly breakdown');
  const hint = document.createElement('p'); hint.textContent = t('Select a month to open its graphs. All values in kWh.'); header.append(title, hint);
  const scroll = document.createElement('div'); scroll.className = 'monthly-scroll'; scroll.tabIndex = 0;
  scroll.setAttribute('role', 'region'); scroll.setAttribute('aria-label', t('Monthly energy totals. Scroll to see all columns.'));
  const table = document.createElement('table'); table.className = 'monthly-table';
  const caption = document.createElement('caption'); caption.textContent = t('Monthly energy totals in kWh'); caption.className = 'visually-hidden'; table.append(caption);
  const head = document.createElement('thead'); const labels = document.createElement('tr');
  for (const name of ['Month', ...Object.values(summaryLabels)]) { const cell = document.createElement('th'); cell.scope = 'col'; cell.textContent = t(name); labels.append(cell); }
  head.append(labels); table.append(head);
  const body = document.createElement('tbody');
  const monthFormat = new Intl.DateTimeFormat(window.energyI18n.locale, { timeZone: timezone, month: 'long', year: 'numeric' });
  function appendValues(row, totals, span) {
    for (const key of Object.keys(summaryLabels)) {
      const cell = document.createElement('td'); const value = totals[key];
      const number = document.createElement('strong'); number.textContent = value?.seconds ? format(value.kwh) : '—';
      const coverage = document.createElement('small'); coverage.textContent = value?.seconds ? t('{percent} recorded', { percent: percent(value, span) }) : t(value ? 'No report' : 'Not available');
      cell.title = value ? coverageText(value, span) : t('Not available'); cell.append(number, coverage); row.append(cell);
    }
  }
  for (const month of [...allTimeSummary.months].reverse()) {
    const row = document.createElement('tr'); const cell = document.createElement('th'); cell.scope = 'row';
    const button = document.createElement('button'); button.type = 'button'; button.className = 'month-link';
    const name = monthFormat.format(new Date(`${month.month}-01T12:00:00Z`)); button.textContent = name;
    button.setAttribute('aria-label', t('Open {month} history', { month: name }));
    const arrow = svgElement('svg', { viewBox: '0 0 24 24', width: 14, height: 14, 'aria-hidden': 'true', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.6 });
    arrow.append(svgElement('path', { d: 'M5 12h14m-5-5 5 5-5 5' })); button.append(arrow);
    button.addEventListener('click', () => {
      dateInput.value = `${month.month}-01`;
      document.querySelector('[data-period="month"]').click();
      document.querySelector('[data-period="month"]').focus();
      window.scrollTo({ top: 0, behavior: 'instant' });
    });
    cell.append(button);
    if (month.month === today().slice(0, 7)) { const current = document.createElement('small'); current.textContent = t('Month in progress'); cell.append(current); }
    row.append(cell); appendValues(row, month.totals, month.to - month.from); body.append(row);
  }
  const foot = document.createElement('tfoot'); const totalRow = document.createElement('tr');
  const label = document.createElement('th'); label.scope = 'row'; label.textContent = t('Grand total'); totalRow.append(label);
  appendValues(totalRow, allTimeSummary.totals, allTimeSummary.to - allTimeSummary.from); foot.append(totalRow);
  table.append(body, foot); scroll.append(table); breakdown.append(header, scroll);
}
function historyCutoffs(view, observedAt, now) {
  const present = Math.min(view.to, now);
  return { observed: Math.max(view.from, Math.min(present, observedAt || view.from)), present };
}
function groupModeSegments(segments, pixelSeconds) {
  const groups = [];
  const canGroup = segment => !['missing', 'unrecorded', 'unknown'].includes(segment.state) && segment.end - segment.start < pixelSeconds * 6;
  for (let i = 0; i < segments.length;) {
    const first = segments[i++];
    const group = { start: first.start, end: first.end, items: [first] };
    if (canGroup(first)) {
      while (i < segments.length && canGroup(segments[i]) && segments[i].start <= group.end + .001) {
        group.items.push(segments[i]); group.end = segments[i++].end;
      }
    }
    groups.push(group);
  }
  return groups;
}
function recordedRange(rows, modes, range, cutoff) {
  const intervals = [
    ...rows.filter(row => Number.isFinite(row.t) && Object.values(row.values || {}).some(Number.isFinite)).map(row => ({ start: row.t, end: row.t + 60 })),
    ...modes.filter(row => Number.isFinite(row.start) && Number.isFinite(row.end))
  ].map(row => ({ start: Math.max(range.from, row.start), end: Math.min(range.to, cutoff, row.end) })).filter(row => row.end > row.start);
  if (!intervals.length) return null;
  const from = intervals.reduce((min, row) => Math.min(min, row.start), range.to);
  const to = intervals.reduce((max, row) => Math.max(max, row.end), range.from);
  // Retain the existing two-minute minimum for zoom interactions.
  const end = Math.min(range.to, Math.max(to, from + 120));
  return { from: Math.max(range.from, Math.min(from, end - 120)), to: end };
}
function fitRecordedTime() {
  const recorded = recordedRange(rawRows, modeRows, range, snapshotTime);
  if (recorded) { zoom = recorded; render(); }
}
function renderModeTimeline(container, view) {
  // Missing reports can only be inferred up to when this snapshot was fetched.
  // Re-rendering cached data must not manufacture an outage after that time.
  const bounds = historyCutoffs(view, snapshotObservedAt, Date.now() / 1000);
  const cutoff = bounds.observed;
  const states = { grid: ['Grid', '#8861ba'], mixed: ['Mixed', '#596cb0'], solar: ['Solar', '#c39232'], battery: ['Battery', '#d65c66'], standby: ['Standby', '#80a57c'], unknown: ['Unknown supply', '#869b98'], missing: ['No data', '#adb8b4'], unrecorded: ['Mode not recorded', '#c3ccc8'], rapid: ['Rapid changes', '#60776c'] };
  for (const state of Object.values(states)) state[1] = historyColor(state[1]);
  const segments = [];
  let cursor = view.from;
  function gap(end) {
    if (end <= cursor) return;
    const before = Math.min(end, modeRecordedFrom ?? end);
    if (before > cursor) segments.push({ start: cursor, end: before, state: 'unrecorded' });
    if (end > Math.max(cursor, before)) segments.push({ start: Math.max(cursor, before), end, state: 'missing' });
    cursor = end;
  }
  for (const row of [...modeRows].sort((a, b) => a.start - b.start)) {
    if (!Number.isFinite(row.start) || !Number.isFinite(row.end) || !states[row.state] || row.end <= cursor || row.start >= cutoff) continue;
    const start = Math.max(cursor, view.from, row.start), end = Math.min(cutoff, row.end);
    gap(start);
    if (end > start) segments.push({ start, end, state: row.state, observedStart: row.start, observedEnd: Math.min(cutoff, row.end) });
    cursor = Math.max(cursor, end);
  }
  gap(cutoff);
  const card = document.createElement('article'); card.className = 'chart-card mode-card'; card.id = 'chart-supply';
  const heading = document.createElement('h2'); heading.textContent = t('Mode timeline');
  heading.tabIndex = -1;
  const note = document.createElement('p'); note.textContent = t('Estimated source supplying the house');
  const header = document.createElement('div'); header.className = 'chart-header'; header.append(heading);
  const controls = document.createElement('div'); controls.className = 'mode-controls';
  function setModeZoom(from, to) {
    zoom = { from: Math.max(range.from, from), to: Math.min(range.to, to) };
    render();
  }
  for (const [label, action] of [
    ['Fit recorded time', fitRecordedTime],
    ['Zoom in', () => { const span = Math.max(120, (view.to - view.from) / 2); const center = modeSelectedTime !== null && modeSelectedTime >= view.from && modeSelectedTime < view.to ? modeSelectedTime : (view.from + Math.min(view.to, cutoff)) / 2; const from = Math.max(range.from, Math.min(range.to - span, center - span / 2)); setModeZoom(from, from + span); }],
    ['Reset zoom', () => { zoom = null; render(); }]
  ]) {
    const button = document.createElement('button'); button.type = 'button'; button.textContent = t(label);
    button.dataset.historyFocus = label;
    button.disabled = label === 'Reset zoom' ? !zoom : label === 'Fit recorded time' ? !recordedRange(rawRows, modeRows, range, snapshotTime) : view.to - view.from <= 120;
    button.addEventListener('click', action); controls.append(button);
  }
  header.append(controls); card.append(header, note);
  if (loading || hasError || cutoff <= view.from) { const message = document.createElement('p'); message.textContent = t(loading ? 'Loading history…' : hasError ? 'History is unavailable. Please try again shortly.' : 'No readings for this period.'); card.append(message); container.append(card); return; }
  const keys = Object.keys(states).filter(key => segments.some(s => s.state === key));
  if (!keys.length) keys.push('unknown');
  const plot = document.createElement('div'); plot.className = 'mode-plot';
  const labels = document.createElement('div'); labels.className = 'mode-labels';
  const tracks = document.createElement('div'); tracks.className = 'mode-tracks'; tracks.style.height = `${keys.length * 36}px`;
  const guide = document.createElement('div'); guide.className = 'mode-guide'; guide.hidden = true;
  for (const key of keys) { const label = document.createElement('span'); label.textContent = t(states[key][0]); labels.append(label); }
  const detail = document.createElement('div'); detail.className = 'chart-tip mode-detail'; detail.setAttribute('aria-live', 'polite'); detail.textContent = t('Select an interval to see its times.');
  detail.hidden = true;
  const secondsFormat = new Intl.DateTimeFormat('en-GB', { timeZone: timezone, day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
  function duration(seconds) {
    let remaining = Math.max(0, Math.round(seconds));
    const parts = [];
    for (const [size, label] of [[86400, '{n}d'], [3600, '{n}h'], [60, '{n}m'], [1, '{n}s']]) {
      const count = Math.floor(remaining / size);
      remaining %= size;
      if (count) parts.push(t(label, { n: count }));
    }
    return parts.join(' ') || t('{n}s', { n: 0 });
  }
  function inspect(segment, time = segment.start) {
    detail.hidden = false;
    const focusedNavigation = detail.contains(document.activeElement) ? document.activeElement.dataset.intervalNavigation : null;
    modeSelectedTime = time;
    guide.hidden = false; guide.style.left = `${(time - view.from) / (view.to - view.from) * 100}%`;
    for (const block of tracks.querySelectorAll('.mode-segment')) block.classList.toggle('is-selected', Number(block.dataset.start) <= time && time < Number(block.dataset.end));
    const title = document.createElement('strong'); title.textContent = t(states[segment.state][0]);
    title.style.borderLeft = `3px solid ${states[segment.state][1]}`; title.style.paddingLeft = '8px';
    const fields = document.createElement('div'); fields.className = 'mode-detail-fields';
    const observedStart = segment.observedStart ?? segment.start, observedEnd = segment.observedEnd ?? segment.end;
    for (const [label, value] of [['Start', secondsFormat.format(observedStart * 1000)], ['End', secondsFormat.format(observedEnd * 1000)], ['Duration', duration(observedEnd - observedStart)]]) {
      const field = document.createElement('div'), caption = document.createElement('span'), valueElement = document.createElement('b');
      caption.textContent = t(label); valueElement.textContent = value; field.append(caption, valueElement); fields.append(field);
    }
    const navigation = document.createElement('div'); navigation.className = 'mode-controls';
    const index = segments.indexOf(segment);
    for (const [label, next] of [['Previous interval', index - 1], ['Next interval', index + 1]]) {
      const button = document.createElement('button'); button.type = 'button'; button.textContent = t(label); button.disabled = next < 0 || next >= segments.length;
      button.dataset.intervalNavigation = label;
      button.addEventListener('click', () => inspect(segments[next])); navigation.append(button);
    }
    detail.replaceChildren(title, fields, navigation);
    if (focusedNavigation) {
      const buttons = [...navigation.querySelectorAll('button')];
      (buttons.find(button => button.dataset.intervalNavigation === focusedNavigation && !button.disabled)
        || buttons.find(button => !button.disabled))?.focus({ preventScroll: true });
    }
  }
  plot.append(labels, tracks); card.append(plot); container.append(card);
  const span = view.to - view.from;
  const pixelSeconds = span / Math.max(1, tracks.clientWidth);
  // Group only visually indistinguishable consecutive intervals. Raw intervals
  // still drive totals and inspection, and are revealed by zooming the group.
  const groups = groupModeSegments(segments, pixelSeconds);
  if (groups.some(group => group.items.length > 1)) {
    keys.push('rapid');
    const label = document.createElement('span'); label.textContent = t('Rapid changes'); labels.append(label);
    tracks.style.height = `${keys.length * 36}px`;
  }
  for (const group of groups) {
    const dense = group.items.length > 1;
    const state = dense ? 'rapid' : group.items[0].state;
    const block = document.createElement('button'); block.type = 'button'; block.className = 'mode-segment';
    block.dataset.mode = state;
    block.dataset.start = group.start; block.dataset.end = group.end;
    block.style.left = `${(group.start - view.from) / span * 100}%`; block.style.width = `${(group.end - group.start) / span * 100}%`;
    block.style.top = `${keys.indexOf(state) * 36 + 8}px`; block.style.setProperty('--mode-color', states[state][1]);
    const description = dense ? `${t(states[state][0])} · ${t('{n} changes · select to zoom', { n: group.items.length - 1 })}` : t(states[state][0]);
    block.setAttribute('aria-label', `${description}: ${secondsFormat.format(group.start * 1000)} – ${secondsFormat.format(group.end * 1000)}`);
    block.title = description;
    if (!dense && (group.end - group.start) / pixelSeconds > 72) block.textContent = t(states[state][0]);
    if (dense) {
      block.classList.add('is-dense');
      if ((group.end - group.start) / pixelSeconds > 60) block.textContent = t('{n} changes', { n: group.items.length - 1 });
    }
    block.addEventListener('focus', () => inspect(group.items[0]));
    block.addEventListener('click', event => {
      event.stopPropagation();
      if (suppressModeClick) { suppressModeClick = false; return; }
      if (dense && span > 120) {
        const width = Math.max(120, Math.min(span / 2, (group.end - group.start) * 1.2));
        const center = (group.start + group.end) / 2;
        setModeZoom(center - width / 2, center + width / 2);
      }
      else inspect(group.items[0]);
    }); tracks.append(block);
  }
  function shade(start, end, label, className) {
    if (end <= start) return;
    const area = document.createElement('div'); area.className = `mode-future ${className}`;
    area.style.left = `${Math.max(0, (start - view.from) / span * 100)}%`;
    area.style.width = `${(end - start) / span * 100}%`; area.style.right = 'auto';
    area.title = t(label);
    if ((end - start) / span * tracks.clientWidth >= 80) area.textContent = t(label);
    tracks.append(area);
  }
  shade(cutoff, bounds.present, 'Not refreshed yet', 'mode-pending');
  shade(bounds.present, view.to, period === 'day' ? 'Later today' : 'Upcoming', '');
  tracks.append(guide);
  const pointerTime = event => { const bounds = tracks.getBoundingClientRect(); return view.from + Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width)) * span; };
  let drag = null, suppressModeClick = false;
  const selection = document.createElement('div'); selection.className = 'mode-selection'; selection.hidden = true; tracks.append(selection);
  tracks.addEventListener('pointerdown', event => { if (event.button === 0) { suppressModeClick = false; drag = { x: event.clientX, time: pointerTime(event) }; } });
  tracks.addEventListener('pointermove', event => {
    const time = pointerTime(event);
    if (drag) { selection.hidden = false; selection.style.left = `${(Math.min(time, drag.time) - view.from) / span * 100}%`; selection.style.width = `${Math.abs(time - drag.time) / span * 100}%`; }
    else if (event.pointerType !== 'touch') { const segment = segments.find(s => s.start <= time && time < s.end); if (segment) inspect(segment, time); }
  });
  tracks.addEventListener('pointerup', event => {
    if (!drag) return;
    const start = drag; drag = null; selection.hidden = true;
    if (Math.abs(event.clientX - start.x) < 12) return;
    const end = pointerTime(event);
    if (Math.abs(end - start.time) < 120) return;
    suppressModeClick = true; setModeZoom(Math.min(start.time, end), Math.max(start.time, end));
  });
  for (const name of ['pointercancel', 'pointerleave']) tracks.addEventListener(name, () => { drag = null; selection.hidden = true; });
  tracks.addEventListener('click', event => { const time = pointerTime(event); const segment = segments.find(s => s.start <= time && time < s.end); if (segment) inspect(segment, time); });
  const axis = document.createElement('div'); axis.className = 'mode-axis';
  for (let i = 0; i <= 4; i++) { const tick = document.createElement('span'); const time = (view.from + span * i / 4) * 1000; tick.textContent = !linkedContext && !zoom && period === 'day' && i === 4 ? '24:00' : span <= 86400 ? timeFormat.format(time) : new Intl.DateTimeFormat('en-GB', { timeZone: timezone, day: '2-digit', month: '2-digit' }).format(time); axis.append(tick); }
  const help = document.createElement('p'); help.className = 'mode-help'; help.textContent = t(groups.some(group => group.items.length > 1) ? 'Rapid changes are grouped. Select a block to zoom into individual intervals.' : 'Select an interval for exact times. Drag across the timeline to zoom.');
  card.append(axis, help, detail);
  const totals = document.createElement('div'); totals.className = 'mode-totals';
  for (const key of keys) { const sum = segments.filter(s => s.state === key).reduce((a, s) => a + s.end - s.start, 0); if (!sum) continue; const item = document.createElement('span'); item.style.setProperty('--mode-color', states[key][1]); item.textContent = `${t(states[key][0])} · ${duration(sum)}`; totals.append(item); }
  const foot = document.createElement('p'); foot.className = 'mode-note'; foot.textContent = t('Observed transitions; timing depends on polling. Gaps start 90 seconds after the last report.');
  card.append(totals, foot); container.append(card);
  if (modeSelectedTime !== null) { const active = segments.find(s => s.start <= modeSelectedTime && modeSelectedTime < s.end); if (active) inspect(active, modeSelectedTime); }
}

// Chart navigation only changes what is drawn; cached readings and selected
// statistics are retained, so switching views never requests the period again.
const chartViewDefaults = {
  power: ['pv', 'load', 'grid', 'battery'], soc: ['soc'],
  voltage: ['pv1_voltage', 'pv2_voltage', 'grid_voltage', 'battery_voltage'],
  current: ['pv1_current', 'pv2_current', 'battery_current', 'load_current'],
};
function chooseChartView(view) {
  if (view !== 'supply' && view !== 'all' && !Object.hasOwn(chartViewDefaults, view)) return;
  activeChartView = view;
  if (view === 'supply') showMode = true;
  else if (chartViewDefaults[view] && ![...selected].some(key => metrics[key].group === view)) {
    chartViewDefaults[view].forEach(key => selected.add(key));
  }
  updateFilters();
}
function renderChartViews() {
  document.querySelector('.history-workspace').classList.toggle('focused-view', activeChartView !== 'all');
  document.querySelectorAll('[data-chart-view]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.chartView === activeChartView));
  });
  const host = document.querySelector('#quick-series');
  const focusedKey = host.contains(document.activeElement) ? document.activeElement.dataset.quickMetric : null;
  host.replaceChildren();
  const keys = activeChartView === 'all' ? [] : Object.keys(metrics).filter(key =>
    metrics[key].group === activeChartView && !metrics[key].legacy &&
    (activeChartView !== 'power' || selected.has(key) || chartViewDefaults.power.includes(key) || metrics[key].gridDestination));
  for (const key of keys) {
    const button = document.createElement('button'); button.type = 'button';
    button.dataset.quickMetric = key; button.textContent = metrics[key].label;
    button.style.setProperty('--series', metrics[key].color);
    button.setAttribute('aria-pressed', String(selected.has(key)));
    button.addEventListener('click', () => { selected.has(key) ? selected.delete(key) : selected.add(key); updateFilters(); });
    host.append(button);
  }
  if (focusedKey) host.querySelector(`[data-quick-metric="${focusedKey}"]`)?.focus({ preventScroll: true });
}
document.querySelectorAll('[data-chart-view]').forEach(button => {
  button.addEventListener('click', () => chooseChartView(button.dataset.chartView));
});

function updateFilters() {
  document.querySelector('#selection-count').textContent = t('{n} selected', { n: selected.size + Number(showMode) });
  const modeButton = document.querySelector('#mode-filter');
  if (modeButton) {
    modeButton.setAttribute('aria-pressed', String(showMode));
    modeButton.style.setProperty('--series', historyColor('#284e43'));
    modeButton.textContent = `◷ ${t('House supply')}`;
  }
  document.querySelectorAll('[data-metric]').forEach(button => {
    const enabled = selected.has(button.dataset.metric);
    button.setAttribute('aria-pressed', String(enabled));
    button.style.setProperty('--series', metrics[button.dataset.metric].color);
    button.querySelector('span').textContent = metrics[button.dataset.metric].label;
  });
  document.querySelectorAll('.filter-category').forEach(category => {
    const buttons = [...category.querySelectorAll('button')];
    const count = buttons.filter(button => button.getAttribute('aria-pressed') === 'true').length;
    category.querySelector('.filter-count').textContent = `${count}/${buttons.length}`;
  });
  render();
}
const filterContainers = {};
for (const [key, label] of Object.entries({ power: 'Power', battery: 'Battery', voltage: 'Voltage', current: 'Current', supply: 'House supply', legacy: 'Legacy readings' })) {
  const category = document.createElement('details'); category.className = 'filter-category';
  const summary = document.createElement('summary');
  const name = document.createElement('span'); name.dataset.i18n = label; name.textContent = t(label);
  const count = document.createElement('span'); count.className = 'filter-count';
  summary.append(name, count);
  const filters = document.createElement('div'); filters.className = 'filters';
  category.append(summary, filters); document.querySelector('.filter-groups').append(category);
  filterContainers[key] = filters;
}
for (const [key, metric] of Object.entries(metrics)) {
  const button = document.createElement('button');
  button.dataset.metric = key; button.style.setProperty('--series', metric.color);
  const icon = svgElement('svg', { viewBox: '0 0 24 24', width: 20, height: 20, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' });
  const paths = {
    pv: 'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
    grid: 'M8 22l4-20 4 20M6 8h12M5 13h14M9 18h6M9 8l6 5m-6 0 6 5',
    load: 'M3 11l9-8 9 8M5 10v11h14V10M9 21v-8h6v8',
    battery: 'M3 6h16v12H3zM21 10v4M6 9v6m4-6v6m4-6v6',
    soc: 'M3 6h16v12H3zM21 10v4M6 9v6m4-6v6m4-6v6',
    pv_voltage: 'M3 6l5 12 5-12M17 6v12m-3-6h6',
    grid_voltage: 'M8 22l4-20 4 20M6 8h12M5 13h14M9 18h6M9 8l6 5m-6 0 6 5',
  };
  const iconKey = /^pv[12]_/.test(key) ? (key.endsWith('_voltage') ? 'pv_voltage' : 'pv')
    : { pv_current: 'pv', battery_current: 'battery', battery_voltage: 'battery', load_current: 'load', grid_house: 'load', grid_battery: 'battery' }[key] || key;
  icon.append(svgElement('path', { d: paths[iconKey] }));
  const label = document.createElement('span'); label.textContent = metric.label;
  button.append(icon, label);
  button.addEventListener('click', () => {
    selected.has(key) ? selected.delete(key) : selected.add(key);
    activeChartView = metric.group;
    updateFilters();
  });
  const category = metric.legacy ? 'legacy' : ['battery', 'soc', 'battery_current', 'battery_voltage'].includes(key) ? 'battery' : metric.group;
  filterContainers[category].append(button);
}
const modeButton = document.createElement('button');
modeButton.id = 'mode-filter'; modeButton.type = 'button'; modeButton.style.setProperty('--series', '#284e43');
modeButton.addEventListener('click', () => { showMode = !showMode; updateFilters(); });
filterContainers.supply.append(modeButton);
document.querySelector('#select-all').addEventListener('click', () => {
  activeChartView = 'all';
  showMode = true;
  selected.clear();
  Object.keys(metrics).filter(k => !metrics[k].legacy).forEach(k => selected.add(k));
  updateFilters();
});
document.querySelector('#clear-all').addEventListener('click', () => { showMode = false; selected.clear(); updateFilters(); });
function updateRangeNavigation() {
  const active = customRange.opened ? 'custom' : linkedContext ? null : period;
  document.querySelectorAll('[data-period]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.period === active)));
  document.querySelector('.date-controls').hidden = customRange.opened;
  document.querySelectorAll('#previous, #next, #date-display, #open-calendar, .date-controls>span').forEach(element => { element.hidden = period === 'all'; });
}
document.querySelectorAll('[data-period]').forEach(button => button.addEventListener('click', () => {
  if (button.dataset.period === 'custom') {
    historyCalendar.close();
    customRange.show({ start: period === 'all' ? shift(today(), -6) : range.start,
      end: period === 'all' ? today() : [shift(range.end, -1), today()].sort()[0] });
    updateRangeNavigation();
    return;
  }
  customRange.hide();
  period = button.dataset.period;
  document.querySelectorAll('[data-period]').forEach(b => b.setAttribute('aria-pressed', String(b === button)));
  load();
}));
function move(direction) {
  if (period === 'month') {
    const date = new Date(range.start + 'T12:00:00Z'); date.setUTCMonth(date.getUTCMonth() + direction);
    dateInput.value = date.toISOString().slice(0, 10);
  } else dateInput.value = shift(dateInput.value, direction * (period === 'week' ? 7 : 1));
  if (dateInput.value > today()) dateInput.value = today();
  load();
}
document.querySelector('#previous').addEventListener('click', () => move(-1));
document.querySelector('#next').addEventListener('click', () => move(1));
document.querySelector('#today').addEventListener('click', () => {
  customRange.hide();
  period = 'day';
  dateInput.max = today();
  dateInput.value = dateInput.max;
  dateDisplay.setCustomValidity('');
  zoom = null;
  inspectedTime = null;
  document.querySelectorAll('[data-period]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.period === period)));
  load();
});
dateInput.max = today(); dateInput.value = today();
if (linkedContext) {
  dateInput.value = athensDay(linkedContext.from);
  selected.clear();
  showMode = linkedContext.metric === 'mode';
  activeChartView = showMode ? 'supply' : metrics[linkedContext.metric].group;
  if (!showMode) selected.add(linkedContext.metric);
  if (linkedContext.metric === 'grid') {
    selected.add('grid_house');
    selected.add('grid_battery');
  }
}
dateInput.addEventListener('change', () => { if (dateInput.validity.valid && dateInput.value) load(); });
function applyDisplayedDate() {
  const match = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(dateDisplay.value);
  const iso = match ? `${match[3]}-${match[2]}-${match[1]}` : '';
  const parsed = iso ? new Date(`${iso}T12:00:00Z`) : null;
  if (!parsed || !Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== iso || iso > today()) {
    dateDisplay.setCustomValidity(t('Enter a valid date as DD/MM/YYYY, not in the future.'));
    dateDisplay.reportValidity();
    return;
  }
  dateDisplay.setCustomValidity('');
  if (dateInput.value !== iso) { dateInput.value = iso; load(); }
}
dateDisplay.addEventListener('blur', applyDisplayedDate);
dateDisplay.addEventListener('keydown', event => { if (event.key === 'Enter') applyDisplayedDate(); });
dateDisplay.addEventListener('input', () => dateDisplay.setCustomValidity(''));
range = getRange(); updateFilters(); load({ keepContext: true });
document.querySelector('#averaging').addEventListener('change', render);
document.querySelector('#fit-history').addEventListener('click', fitRecordedTime);
peaksToggle.addEventListener('change', () => {
  try { localStorage.setItem('homeenergy-show-peaks', String(peaksToggle.checked)); } catch {}
  render();
});
window.addEventListener('languagechange', () => { updateFilters(); updateRefreshButton(); });
// Repaint the cached snapshot: changing appearance must not reset zoom or fetch data.
window.addEventListener('themechange', updateFilters);
refreshButton.addEventListener('click', () => {
  if (loading || refreshWait() > 0) return;
  dateInput.max = today();
  load({ refresh: true });
});
// This timer only updates the button label; history never refreshes automatically.
setInterval(updateRefreshButton, 1000);
let resizeTimer;
let previousWidth = document.documentElement.clientWidth;
window.addEventListener('resize', () => {
  if (document.documentElement.clientWidth === previousWidth) return;
  previousWidth = document.documentElement.clientWidth;
  clearTimeout(resizeTimer); resizeTimer = setTimeout(render, 150);
});
