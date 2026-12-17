'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const read = name => fs.readFileSync(path.join(__dirname, '..', name), 'utf8');

const pages = [
  { file: 'index.html', href: '/', label: 'Overview' },
  { file: 'history.html', href: 'history.html', label: 'History' },
  { file: 'management.html', href: 'management.html', label: 'Management' }
];
const sharedStyle = read('index.html').match(/interface\.css\?v=[\w-]+/)[0];
for (const { file, label: current } of pages) {
  const html = read(file);
  const nav = html.match(/<nav class="page-nav"[^>]*>([\s\S]*?)<\/nav>/)[1];
  const links = [...nav.matchAll(/<a ([^>]+)>([\s\S]*?)<\/a>/g)];
  assert.equal(links.length, pages.length);
  for (const [index, [, attributes, body]] of links.entries()) {
    const { label, href } = pages[index];
    assert.ok(attributes.includes(`href="${href}"`), `${file} links to ${label}`);
    assert.equal(attributes.includes('aria-current="page"'), label === current);
    assert.doesNotMatch(attributes, /data-i18n/, 'Translation must not remove the icon');
    assert.ok(body.includes(`<span data-i18n="${label}">${label}</span>`));
    assert.match(body, /<svg class="page-nav-icon"[^>]*aria-hidden="true"[^>]*focusable="false"/);
  }
  assert.ok(html.includes(`href="${sharedStyle}"`), `${file} shares the navigation stylesheet`);
}
const css = read('interface.css');
assert.match(css, /html \.dashboard \.page-nav a \{[^}]*min-height: 48px/);
assert.match(css, /html \.dashboard \.page-nav a:not\(\[aria-current\]\):hover \{ background: transparent;/);
assert.match(css, /html \.dashboard \.page-nav a\[aria-current=page\] \{ background: transparent;/);
assert.match(css, /html \.dashboard \.page-nav a:focus-visible \{ outline: 2px solid var\(--theme-focus\)/);
assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{\s*html \.dashboard \.page-nav a, \.page-nav a::after \{ transition: none;/);
assert.match(css, /html \.dashboard \.page-nav a \{ flex: 1; padding: 12px; font-size: 14px;/);
assert.match(css, /\.dashboard > header \.page-nav \{ order: 3; width: 100%/, 'Navigation occupies its own row on tablets');
assert.match(css, /@media \(max-width: 500px\) \{[^@]*\.page-nav a \{ flex-direction: column;/, 'Phones stack icons above labels');
console.log('Page navigation: native links, translated labels, decorative icons, hover/focus and reduced motion passed.');
