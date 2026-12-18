'use strict';

// Exercise the real Overview against controlled, in-memory responses and browser time.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const origin = 'https://overview.test';
const root = path.join(__dirname, '..');
async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin || route.request().method() !== 'GET') return route.abort();
      if (url.pathname === '/history/index.json') return route.fulfill({ json: { days: [] } });
      if (url.pathname === '/reports/index.json') return route.fulfill({ json: { schema_version: 2, reports: [] } });
      if (url.pathname === '/') return route.fulfill({ path: path.join(root, 'index.html') });
      if (/^\/(?:[\w-]+\.(?:js|css)|themes\/(?:[\w-]+\/)*[\w-]+\.(?:js|css)|assets\/solar-home\.webp)$/.test(url.pathname)) {
        return route.fulfill({ path: path.join(root, url.pathname.slice(1)) });
      }
      return route.fulfill({ status: 404 });
    });
    await page.clock.install({ time: new Date('2026-11-10T09:00:00Z') });
    await page.clock.pauseAt(new Date('2026-11-10T09:00:01Z'));
    await page.addInitScript(() => {
      const nativeFetch = window.fetch;
      window.reads = [];
      window.fetch = (url, options) => {
        if (url !== '/api/energy') return nativeFetch(url, options);
        return new Promise((resolve, reject) => {
          const read = { resolve, reject, signal: options.signal };
          window.reads.push(read);
          read.signal.addEventListener('abort', () => {
            if (!read.ignoreAbort) reject(read.signal.reason);
          });
        });
      };
    });
    await page.goto(origin);
    const visibility = hidden => page.evaluate(hidden => {
      Object.defineProperty(document, 'hidden', { configurable: true, value: hidden });
      document.dispatchEvent(new Event('visibilitychange'));
    }, hidden);
    const lifecycle = event => page.evaluate(event => {
      window.dispatchEvent(new PageTransitionEvent(event, { persisted: true }));
    }, event);
    const reply = (type = 'live', index = -1) => page.evaluate(([type, index]) => {
      const request = window.reads.at(index);
      if (type === 'failure') return request.reject(new TypeError('Network error'));
      const now = Date.now() / 1000;
      const check = state => ({ state, checked_at: now });
      const packet = {
        status: ['live', 'partial', 'frozen', 'oldExport'].includes(type) ? 'live' : 'stale',
        generated_at: type === 'oldExport' ? now - 21 : now,
        updated_at: ['live', 'partial', 'oldExport'].includes(type) ? now : now - 100,
        health: { version: 1, checks: {
          vpn: check(type === 'vpn' ? 'down' : 'up'), collector: check(type === 'collector' ? 'down' : 'up'),
          dongle: check(type === 'vpn' ? 'unknown' : type === 'dongle' ? 'down' : 'up'),
        } },
        values: { grid: 0, pv: 800, battery: 120, load: 680, soc: 51 }, mode: 'Off-Grid',
      };
      if (type === 'partial') { packet.status = 'partial'; packet.values.soc = null; }
      if (type === 'offline') packet.status = 'offline';
      request.resolve({ ok: type !== 'http', json: async () => type === 'invalid' ? {} : packet });
    }, [type, index]);
    const snapshot = () => page.evaluate(() => {
      const panel = document.querySelector('.connection-panel');
      return {
        status: document.body.dataset.connection, label: document.querySelector('#live-status').textContent,
        warning: panel.hidden ? null : panel.dataset.kind, count: window.reads.length,
        y: document.querySelector('.energy-scene').getBoundingClientRect().top,
        paused: document.body.classList.contains('paused'),
      };
    });
    const back = async () => { await visibility(true); await visibility(false); };

    await reply();
    const before = await snapshot();
    assert.equal(before.status, 'live');
    await visibility(true);
    await page.clock.fastForward(60000);
    assert.deepEqual(await snapshot(), before, 'Background timers do not fetch or announce a fault');
    await visibility(false);
    await lifecycle('pageshow');
    await page.clock.fastForward(5500);
    const checking = await snapshot();
    assert.equal(checking.count, before.count + 1, 'Only one request after overlapping return and poll events');
    assert.equal(checking.label, 'Refreshing…');
    assert.equal(checking.status, 'refreshing');
    assert.equal(checking.warning, null);
    assert.equal(checking.paused, true);
    assert.equal(checking.y, before.y, 'No banner or header layout shift');
    await reply();
    assert.equal((await snapshot()).paused, false);
    assert.equal((await snapshot()).status, 'live');

    // A canceled response can still finish parsing, even after another request starts.
    await back();
    const old = await page.evaluate(() => {
      window.reads.at(-1).ignoreAbort = true;
      return window.reads.length - 1;
    });
    await back();
    assert.ok(await page.evaluate(i => window.reads[i].signal.aborted, old));
    await reply('vpn', old);
    assert.equal((await snapshot()).status, 'refreshing');
    await reply();
    assert.equal((await snapshot()).warning, null);
    console.log('Hidden timers, foreground recheck, layout stability, cancellation and late replies passed.');

    const cases = {
      vpn: 'vpn_unreachable', dongle: 'dongle_unreachable', collector: 'collector_unavailable',
      frozen: 'inverter_stale', oldExport: 'unknown', offline: 'source_unavailable', partial: 'partial',
      failure: 'service_unavailable', invalid: 'service_unavailable', http: 'service_unavailable',
    };
    for (const [type, kind] of Object.entries(cases)) {
      await back();
      await reply(type);
      assert.equal((await snapshot()).warning, kind, type);
      await visibility(true);
      await page.clock.fastForward(120000);
      await visibility(false);
      assert.equal((await snapshot()).warning, kind, 'Preserve ' + kind + ' during recheck');
      await reply();
      assert.equal((await snapshot()).warning, null);
    }
    await lifecycle('pagehide');
    await page.clock.fastForward(60000);
    await lifecycle('pageshow');
    await page.clock.fastForward(7999);
    assert.equal((await snapshot()).status, 'refreshing');
    await page.clock.fastForward(1);
    assert.equal((await snapshot()).warning, 'service_unavailable', 'Eight-second timeout');
    await back();
    await reply();

    await back();
    await page.evaluate(() => {
      Object.defineProperty(navigator, 'onLine', { configurable: true, value: false });
      window.dispatchEvent(new Event('offline'));
    });
    assert.equal((await snapshot()).warning, 'viewer_offline');
    await page.evaluate(() => {
      delete navigator.onLine;
      window.dispatchEvent(new Event('online'));
    });
    await reply();
    assert.equal((await snapshot()).status, 'live');
    await page.clock.fastForward(21000);
    assert.equal((await snapshot()).warning, 'unknown', 'Foreground readings still expire normally');
    assert.deepEqual(errors, []);
    console.log('VPN, dongle, collector, frozen data, partial readings, timeout, errors, offline and recovery passed.');
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
