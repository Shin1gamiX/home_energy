'use strict';

// Run with node preview/history-highlights.cjs. No production services or data.
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const port = Number(process.env.PORT || 8766);
if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid PORT');
const host = '127.0.0.1';
const assets = new Set([
  'styles.css', 'theme.css', 'interface.css', 'history.css', 'history-custom-range.css',
  'app.js', 'theme.js', 'history-calendar.js', 'history-custom-range.js',
  'history-cache.js', 'history.js',
]);
const timeZone = 'Europe/Athens';
const calendar = new Intl.DateTimeFormat('sv-SE', { timeZone });
const zone = new Intl.DateTimeFormat('en', { timeZone, timeZoneName: 'shortOffset' });

function midnight(day) {
  const utc = Date.parse(day + 'T00:00:00Z');
  const offset = zone.formatToParts(utc).find(p => p.type === 'timeZoneName').value;
  return utc / 1000 - Number(offset.slice(3)) * 3600;
}

function charge(minute) {
  if (minute < 480) return 22 + 25 * Math.cos(Math.PI * minute / 960) ** 2;
  if (minute < 1020) return 22 + 73 * Math.sin(Math.PI * (minute - 480) / 1080) ** 2;
  return 47 + 48 * Math.cos(Math.PI * (minute - 1020) / 840) ** 2;
}

function* samples(day, scenario, now) {
  const start = midnight(day);
  const end = midnight(calendar.format((start + 36 * 3600) * 1000));
  for (let t = start; t < Math.min(end, now); t += 60) {
    // Scale only the overnight discharge on a clock-change day.
    const remaining = (end - t) / 60;
    const m = remaining > 960 ? 480 * (t - start) / (end - start - 960 * 60) : 1440 - remaining;
    if (scenario && m >= 580 && m < 660) continue; // Full monitoring gap
    const soc = charge(m);
    const battery = Math.round((charge(m + 1) - soc) * 9600);
    const load = Math.round(Math.max(-battery, 780 + 150 * Math.sin(m / 37)));
    const solar = Math.round(Math.min(load, Math.max(0, Math.sin(Math.PI * (m - 420) / 600)) * 2200));
    const grid = Math.max(0, load - solar + Math.min(0, battery));
    const pv = solar + Math.max(0, battery);
    const values = {
      pv, grid, load, grid_house: grid, grid_battery: 0, solar_house: solar,
      grid_voltage: 232, pv_voltage: pv ? 383 : 28, load_current: load / 232,
      pv1_power: pv * .6, pv2_power: pv * .4, pv1_voltage: pv ? 383 : 28, pv2_voltage: pv ? 237 : 26,
      pv1_current: pv * .6 / 383, pv2_current: pv * .4 / 237, pv_current: pv / 300,
    };
    if (!scenario || m < 1125 || m >= 1150) {
      // Only the reported percentage spikes. Power and voltage keep their natural trend.
      values.soc = scenario && m >= 795 && m < 798 ? 93 : Math.round(soc * 10) / 10;
      values.battery = battery;
      values.battery_voltage = 50 + soc / 20;
      values.battery_current = battery / values.battery_voltage;
    }
    yield { t, values };
  }
}

function daily(day, scenario, now) {
  const points = [], modes = [];
  for (const { t, values } of samples(day, scenario, now)) {
    points.push({ t, values, counts: Object.fromEntries(Object.keys(values).map(key => [key, 6])) });
    const state = values.grid >= values.load ? 'grid' : values.grid ? 'mixed' : values.pv ? 'solar' : 'battery';
    const last = modes.at(-1), end = Math.min(now, t + 60);
    if (last?.state === state && last.end === t) last.end = end;
    else modes.push({ start: t, end, state });
  }
  return { day, points, modes };
}

