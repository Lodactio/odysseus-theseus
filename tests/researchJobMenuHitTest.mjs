/**
 * Chromium regression: a Deep Research History card kebab must remain
 * hit-testable when the card uses content-visibility:auto.
 */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const ROOT = path.resolve(import.meta.dirname, '..');
const CSS_FILES = fs.readdirSync(path.join(ROOT, 'static/css'))
  .filter((name) => name.endsWith('.css'))
  .sort();

function startServer() {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    if (url.pathname === '/research-menu-fixture.html') {
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
      res.end(FIXTURE);
      return;
    }
    const filePath = path.join(ROOT, decodeURIComponent(url.pathname));
    if (!filePath.startsWith(ROOT) || !fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      res.writeHead(404);
      res.end('missing');
      return;
    }
    const ext = path.extname(filePath);
    const type = ext === '.js' ? 'text/javascript; charset=utf-8'
      : ext === '.css' ? 'text/css; charset=utf-8'
      : 'application/octet-stream';
    res.writeHead(200, { 'content-type': type });
    fs.createReadStream(filePath).pipe(res);
  });
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

const FIXTURE = `<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  ${CSS_FILES.map((name) => `<link rel="stylesheet" href="/static/css/${name}">`).join('\n  ')}
  <style>
    body { margin: 0; background: var(--bg); color: var(--fg); }
    #research-overlay { position: fixed; inset: 40px; }
    #research-past-list { height: 280px !important; overflow: auto !important; display: block !important; }
    .research-job-card { min-height: 72px; }
  </style>
</head>
<body>
  <div id="research-overlay" class="research-overlay">
    <div id="research-pane">
      <div id="research-past-list" class="doclib-grid memory-list research-jobs-list">
        <div class="doclib-card memory-item research-job-card done" data-job-id="hist-1">
          <div class="research-job-header">
            <span class="research-job-query">History card under content-visibility</span>
            <div class="research-job-overflow">
              <button type="button" class="research-job-action research-job-more" aria-haspopup="menu" aria-expanded="false">...</button>
              <div class="dropdown session-dropdown-menu research-job-menu" role="menu" hidden>
                <button type="button" role="menuitem" data-menu-action="copy" class="dropdown-item-compact"><span>Copy report</span></button>
                <button type="button" role="menuitem" data-menu-action="dismiss" class="dropdown-item-compact"><span>Hide from list</span></button>
                <button type="button" role="menuitem" data-menu-action="delete" class="dropdown-item-compact"><span>Delete from disk</span></button>
              </div>
            </div>
          </div>
        </div>
        <div style="height: 480px; min-height: 480px;"></div>
      </div>
    </div>
  </div>
  <script type="module">
    import { openPortalMenu } from '/static/js/shared/ui/portalMenu.js';
    const wrap = document.querySelector('.research-job-overflow');
    const button = wrap.querySelector('.research-job-more');
    const menu = wrap.querySelector('.research-job-menu');
    const list = document.getElementById('research-past-list');
    let closeMenu = () => {};
    button.addEventListener('click', () => {
      if (wrap.classList.contains('open')) {
        closeMenu();
        return;
      }
      wrap.classList.add('open');
      button.setAttribute('aria-expanded', 'true');
      const opened = openPortalMenu({
        menu,
        anchor: button,
        restoreParent: wrap,
        scrollContainers: [list],
        onClose: () => {
          wrap.classList.remove('open');
          button.setAttribute('aria-expanded', 'false');
        },
      });
      closeMenu = opened.programmatic;
      menu._dismiss = closeMenu;
    });
  </script>
</body>
</html>`;

async function hitTestItems(page) {
  return page.evaluate(() => {
    const items = [...document.querySelectorAll('.research-job-menu [role="menuitem"]')];
    return items.map((item) => {
      const rect = item.getBoundingClientRect();
      const x = rect.left + rect.width / 2;
      const y = rect.top + rect.height / 2;
      const hit = document.elementFromPoint(x, y);
      return {
        label: item.textContent.trim(),
        visible: rect.width > 0 && rect.height > 0 && getComputedStyle(item).visibility !== 'hidden',
        hit: !!(hit && (hit === item || item.contains(hit))),
        parentBody: item.closest('.research-job-menu')?.parentElement === document.body,
      };
    });
  });
}

const server = await startServer();
const { port } = server.address();
const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || process.env.CHROME_PATH || undefined,
});
const page = await browser.newPage({ viewport: { width: 900, height: 700 } });
const screenshotPath = process.env.RESEARCH_MENU_SCREENSHOT || '';
try {
  await page.goto(`http://127.0.0.1:${port}/research-menu-fixture.html`);
  const visibility = await page.evaluate(() => getComputedStyle(document.querySelector('.research-job-card')).contentVisibility);
  assert.equal(visibility, 'auto', 'history card must keep content-visibility:auto');

  await page.click('.research-job-more');
  await page.waitForTimeout(30);
  const opened = await hitTestItems(page);
  assert.equal(opened.length, 3);
  for (const item of opened) {
    assert.equal(item.visible, true, `${item.label} should be visible`);
    assert.equal(item.hit, true, `${item.label} should be hit-testable`);
    assert.equal(item.parentBody, true, 'menu should portal to document.body');
  }
  if (screenshotPath) await page.screenshot({ path: screenshotPath, fullPage: true });

  await page.evaluate(async () => {
    const { dismissTopMenu } = await import('/static/js/escMenuStack.js');
    dismissTopMenu();
  });
  assert.equal(await page.evaluate(() => document.querySelector('.research-job-menu').hidden), true);

  await page.click('.research-job-more');
  await page.waitForTimeout(20);
  await page.mouse.click(8, 8);
  await page.waitForTimeout(30);
  assert.equal(await page.evaluate(() => document.querySelector('.research-job-menu').hidden), true);

  await page.click('.research-job-more');
  await page.evaluate(() => { document.getElementById('research-past-list').scrollTop = 80; });
  await page.waitForTimeout(30);
  assert.equal(await page.evaluate(() => document.querySelector('.research-job-menu').hidden), true);

  console.log('research job menu hit-test passed');
} finally {
  await browser.close();
  server.close();
}
