'use strict';

// Exercise the real form with a controlled browser clock and in-memory sign-in results.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE });
  try {
    const origin = 'https://management.test';
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const { origin: host, pathname } = new URL(route.request().url());
      if (host !== origin || route.request().method() !== 'GET' ||
          !/^\/(?:management\.html|[\w-]+\.(?:css|js)|assets\/solar-home\.webp)$/.test(pathname)) {
        errors.push('Unexpected request to ' + pathname);
        return route.abort();
      }
      return route.fulfill({ path: path.join(__dirname, '..', pathname.slice(1)) });
    });
    await page.clock.install({ time: new Date('2026-12-01T10:00:00Z') });
    await page.clock.pauseAt(new Date('2026-12-01T10:00:01Z'));
    await page.addInitScript(() => {
      localStorage.setItem('homeenergy-language', 'en');
      window.attempts = 0;
      window.fetch = async (url, options) => {
        if (url === '/api/management/session') return Response.json({ authenticated: false });
        if (url !== '/api/management/login') throw new Error('Unexpected request');
        window.attempts++;
        return new Promise((resolve, reject) => {
          window.respond = (status, data) => resolve(Response.json(data, { status }));
          options.signal.addEventListener('abort', () => reject(options.signal.reason));
        });
      };
    });
    await page.goto(origin + '/management.html');
    const dialog = page.locator('#signin-status');
    const state = () => dialog.evaluate(el => el.open ? el.dataset.state : 'closed');
    async function reply(status, data) {
      await page.evaluate(([code, body]) => window.respond(code, body), [status, data]);
      await page.locator('#signin-status[data-state=pending]').waitFor({ state: 'detached', timeout: 1500 });
    }
    const submit = () => page.evaluate(() => {
      document.getElementById('username').value = 'demo';
      document.getElementById('password').value = 'demo-value-for-tests';
      document.getElementById('code').value = '123456';
      document.getElementById('login').requestSubmit();
    });
    assert.equal(await state(), 'closed');
    await submit();
    await submit();
    assert.equal(await page.evaluate(() => window.attempts), 1);
    await page.keyboard.press('Escape');
    await page.mouse.click(5, 5);
    await page.clock.runFor(3500);
    assert.equal(await state(), 'pending');
    assert.equal(await dialog.locator('button').count(), 0);
    await reply(429, { error: 'throttled' });
    assert.equal(await state(), 'denied');
    assert.match(await dialog.locator('p:visible').textContent(), /Too many attempts/);
    await page.clock.runFor(1999);
    assert.equal(await state(), 'denied');
    await page.clock.runFor(1);
    assert.equal(await state(), 'closed');
    assert.match(await page.locator('#login-error').textContent(), /Too many attempts/);

    await submit();
    await reply(401, { error: 'credentials' });
    assert.equal(await state(), 'denied');
    assert.match(await dialog.locator('p:visible').textContent(), /new code/);
    await page.mouse.click(195, 422);
    assert.equal(await state(), 'denied');
    await page.mouse.click(5, 5);
    assert.equal(await state(), 'closed');
    assert.equal(await page.locator('#editor').isVisible(), false);

    await submit();
    await page.clock.runFor(14999);
    assert.equal(await state(), 'pending');
    await page.clock.runFor(1);
    assert.equal(await state(), 'unavailable');
    await page.keyboard.press('Escape');
    assert.equal(await state(), 'closed');
    assert.equal(await page.locator('#login-error').isVisible(), true);

    // Missing inverter readings do not invalidate an authenticated owner session.
    await submit();
    await reply(200, { authenticated: true, connected: false, idleRemaining: 900 });
    assert.equal(await state(), 'granted');
    await page.clock.runFor(2000);
    assert.equal(await state(), 'closed');
    assert.equal(await page.locator('#no-data').isVisible(), true);

    // The browser may have received the previous HTML just before the script changed.
    const markup = fs.readFileSync(path.join(__dirname, '..', 'management.html'), 'utf8');
    await page.route(origin + '/management.html', route => route.fulfill({
      contentType: 'text/html; charset=utf-8',
      body: markup.replace(/<dialog id="signin-status"[^]*?<\/dialog>/, '')
    }));
    await page.reload();
    assert.equal(await dialog.count(), 0);
    await submit();
    await reply(401, { error: 'credentials' });
    await page.locator('#login-error').waitFor({ state: 'visible', timeout: 1500 });
    await submit();
    await reply(200, { authenticated: true, connected: false, idleRemaining: 900 });
    await page.locator('#no-data').waitFor({ state: 'visible', timeout: 1500 });
    assert.deepEqual(errors, []);
    console.log('Management sign-in timing, dismissal, duplicate submission, failures and offline settings passed.');
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