function index(days, scenario, now) {
  const from = midnight(days[0]);
  const totals = {}, months = [];
  for (const day of days) {
    const month = day.slice(0, 7);
    if (months.at(-1)?.month !== month) {
      const start = midnight(day);
      if (months.length) months.at(-1).to = start;
      months.push({ month, from: start, to: now, totals: {} });
    }
    const monthly = months.at(-1).totals;
    for (const { t, values: v } of samples(day, scenario(day), now)) {
      const seconds = Math.min(60, now - t);
      const watts = { pv: v.pv, grid: v.grid, grid_house: v.grid, grid_battery: 0, load: v.load,
        solar_to_house: v.solar_house, battery: Math.max(0, -v.battery), battery_charged: Math.max(0, v.battery) };
      for (const [k, w] of Object.entries(watts)) {
        if (!Number.isFinite(w)) continue;
        for (const group of [totals, monthly]) {
          group[k] ??= { kwh: 0, seconds: 0 };
          group[k].kwh += w * seconds / 3600000;
          group[k].seconds += seconds;
        }
      }
    }
  }
  return { days, updated_at: now, mode_recorded_from: from, energy_summary: { version: 2, from, to: now, totals, months } };
}

function page() {
  const html = fs.readFileSync(path.join(__dirname, '..', 'history.html'), 'utf8');
  const settings = `<script>(() => {
    const params = new URLSearchParams(location.search);
    const lang = params.get('lang'), theme = params.get('theme');
    if (['en', 'ru', 'el'].includes(lang)) localStorage.setItem('homeenergy-language', lang);
    if (['light', 'dark'].includes(theme)) localStorage.setItem('homeenergy-theme', theme);
    localStorage.setItem('homeenergy-show-peaks', 'true');
    history.scrollRestoration = 'manual';
  })();</script>`;
  const openBattery = `<script>(() => {
    document.querySelector('#previous').click();
    document.querySelector('[data-chart-view=soc]').click();
    const observer = new MutationObserver(() => {
      if (!document.querySelector('#chart-soc [data-series=soc] path')?.getAttribute('d')) return;
      observer.disconnect();
      requestAnimationFrame(() => document.querySelector('.history-workspace').scrollIntoView());
    });
    observer.observe(document.querySelector('#charts'), { childList: true, subtree: true });
  })();</script>`;
  return html.replace('<head>', '<head>' + settings).replace('</body>', openBattery + '</body>');
}

http.createServer((request, response) => {
  response.setHeader('Cache-Control', 'no-store');
  response.setHeader('X-Content-Type-Options', 'nosniff');
  response.setHeader('Content-Security-Policy', "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'");
  const send = (status, type, body) => {
    response.writeHead(status, { 'Content-Type': type + '; charset=utf-8' });
    response.end(body);
  };
  if (request.headers.host !== host + ':' + port) return send(403, 'text/plain', 'Loopback only');
  if (request.method !== 'GET') return send(405, 'text/plain', 'GET only');
  const route = request.url.split('?')[0];
  if (route === '/' || route === '/history.html') return send(200, 'text/html', page());
  const name = route.slice(1);
  if (assets.has(name) && fs.existsSync(path.join(__dirname, '..', name))) {
    return send(200, name.endsWith('.js') ? 'text/javascript' : 'text/css', fs.readFileSync(path.join(__dirname, '..', name)));
  }
  const now = Math.floor(Date.now() / 1000);
  const noon = Date.parse(calendar.format(now * 1000) + 'T12:00:00Z');
  const days = Array.from({ length: 63 }, (_, i) => calendar.format(noon - (62 - i) * 86400000));
  const scenario = day => (days.length - 2 - days.indexOf(day)) % 7 === 0;
  if (route === '/history/index.json') return send(200, 'application/json', JSON.stringify(index(days, scenario, now)));
  const day = /^\/history\/(\d{4}-\d\d-\d\d)\.json$/.exec(route)?.[1];
  if (days.includes(day)) return send(200, 'application/json', JSON.stringify(daily(day, scenario(day), now)));
  send(404, 'text/plain', 'History preview only');
}).listen(port, host, () => console.log('History preview at http://' + host + ':' + port + '/history.html'));
