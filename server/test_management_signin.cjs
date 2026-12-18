'use strict';

// Exercise the real form with controlled time for deadlines and real touch input for retries.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const origin = 'https://management.test';
const viewport = { width: 390, height: 844 };
const sample = { username: 'demo', password: 'demo-value-for-tests', code: '123456' };

async function openForm(browser, mobile) {
  const page = await browser.newPage({ viewport, isMobile: mobile, hasTouch: mobile, serviceWorkers: 'block' });
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.name));
  page.on('console', message => {
    if (['error', 'warning'].includes(message.type())) errors.push('console ' + message.type());
  });
  await page.route('**/*', route => {
    const { origin: host, pathname } = new URL(route.request().url());
    if (host !== origin || route.request().method() !== 'GET' ||
        !/^\/(?:management\.html|[\w-]+\.(?:css|js)|assets\/solar-home\.webp)$/.test(pathname)) {
      errors.push('Unexpected request blocked');
      return route.abort();
    }
    return route.fulfill({ path: path.join(__dirname, '..', pathname.slice(1)) });
  });
  if (!mobile) {
    await page.clock.install({ time: new Date('2026-12-01T10:00:00Z') });
    await page.clock.pauseAt(new Date('2026-12-01T10:00:01Z'));
  }
  await page.addInitScript(() => {
    localStorage.setItem('homeenergy-language', 'en');
    localStorage.setItem('homeenergy-theme', 'light');
    window.attempts = 0;
    window.fetch = async (url, options) => {
      if (url === '/api/management/session') return Response.json({ authenticated: false });
      if (url !== '/api/management/login') throw new Error('Unexpected request');
      window.attempts++;
      return new Promise((resolve, reject) => {
        window.respond = (status, data) => {
          delete window.respond;
          resolve(Response.json(data, { status }));
        };
        options.signal.addEventListener('abort', () => {
          delete window.respond;
          reject(options.signal.reason);
        }, { once: true });
      });
    };
  });
  await page.goto(origin + '/management.html');
  await page.locator('#signin').waitFor();
  assert.equal(page.url(), origin + '/management.html');
  assert.match(await page.title(), /Home Energy/);
  async function reply(status, data) {
    await page.evaluate(([code, body]) => window.respond(code, body), [status, data]);
    await page.locator('#signin-status[data-state=pending]').waitFor({ state: 'detached', timeout: 1500 });
  }
  return { page, errors, reply };
}

// Run in the browser. Keep only the last few control events, never input values or key presses.
function monitorSignIn() {
  const trace = window.signInTrace = { taps: 0, submits: 0, closes: 0, events: [] };
  for (const type of ['pointerdown', 'click', 'focusin', 'input', 'invalid', 'submit', 'close']) {
    document.addEventListener(type, event => {
      const target = event.target.closest('button, input, dialog, form, h1');
      if (!target) return;
      if (type === 'pointerdown' && target.id === 'submit-login' && event.pointerType === 'touch') trace.taps++;
      if (type === 'submit' && target.id === 'login') trace.submits++;
      if (type === 'close' && target.id === 'signin-status') trace.closes++;
      trace.events.push({
        ms: Math.round(performance.now()), type, control: target.id || target.localName, pointer: event.pointerType
      });
      if (trace.events.length > 24) trace.events.shift();
    }, true);
  }
}

function mobileDiagnostics() {
  const dialog = document.getElementById('signin-status');
  const fields = {};
  for (const field of document.querySelectorAll('#login input')) {
    fields[field.id] = { filled: Boolean(field.value), valid: field.validity.valid };
  }
  return {
    language: document.documentElement.lang, theme: document.documentElement.dataset.theme,
    focus: document.activeElement?.id || document.activeElement?.localName, fields,
    submitDisabled: document.getElementById('submit-login')?.disabled,
    loginError: Boolean(document.querySelector('#login-error:not([hidden])')),
    dialog: {
      open: dialog?.open, state: dialog?.dataset.state,
      visible: Boolean(dialog?.getClientRects().length) && getComputedStyle(dialog).visibility === 'visible',
      card: dialog?.querySelector('.auth-state:not([hidden])')?.dataset.state
    },
    requests: window.attempts, awaitingReply: typeof window.respond === 'function', ...window.signInTrace
  };
}

