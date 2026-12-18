'use strict';

// node preview/overview-refresh.cjs
// ?scenario=refresh|live|vpn|dongle&lang=en|el|ru&theme=light|dark
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const { athensDay, shiftDate } = require('../trends-data.js');
const host = '127.0.0.1';
const port = 8767; // 8766 selects the built-in demo and skips real Overview polling.
const origin = 'http://' + host + ':' + port;
const root = path.join(__dirname, '..');
const assets = new Set([
  'styles.css', 'theme.css', 'interface.css', 'power-history.css', 'insights.css',
  'trends.css', 'connection-status.css', 'theme.js', 'connection-status.js', 'app.js',
  'history-cache.js', 'power-history.js', 'insights.js', 'trends-data.js', 'trends.js',
  'themes/theme-loader.js', 'themes/schedule.js', 'themes/christmas/theme.css',
  'themes/christmas/theme.js', 'assets/solar-home.webp',
]);
const mime = { '.js': 'text/javascript', '.css': 'text/css', '.webp': 'image/webp' };

// Runs only in the preview browser, before theme.js and app.js.
function setupPreview() {
  const params = new URLSearchParams(location.search);
  const language = params.get('lang'), theme = params.get('theme');
  if (['en', 'el', 'ru'].includes(language)) localStorage.setItem('homeenergy-language', language);
  if (['light', 'dark'].includes(theme)) localStorage.setItem('homeenergy-theme', theme);
  const scenario = params.get('scenario') || 'refresh';
  const fetchLocal = window.fetch.bind(window);
  let resuming = false;
  window.fetch = (url, options) => {
    if (url !== '/api/energy') return fetchLocal(url, options);
    const headers = new Headers(options?.headers);
    if (['vpn', 'dongle'].includes(scenario)) headers.set('X-Preview-Scenario', scenario);
    if (resuming) headers.set('X-Preview-Resume', '1');
    return fetchLocal(url, { ...options, headers });
  };
  document.addEventListener('DOMContentLoaded', () => {
    const labels = { en: 'SIMULATED DATA', el: 'ΠΡΟΣΟΜΟΙΩΣΗ', ru: 'СИМУЛЯЦИЯ' };
    const label = () => {
      document.querySelector('.brand-sub').textContent = labels[document.documentElement.lang] || labels.en;
    };
    label();
    window.addEventListener('languagechange', label);
    for (const link of document.querySelectorAll('a[href]')) {
      link.removeAttribute('href');
      link.setAttribute('aria-disabled', 'true');
    }
    if (scenario !== 'refresh') return;

    // Let the real app handle both transitions. Never paint a fake connection state.
    function returnToTab() {
      if (document.hidden || document.body.dataset.connection !== 'live') return;
      Object.defineProperties(document, {
        hidden: { configurable: true, value: true },
        visibilityState: { configurable: true, value: 'hidden' },
      });
      document.dispatchEvent(new Event('visibilitychange'));
      delete document.hidden;
      delete document.visibilityState;
      resuming = true;
      document.dispatchEvent(new Event('visibilitychange'));
      resuming = false;
    }
    setTimeout(() => {
      returnToTab();
      setInterval(returnToTab, 10000);
    }, 1400);
  });
}

function overview() {
  return fs.readFileSync(path.join(root, 'index.html'), 'utf8')
    .replace('<head>', '<head><script src="/preview-bootstrap.js"></script>')
    .replace(/<dialog id="collector-dialog"[\s\S]*?<\/dialog>/, '')
    .replace(/<script src="collector-control\.js[^"]*"><\/script>/, '')
    .replace('id="restart-dongle"', 'id="restart-dongle" disabled hidden');
}

const lastReading = Math.floor(Date.now() / 1000) - 240;
function energy(scenario) {
  const now = Math.floor(Date.now() / 1000);
  const vpn = scenario === 'vpn', dongle = scenario === 'dongle';
  const stale = vpn || dongle;
  const check = state => ({ state, checked_at: now });
  return {
    generated_at: now, updated_at: stale ? lastReading : now - 1,
    status: stale ? 'stale' : 'live', mode: 'Off-Grid',
    health: { version: 1, checks: {
      vpn: check(vpn ? 'down' : 'up'), collector: check('up'),
      dongle: check(vpn ? 'unknown' : dongle ? 'down' : 'up'),
      inverter: check(stale ? 'stale' : 'up'),
    } },
    values: {
      soc: 74, grid: 0, grid_voltage: 232.4, grid_house: 0, grid_battery: 0,
      load: 968, load_current: 4.5, solar_house: 968, battery_house: 0,
      battery: 1240, battery_voltage: 53.8, battery_current: 23, solar_battery: 1240,
      pv: 2208, pv_voltage: 319.2, pv_current: 8,
      pv1_power: 1277, pv1_voltage: 319.2, pv1_current: 4,
      pv2_power: 931, pv2_voltage: 232.8, pv2_current: 4,
    },
    charging_routing: { solar_active: true, mains_active: false, persistent: false },
  };
}

function trends() {
  const today = athensDay(), seconds = 86400;
  const metric = kwh => ({ kwh, seconds });
  const days = Array.from({ length: 60 }, (_, i) => {
    const load = 18 + 2 * Math.cos(i / 3), pv = 15 + 3 * Math.sin(i / 2);
    return {
      day: shiftDate(today, i - 60), seconds,
      totals: { load: metric(load), pv: metric(pv), grid: metric(load - pv + 2),
        battery: metric(7), battery_charged: metric(9) },
      soc: { minimum: 25, maximum: Math.round(82 + 10 * Math.sin(i / 2)), seconds },
    };
  });
  return { version: 1, completed_before: today, days };
}

http.createServer((request, response) => {
  response.setHeader('Cache-Control', 'no-store');
  response.setHeader('X-Content-Type-Options', 'nosniff');
  response.setHeader('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; form-action 'none'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'");
  const send = (status, type, body) => {
    response.writeHead(status, { 'Content-Type': type });
    response.end(body);
  };
  const json = payload => send(200, 'application/json', JSON.stringify(payload));
  if (request.headers.host !== host + ':' + port) return send(403, 'text/plain', 'Loopback only');
  if (request.method !== 'GET') return send(405, 'text/plain', 'GET only');
  const route = request.url.split('?')[0];
  if (route === '/' || route === '/index.html') return send(200, 'text/html; charset=utf-8', overview());
  if (route === '/preview-bootstrap.js') return send(200, 'text/javascript', '(' + setupPreview + ')();');
  if (route === '/api/energy') {
    const scenario = request.headers['x-preview-scenario'] || new URL(request.url, origin).searchParams.get('scenario');
    if (request.headers['x-preview-resume'] === '1') {
      const timer = setTimeout(() => json(energy(scenario)), 5500);
      response.on('close', () => clearTimeout(timer));
      return;
    }
    return json(energy(scenario));
  }
  if (route === '/reports/index.json') return json({ schema_version: 2, reports: [] });
  if (route === '/history/index.json') return json({ days: [], energy_summary: { trends: trends() } });
  const name = route.slice(1);
  if (assets.has(name)) return send(200, mime[path.extname(name)], fs.readFileSync(path.join(root, name)));
  send(404, 'text/plain', 'Overview preview only');
}).listen(port, host, () => console.log('Overview preview at ' + origin + '/?scenario=refresh'));
