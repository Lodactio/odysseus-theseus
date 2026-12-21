/**
 * Behavioral coverage for the shared portal menu helper.
 * Serves the repository and drives Chromium so positioning uses real layout.
 */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const ROOT = path.resolve(import.meta.dirname, '..');
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
};

function startServer() {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    const filePath = path.join(ROOT, decodeURIComponent(url.pathname));
    if (!filePath.startsWith(ROOT) || !fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      res.writeHead(404);
      res.end('missing');
      return;
    }
    res.writeHead(200, { 'content-type': MIME[path.extname(filePath)] || 'application/octet-stream' });
    fs.createReadStream(filePath).pipe(res);
  });
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

const PAGE = `<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    html, body { margin: 0; height: 100%; }
    #anchor { position: absolute; width: 32px; height: 32px; }
    #menu { min-width: 120px; padding: 4px; background: #222; color: #fff; }
    #menu button { display: block; width: 100%; }
    #scroller { height: 80px; overflow: auto; }
    #scroller .pad { height: 240px; }
  </style>
</head>
<body>
  <button id="anchor" type="button">More</button>
  <div id="home">
    <div id="menu" hidden>
      <button type="button" role="menuitem">Copy</button>
      <button type="button" role="menuitem">Delete</button>
    </div>
  </div>
  <div id="scroller"><div class="pad"></div></div>
  <button id="outside" type="button">Outside</button>
</body>
</html>`;

async function withPage(run) {
  const server = await startServer();
  const { port } = server.address();
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || process.env.CHROME_PATH || undefined,
  });
  const page = await browser.newPage({ viewport: { width: 800, height: 600 } });
  try {
    await page.route('**/portal-menu-fixture.html', (route) => {
      route.fulfill({ status: 200, contentType: 'text/html', body: PAGE });
    });
    await page.goto(`http://127.0.0.1:${port}/portal-menu-fixture.html`);
    await run(page, port);
  } finally {
    await browser.close();
    server.close();
  }
}

async function openMenu(page, options = {}) {
  return page.evaluate(async (opts) => {
    const { openPortalMenu, ANCHOR_GAP } = await import('/static/js/shared/ui/portalMenu.js');
    const { topPortalZ } = await import('/static/js/toolWindowZOrder.js');
    const menu = document.getElementById('menu');
    const anchor = document.getElementById('anchor');
    const home = document.getElementById('home');
    anchor.style.left = `${opts.left ?? 700}px`;
    anchor.style.top = `${opts.top ?? 40}px`;
    const scroller = document.getElementById('scroller');
    window.__portalFocus = [];
    const originalFocus = anchor.focus.bind(anchor);
    anchor.focus = () => { window.__portalFocus.push('anchor'); originalFocus(); };
    const close = openPortalMenu({
      menu,
      anchor,
      restoreParent: opts.restoreParent === false ? undefined : home,
      scrollContainers: opts.scroll ? [scroller] : [],
      restoreFocusOnUserDismiss: true,
    });
    window.__portalClose = close;
    const rect = menu.getBoundingClientRect();
    const anchorRect = anchor.getBoundingClientRect();
    return {
      gap: ANCHOR_GAP,
      zIndex: menu.style.zIndex,
      expectedZ: String(topPortalZ()),
      parent: menu.parentElement === document.body,
      top: rect.top,
      left: rect.left,
      right: rect.right,
      bottom: rect.bottom,
      anchorBottom: anchorRect.bottom,
      anchorTop: anchorRect.top,
      anchorRight: anchorRect.right,
      width: rect.width,
      height: rect.height,
      hidden: menu.hidden,
      display: menu.style.display,
    };
  }, options);
}

await withPage(async (page) => {
  const opened = await openMenu(page, { left: 700, top: 40 });
  assert.equal(opened.gap, 4);
  assert.equal(opened.parent, true);
  assert.equal(opened.hidden, false);
  assert.equal(opened.zIndex, opened.expectedZ);
  assert.ok(Math.abs(opened.top - (opened.anchorBottom + 4)) <= 1, `top ${opened.top} vs ${opened.anchorBottom + 4}`);
  assert.ok(opened.right <= 800 - 6 + 1);
  assert.ok(opened.left >= 6 - 1);

  await page.click('#menu button');
  const stillOpen = await page.evaluate(() => document.getElementById('menu').parentElement === document.body);
  assert.equal(stillOpen, true, 'inside click must keep the menu open');

  await page.evaluate(() => window.__portalClose.programmatic());
  const afterProgrammatic = await page.evaluate(() => ({
    parentHome: document.getElementById('menu').parentElement.id === 'home',
    hidden: document.getElementById('menu').hidden,
    focus: window.__portalFocus.slice(),
  }));
  assert.equal(afterProgrammatic.parentHome, true);
  assert.equal(afterProgrammatic.hidden, true);
  assert.deepEqual(afterProgrammatic.focus, [], 'programmatic close must not steal focus');
});

await withPage(async (page) => {
  await openMenu(page, { left: 40, top: 540 });
  const flipped = await page.evaluate(() => {
    const menu = document.getElementById('menu').getBoundingClientRect();
    const anchor = document.getElementById('anchor').getBoundingClientRect();
    return { menuBottom: menu.bottom, menuTop: menu.top, anchorTop: anchor.top, height: menu.height };
  });
  assert.ok(flipped.menuBottom <= flipped.anchorTop - 3, 'menu should flip above a bottom-edge anchor');

  await page.evaluate(() => window.__portalClose.programmatic());
  await openMenu(page, { left: 2, top: 40 });
  const clamped = await page.evaluate(() => document.getElementById('menu').getBoundingClientRect().left);
  assert.ok(clamped >= 6 - 0.5, `left edge should clamp, got ${clamped}`);
});

await withPage(async (page) => {
  await openMenu(page, { left: 700, top: 40, scroll: true });
  await page.evaluate(() => { document.getElementById('scroller').scrollTop = 40; });
  await page.waitForTimeout(50);
  const afterScroll = await page.evaluate(() => document.getElementById('menu').hidden);
  assert.equal(afterScroll, true, 'scroll should dismiss the menu');
});

await withPage(async (page) => {
  await openMenu(page, { left: 700, top: 40 });
  await page.waitForTimeout(20);
  await page.click('#outside');
  const afterOutside = await page.evaluate(() => ({
    hidden: document.getElementById('menu').hidden,
    focus: window.__portalFocus.slice(),
  }));
  assert.equal(afterOutside.hidden, true);
  assert.ok(afterOutside.focus.includes('anchor'), 'outside click should restore focus');
});

await withPage(async (page) => {
  await openMenu(page, { left: 700, top: 40 });
  await page.evaluate(async () => {
    const { dismissTopMenu } = await import('/static/js/escMenuStack.js');
    dismissTopMenu();
  });
  const afterEscape = await page.evaluate(() => ({
    hidden: document.getElementById('menu').hidden,
    home: document.getElementById('menu').parentElement.id === 'home',
    focus: window.__portalFocus.slice(),
  }));
  assert.equal(afterEscape.hidden, true);
  assert.equal(afterEscape.home, true);
  assert.ok(afterEscape.focus.includes('anchor'), 'Escape should restore focus');
});

console.log('portalMenu tests passed');