async function testMobileRetries({ page, errors, reply }) {
  await page.evaluate(monitorSignIn);
  const dialog = page.locator('#signin-status');
  const waitForCard = state => page.locator(
    '#signin-status:modal[data-state="' + state + '"] .auth-state[data-state="' + state + '"]:visible'
  ).waitFor({ timeout: 2400 });
  let attempt = 0;
  let step;

  async function attemptSignIn(result, status, body, autoClose = false) {
    attempt++;
    for (const [field, value] of Object.entries(sample)) {
      step = result + ' / fill ' + field;
      await page.locator('#' + field).fill(value);
    }
    step = result + ' / check fields before tap';
    const incorrect = await page.evaluate(expected => Object.keys(expected).filter(id => {
      const input = document.getElementById(id);
      return input.value !== expected[id] || !input.validity.valid;
    }), sample);
    if (incorrect.length) {
      step += ' / mismatched fields ' + incorrect.join(', ');
      throw new Error('Fields changed during entry');
    }
    step = result + ' / tap Sign in';
    await page.locator('#submit-login').tap();
    step = result + ' / wait for verification';
    await waitForCard('pending');
    const counts = await page.evaluate(() => [window.signInTrace.taps, window.signInTrace.submits, window.attempts]);
    assert.deepEqual(counts, [attempt, attempt, attempt]);
    step = result + ' / show result';
    await reply(status, body);
    await waitForCard(result);
    step = result + ' / ' + (autoClose ? 'automatic dismissal' : 'outside tap');
    if (!autoClose) await page.touchscreen.tap(6, 10);
    await dialog.waitFor({ state: 'hidden', timeout: autoClose ? 3000 : 1000 });

    // The dialog can be hidden before its queued close handler restores focus.
    const target = result === 'granted' ? '#editor h1' : '#username';
    step = result + ' / wait for close and focus on ' + target;
    await page.waitForFunction(([count, selector]) => {
      return window.signInTrace.closes === count && document.activeElement === document.querySelector(selector);
    }, [attempt, target], { timeout: 1500 });
    assert.equal(await page.locator(result === 'granted' ? '#no-data' : '#login-error').isVisible(), true);
    assert.equal(await page.evaluate(() => window.attempts), attempt);
  }

  try {
    for (const language of ['en', 'el', 'ru']) {
      step = 'select language ' + language;
      if (language !== 'en') {
        await page.locator('.language-control button[aria-expanded]').tap();
        await page.locator('[data-language="' + language + '"]').tap();
      }
      for (const theme of ['light', 'dark']) {
        step = 'select theme ' + theme;
        if (await page.locator('html').getAttribute('data-theme') !== theme) {
          await page.locator('[data-theme-toggle]').tap();
        }
        assert.equal(await page.locator('html').getAttribute('lang'), language);
        assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
        await attemptSignIn('denied', 401, { error: 'credentials' });
        await attemptSignIn('unavailable', 503, { error: 'unavailable' });
        await attemptSignIn('granted', 200, { authenticated: true, connected: false, idleRemaining: 900 },
          language === 'en' && theme === 'dark');
        step = 'restore signed-out session';
        await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })));
        await page.locator('#signin').waitFor();
        assert.deepEqual(errors, []);
      }
    }
  } catch (error) {
    // Playwright action logs may include the argument to fill(). Report only safe context.
    const state = await page.evaluate(mobileDiagnostics).catch(() => ({ pageUnavailable: true }));
    console.error('Mobile sign-in failed', JSON.stringify({ step, attempt, viewport, errors, ...state }));
    throw new Error(step + ' failed (' + error.name + ')');
  }
  console.log('Mobile sign-in passed: 18 touch submissions, dismissal and focus in three languages and both themes.');
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE });
  try {
    const { page, errors, reply } = await openForm(browser, false);
    const dialog = page.locator('#signin-status');
    const state = () => dialog.evaluate(el => el.open ? el.dataset.state : 'closed');
    const submit = () => page.evaluate(values => {
      for (const [id, value] of Object.entries(values)) document.getElementById(id).value = value;
      document.getElementById('login').requestSubmit();
    }, sample);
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
    await page.close();
    await testMobileRetries(await openForm(browser, true));
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
