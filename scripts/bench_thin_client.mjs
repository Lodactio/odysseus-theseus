#!/usr/bin/env node
/**
 * Reusable Chromium performance, retry, and Service Worker upgrade benchmark
 * for the Odysseus-Theseus thin web client campaign (#241).
 *
 * Usage:
 *   node scripts/bench_thin_client.mjs [--runs=3] [--json]
 *
 * Serves static/ locally with gzip compression (when requested via
 * Accept-Encoding) so both compressed transfer bytes and uncompressed source
 * bytes are reported alongside deterministic request counts, input readiness,
 * long tasks (>50ms), failed-load retry, and SW cache upgrade checks.
 */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { execSync } from 'node:child_process';
import { createRequire } from 'node:module';

const ROOT = process.cwd();
const require = createRequire(path.join(ROOT, 'package.json'));
const { chromium } = require('playwright');

const runsArg = process.argv.find((a) => a.startsWith('--runs='));
const RUNS = Math.max(1, Number(runsArg ? runsArg.split('=')[1] : 3) || 3);

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
  '.ico': 'image/x-icon',
};
const COMPRESSIBLE = new Set(['.html', '.js', '.mjs', '.css', '.json', '.svg']);

function gitSha() {
  try { return execSync('git rev-parse --short HEAD', { cwd: ROOT, encoding: 'utf8' }).trim(); }
  catch { return 'unknown'; }
}

function median(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : Math.round((sorted[mid - 1] + sorted[mid]) / 2);
}

function summarize(samples) {
  const pick = (k) => samples.map((s) => s[k]).filter((v) => typeof v === 'number');
  const range = (k) => {
    const vals = pick(k);
    if (!vals.length) return null;
    return { min: Math.min(...vals), median: median(vals), max: Math.max(...vals) };
  };
  return {
    profile: samples[0]?.profile,
    runs: samples.length,
    jsRequestCount: range('jsRequestCount'),
    cookbookRequestCount: range('cookbookRequestCount'),
    jsUncompressedBytes: range('jsUncompressedBytes'),
    jsCompressedBytes: range('jsCompressedBytes'),
    inputReadyMs: range('inputReadyMs'),
    dclMs: range('dclMs'),
    loadMs: range('loadMs'),
    longTaskCount: range('longTaskCount'),
    longTaskTotalMs: range('longTaskTotalMs'),
    cookbookGlobalDefinedAtStartup: samples.some((s) => s.cookbookGlobalDefined),
    allInputsReady: samples.every((s) => s.inputReady),
  };
}

function startServer() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      const urlPath = (req.url || '/').split('?')[0];
      if (urlPath === '/api/auth/status') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ authenticated: true, user: 'bench', is_admin: true, privileges: {} }));
        return;
      }
      if (urlPath.startsWith('/api/')) {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: true, items: [], sessions: [], models: [], tasks: [], events: [], calendars: [] }));
        return;
      }
      const rel = urlPath === '/' ? 'static/index.html' : urlPath.replace(/^\/+/, '');
      const full = path.join(ROOT, rel);
      if (!full.startsWith(ROOT) || !fs.existsSync(full) || fs.statSync(full).isDirectory()) {
        res.writeHead(404);
        res.end('Not found');
        return;
      }
      const ext = path.extname(full);
      let raw = fs.readFileSync(full);
      if (ext === '.html') {
        raw = Buffer.from(raw.toString('utf8').replaceAll('{{CSP_NONCE}}', 'benchnonce'));
      }
      const headers = {
        'Content-Type': MIME[ext] || 'application/octet-stream',
        'X-Uncompressed-Length': String(raw.length),
      };
      const acceptsGzip = String(req.headers['accept-encoding'] || '').includes('gzip');
      if (acceptsGzip && COMPRESSIBLE.has(ext) && raw.length > 256) {
        const gz = zlib.gzipSync(raw, { level: 6 });
        headers['Content-Encoding'] = 'gzip';
        headers['Content-Length'] = String(gz.length);
        res.writeHead(200, headers);
        res.end(gz);
      } else {
        headers['Content-Length'] = String(raw.length);
        res.writeHead(200, headers);
        res.end(raw);
      }
    });
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      resolve({ server, url: `http://127.0.0.1:${addr.port}` });
    });
  });
}

