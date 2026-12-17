// Standalone Chromium regression. No browser request leaves Playwright.
'use strict';
const assert = require('node:assert/strict');
const { randomBytes } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.join(__dirname, '..');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const config = read('deploy/nginx.conf.example').replaceAll('\r\n', '\n');
const gr = 'home.shin1gamix.gr';
const com = 'home.shin1gamix.com';
const pages = ['/', '/index.html', '/history.html', '/management.html'];

// Model only the shipped map. The loopback Nginx suite tests native evaluation.
const map = config.match(/map "\$host:\$status:\$uri:\$sent_http_content_type:\$http_range" \$homeenergy_script_nonce \{\s*default "";\s*"~([^"]+)" "([^"]+)";\s*\}/);
assert.ok(map, 'Expected one scoped nonce rule and an empty default');
const scope = new RegExp(map[1]);
assert.equal(map[2], " 'nonce-$request_id'");
const policies = [...config.matchAll(/add_header Content-Security-Policy "([^"]+)" always;/g)];
assert.equal(policies.length, 1);
const template = policies[0][1];
const original = template.replace('$homeenergy_script_nonce', '');
assert.equal(original.split('; ')[1], "script-src 'self'");

function policy(host, uri, status = 200, mime = 'text/html', range = '') {
  const match = scope.test([host, status, uri, mime, range].join(':'));
  const suffix = match ? map[2].replace('$request_id', randomBytes(16).toString('hex')) : '';
  return template.replace('$homeenergy_script_nonce', suffix);
}

function checkScope() {
  for (const uri of pages) {
    for (const host of [com, 'other.shin1gamix.gr', gr + '.invalid']) assert.equal(policy(host, uri), original);
    for (const status of [206, 301, 304, 403, 404, 412, 416, 500]) assert.equal(policy(gr, uri, status), original);
    for (const mime of ['text/html', 'text/html; charset=utf-8']) {
      assert.equal(policy(gr, uri, 200, mime, 'bytes=0-6'), original);
    }
    assert.equal(policy(gr, uri, 200, 'application/json'), original);
    assert.match(policy(gr, uri, 200, 'text/html; charset=utf-8'), /'nonce-[a-f0-9]{32}'/);
  }
  for (const uri of ['/api/energy', '/api/management/session', '/history/index.json',
    '/reports/index.json', '/404.html', '/management.js', '/management.css', '/nested/index.html']) {
    assert.equal(policy(gr, uri), original);
  }
}

// Only this synthetic bootstrap imitates Cloudflare. No Cloudflare code is loaded.
function probes(header, previous) {
  const nonce = header.match(/'nonce-([a-f0-9]{32})'/)?.[1];
  const blocked = ['', ' nonce="incorrect"', ' nonce="' + previous + '"'];
  const controls = blocked.map(attr => '<script' + attr + '>window.rejectedRan=true</script>').join('')
    + '<script src="https://outside.test/reject.js"></script>';
  if (!nonce) return controls;
  return controls + '<script nonce="' + nonce + '">const probe=document.createElement("script");'
    + 'probe.src="/nonce-probe.js";document.head.append(probe)</script>';
}

async function run() {
  checkScope();
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE });
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' });
    page.setDefaultTimeout(5000);
    const errors = [];
    const seen = new Set();
    let previous = randomBytes(16).toString('hex');
    let loaded = 0;
    page.on('pageerror', error => errors.push(error.message));
    await page.addInitScript(() => {
      window.violations = [];
      document.addEventListener('securitypolicyviolation', event => {
        window.violations.push([event.effectiveDirective, event.blockedURI]);
      });
    });
    await page.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      const uri = url.pathname;
      if (request.method() !== 'GET' || !['gr.test', 'com.test'].includes(url.host)) {
        errors.push('Unexpected request outside the fixture');
        return route.abort();
      }
      if (pages.includes(uri)) {
        const host = url.host === 'gr.test' ? gr : com;
        const header = policy(host, uri);
        const html = read(uri === '/' ? 'index.html' : uri.slice(1));
        const body = html.replace('</body>', probes(header, previous) + '</body>');
        return route.fulfill({ contentType: 'text/html', body, headers: {
          'Content-Security-Policy': header, 'Cache-Control': 'no-store, max-age=0',
        } });
      }
      if (uri === '/nonce-probe.js') {
        loaded++;
        return route.fulfill({ contentType: 'application/javascript', body: 'window.acceptedRan=true' });
      }
      if (uri === '/api/management/session') return route.fulfill({ json: { authenticated: false } });
      if (uri === '/api/energy') return route.fulfill({ json: { status: 'unavailable' } });
      if (uri === '/reports/index.json') return route.fulfill({ json: { reports: [] } });
      if (uri === '/history/index.json') return route.fulfill({ json: { days: [] } });
      if (/^\/(?:[\w-]+\.(?:js|css)|themes\/(?:[\w-]+\/)*[\w-]+\.(?:js|css)|assets\/solar-home\.webp)$/.test(uri)) {
        return route.fulfill({ path: path.join(root, uri.slice(1)) });
      }
      errors.push('Unexpected local route ' + uri);
      return route.abort();
    });

    for (const width of [1440, 393]) {
      await page.setViewportSize({ width, height: 900 });
      for (const domain of ['gr.test', 'com.test']) {
        for (const uri of pages) {
          const enabled = domain === 'gr.test';
          const response = await page.goto('https://' + domain + uri);
          const header = await response.headerValue('content-security-policy');
          if (enabled) {
            const nonce = header.match(/'nonce-([a-f0-9]{32})'/)[1];
            assert.equal(header, original.replace("script-src 'self';", "script-src 'self' 'nonce-" + nonce + "';"));
            assert.ok(!seen.has(nonce));
            seen.add(nonce);
            previous = nonce;
          } else {
            assert.equal(header, original);
          }
          await page.waitForFunction(() => window.violations.length >= 4);
          const outcome = await page.evaluate(() => [!!window.acceptedRan, !!window.rejectedRan, window.violations]);
          assert.deepEqual(outcome.slice(0, 2), [enabled, false]);
          assert.deepEqual(outcome[2].sort(), [
            ['script-src-elem', 'https://outside.test/reject.js'],
            ...Array(3).fill(['script-src-elem', 'inline']),
          ]);
          if (uri === '/management.html') await page.locator('#username').waitFor();
          const before = await page.locator('html').getAttribute('data-theme');
          await page.locator('header .theme-toggle').click();
          assert.equal(await page.locator('html').getAttribute('data-theme'), before === 'dark' ? 'light' : 'dark');
          assert.deepEqual(errors, []);
        }
      }
      console.log(width + 'px: both hosts passed on /, /index.html, /history.html and /management.html');
    }
    assert.equal(loaded, 8);
    console.log('8 matching bootstraps ran, 48 unauthorized inline probes and 16 outside scripts blocked.');
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