async function measureOnce(browser, url, { name, viewport, cpuThrottle }) {
  const context = await browser.newContext({ viewport, serviceWorkers: 'block' });
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  if (cpuThrottle > 1) {
    await cdp.send('Emulation.setCPUThrottlingRate', { rate: cpuThrottle });
  }

  let jsRequestCount = 0;
  let cookbookRequestCount = 0;
  let jsUncompressedBytes = 0;
  let jsCompressedBytes = 0;

  page.on('response', (resp) => {
    const reqUrl = resp.url();
    if ((!reqUrl.includes('.js') && !reqUrl.includes('.mjs')) || reqUrl.includes('/api/')) return;
    const hdrs = resp.headers();
    const uncomp = Number(hdrs['x-uncompressed-length'] || hdrs['content-length'] || 0);
    const comp = Number(hdrs['content-length'] || uncomp);
    jsRequestCount += 1;
    jsUncompressedBytes += uncomp;
    jsCompressedBytes += comp;
    if (new URL(reqUrl).pathname.includes('/cookbook')) cookbookRequestCount += 1;
  });

  await page.addInitScript(() => {
    window.__longTasks = [];
    try {
      new PerformanceObserver((list) => {
        for (const e of list.getEntries()) {
          window.__longTasks.push(Math.round(e.duration));
        }
      }).observe({ type: 'longtask', buffered: true });
    } catch {}
  });

  const t0 = Date.now();
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 });
  const inputReady = await page.waitForSelector('#user-input, textarea', { state: 'attached', timeout: 15000 }).then(() => true).catch(() => false);
  const inputReadyMs = Date.now() - t0;
  await page.waitForLoadState('networkidle', { timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(250);

  const perf = await page.evaluate(() => {
    const nav = performance.getEntriesByType('navigation')[0];
    return {
      dclMs: nav ? Math.round(nav.domContentLoadedEventEnd) : null,
      loadMs: nav ? Math.round(nav.loadEventEnd) : null,
      longTaskCount: window.__longTasks.length,
      longTaskTotalMs: window.__longTasks.reduce((a, b) => a + b, 0),
      cookbookGlobalDefined: typeof window.cookbookModule !== 'undefined',
    };
  });

  await context.close();
  return {
    profile: name,
    jsRequestCount,
    cookbookRequestCount,
    jsUncompressedBytes,
    jsCompressedBytes,
    inputReady,
    inputReadyMs,
    ...perf,
  };
}

async function verifyFailedLoadRetry(browser, url) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, serviceWorkers: 'block' });
  const page = await context.newPage();
  let failOnce = true;
  await page.route('**/static/js/cookbook.js', (route) => {
    if (failOnce) {
      failOnce = false;
      return route.abort('failed');
    }
    return route.continue();
  });
  await page.goto(`${url}/static/js/panels.js?v=20260909movepicklayer1`, { waitUntil: 'load' });
  const result = await page.evaluate(async () => {
    const { loadPanel } = await import('/static/js/panels.js?v=20260909movepicklayer1');
    let firstFailed = false;
    try { await loadPanel('cookbook'); } catch { firstFailed = true; }
    try {
      const mod = await loadPanel('cookbook');
      return {
        firstFailed,
        secondSucceeded: Boolean(mod),
        hasOpen: typeof (mod?.default?.open || mod?.open) === 'function',
      };
    } catch (e) {
      return { firstFailed, secondSucceeded: false, error: String(e) };
    }
  });
  await context.close();
  return result;
}

async function verifySwUpgradeAndOffline(browser, url) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  await page.goto(`${url}/static/js/panels.js?v=20260909movepicklayer1`, { waitUntil: 'load' });

  const swSource = fs.readFileSync(path.join(ROOT, 'static/sw.js'), 'utf8');
  const expectedCache = swSource.match(/^const CACHE_NAME = '([^']+)';/m)?.[1] || null;
  // Seed legacy cache name to verify activation cleans it up.
  const result = await page.evaluate(async (expectedCacheName) => {
    await caches.open('odysseus-v1236-paste-provenance');
    const reg = await navigator.serviceWorker.register('/static/sw.js');
    await navigator.serviceWorker.ready;
    // Wait briefly for activate cleanup of legacy cache.
    await new Promise((r) => setTimeout(r, 800));
    const keys = await caches.keys();
    const activeCache = expectedCacheName && keys.includes(expectedCacheName) ? expectedCacheName : null;
    const legacyRemoved = !keys.includes('odysseus-v1236-paste-provenance');
    let cookbookCached = false;
    if (activeCache) {
      const cache = await caches.open(activeCache);
      cookbookCached = Boolean(await cache.match('/static/js/cookbook.js'));
    }
    return {
      registered: Boolean(reg),
      cachesAfterUpgrade: keys,
      activeCache,
      legacyRemoved,
      cookbookCached,
    };
  }, expectedCache);

  // Verify offline fetch of cookbook.js hits SW cache.
  await context.setOffline(true);
  const offlineOk = await page.evaluate(async () => {
    try {
      const r = await fetch('/static/js/cookbook.js');
      return r.ok;
    } catch {
      return false;
    }
  });
  await context.setOffline(false);
  await context.close();
  return { ...result, offlineCookbookFetchOk: offlineOk };
}

const { server, url } = await startServer();
const browser = await chromium.launch({ headless: true });
try {
  const desktopSamples = [];
  const mobileSamples = [];
  for (let i = 0; i < RUNS; i++) {
    desktopSamples.push(await measureOnce(browser, url, {
      name: 'desktop-1280x800',
      viewport: { width: 1280, height: 800 },
      cpuThrottle: 1,
    }));
    mobileSamples.push(await measureOnce(browser, url, {
      name: 'mobile-390x844-cpu4x',
      viewport: { width: 390, height: 844 },
      cpuThrottle: 4,
    }));
  }
  const retry = await verifyFailedLoadRetry(browser, url);
  const swUpgrade = await verifySwUpgradeAndOffline(browser, url);
  console.log(JSON.stringify({
    commit: gitSha(),
    cwd: ROOT,
    runs: RUNS,
    desktop: summarize(desktopSamples),
    mobile: summarize(mobileSamples),
    retry,
    swUpgrade,
  }, null, 2));
} finally {
  await browser.close();
  server.close();
}
