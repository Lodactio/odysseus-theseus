#!/usr/bin/env node
/**
 * Reusable controlled-inference running-app verification harness for group chat
 * orchestration, auth-enabled/disabled parity, participant isolation, and active
 * cancellation (#258 / #262).
 *
 * Usage:
 *   node scripts/verify_group_runtime.mjs
 *
 * Environment overrides:
 *   ODYSSEUS_TEST_PYTHON  Path to Python interpreter (defaults to venv/bin/python)
 */
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..');
const require = createRequire(import.meta.url);
const { chromium } = require(path.join(REPO_ROOT, 'node_modules/playwright'));
const localSignIn = require(path.join(REPO_ROOT, 'tests/helpers/localSignIn.cjs'));

const PYTHON =
  process.env.ODYSSEUS_TEST_PYTHON ||
  (fs.existsSync(path.join(REPO_ROOT, 'venv/bin/python'))
    ? path.join(REPO_ROOT, 'venv/bin/python')
    : 'python3');

const SLOW_MAX_TICKS = 40;

function startMockLLM() {
  const telemetry = {
    slowStreamStarted: false,
    slowStreamClosed: false,
    slowStreamFinished: false,
    slowTicksEmitted: 0,
    _settled: false,
    _closeResolvers: [],
    resetSlow() {
      this.slowStreamStarted = false;
      this.slowStreamClosed = false;
      this.slowStreamFinished = false;
      this.slowTicksEmitted = 0;
      this._settled = false;
      this._closeResolvers = [];
    },
    _notifySettled() {
      if (this._settled) return;
      this._settled = true;
      const resolvers = this._closeResolvers;
      this._closeResolvers = [];
      for (const resolve of resolvers) resolve(true);
    },
    waitForSlowClose(timeoutMs = 3000) {
      if (this._settled || this.slowStreamClosed || this.slowStreamFinished) {
        return Promise.resolve(true);
      }
      return new Promise((resolve) => {
        const onSettled = (settled) => {
          clearTimeout(timer);
          resolve(settled);
        };
        const timer = setTimeout(() => {
          const idx = this._closeResolvers.indexOf(onSettled);
          if (idx !== -1) this._closeResolvers.splice(idx, 1);
          resolve(false);
        }, timeoutMs);
        this._closeResolvers.push(onSettled);
      });
    },
  };

  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      if (req.url === '/v1/models' && req.method === 'GET') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            object: 'list',
            data: [
              { id: 'mock-a', object: 'model' },
              { id: 'mock-b', object: 'model' },
            ],
          }),
        );
        return;
      }
      if (req.url?.startsWith('/v1/chat/completions') && req.method === 'POST') {
        let body = '';
        req.on('data', (c) => (body += c));
        req.on('end', () => {
          const parsed = JSON.parse(body || '{}');
          const model = parsed.model || 'mock-a';
          const lastMsg = (parsed.messages || []).slice(-1)[0]?.content || '';
          const text = typeof lastMsg === 'string' ? lastMsg : JSON.stringify(lastMsg);
          const allText = JSON.stringify(parsed.messages || []);

          if (allText.includes('SLOW_CANCEL_TEST')) {
            telemetry.slowStreamStarted = true;
            res.writeHead(200, {
              'Content-Type': 'text/event-stream',
              'Cache-Control': 'no-cache',
            });
            let ticks = 0;
            let ended = false;
            const timer = setInterval(() => {
              if (ended || res.writableEnded || res.destroyed) {
                clearInterval(timer);
                return;
              }
              ticks += 1;
              telemetry.slowTicksEmitted = ticks;
              res.write(
                `data: ${JSON.stringify({
                  id: 'slow',
                  object: 'chat.completion.chunk',
                  model,
                  choices: [{ index: 0, delta: { content: `tick-${ticks} ` }, finish_reason: null }],
                })}\n\n`,
              );
              if (ticks >= SLOW_MAX_TICKS) {
                ended = true;
                clearInterval(timer);
                res.write('data: [DONE]\n\n');
                res.end();
              }
            }, 200);
            res.on('finish', () => {
              ended = true;
              clearInterval(timer);
              telemetry.slowStreamFinished = true;
              telemetry._notifySettled();
            });
            res.on('close', () => {
              ended = true;
              clearInterval(timer);
              if (!res.writableEnded) {
                telemetry.slowStreamClosed = true;
              }
              telemetry._notifySettled();
            });
            return;
          }

          const reply = `[${model}] reply-to:${text.slice(0, 40)}`;
          if (parsed.stream) {
            res.writeHead(200, {
              'Content-Type': 'text/event-stream',
              'Cache-Control': 'no-cache',
            });
            res.write(
              `data: ${JSON.stringify({
                id: 'chatcmpl-mock',
                object: 'chat.completion.chunk',
                model,
                choices: [{ index: 0, delta: { role: 'assistant', content: reply }, finish_reason: null }],
              })}\n\n`,
            );
            res.write(
              `data: ${JSON.stringify({
                id: 'chatcmpl-mock',
                object: 'chat.completion.chunk',
                model,
                choices: [{ index: 0, delta: {}, finish_reason: 'stop' }],
              })}\n\n`,
            );
            res.write('data: [DONE]\n\n');
            res.end();
          } else {
            res.writeHead(200, { 'Content-Type': 'application/json' });
            res.end(
              JSON.stringify({
                id: 'chatcmpl-mock',
                object: 'chat.completion',
                model,
                choices: [{ index: 0, message: { role: 'assistant', content: reply }, finish_reason: 'stop' }],
              }),
            );
          }
        });
        return;
      }
      res.writeHead(404);
      res.end('not found');
    });
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      resolve({ server, url: `http://127.0.0.1:${port}/v1`, telemetry });
    });
  });
}

function getFreePort() {
  return new Promise((resolve) => {
    const s = http.createServer();
    s.listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => resolve(port));
    });
  });
}

async function waitForServer(baseUrl, timeoutMs = 45000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const root = await fetch(`${baseUrl}/`);
      if (root.ok || root.status === 302) return;
    } catch {
      // retry
    }
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error(`Timed out waiting for ${baseUrl}`);
}

function parseSSE(text) {
  const events = [];
  for (const line of text.split('\n')) {
    if (!line.startsWith('data: ')) continue;
    const raw = line.slice(6).trim();
    if (!raw || raw === '[DONE]') continue;
    try {
      events.push(JSON.parse(raw));
    } catch {
      // skip malformed lines
    }
  }
  return events;
}

async function stopApp(proc, termTimeoutMs = 5000, killTimeoutMs = 2000) {
  if (!proc || proc.exitCode !== null || proc.signalCode !== null) return;
  const waitExit = (ms) =>
    new Promise((resolve) => {
      if (proc.exitCode !== null || proc.signalCode !== null) {
        resolve(true);
        return;
      }
      const timer = setTimeout(() => {
        proc.removeListener('exit', onExit);
        resolve(false);
      }, ms);
      const onExit = () => {
        clearTimeout(timer);
        resolve(true);
      };
      proc.once('exit', onExit);
    });
  proc.kill('SIGTERM');
  const exited = await waitExit(termTimeoutMs);
  if (!exited) {
    proc.kill('SIGKILL');
    await waitExit(killTimeoutMs);
  }
}

async function spawnApp({ authEnabled, port, dataDir, dbPath }) {
  const logs = [];
  const proc = spawn(
    PYTHON,
    ['-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', String(port)],
    {
      cwd: REPO_ROOT,
      env: {
        ...process.env,
        AUTH_ENABLED: authEnabled ? 'true' : 'false',
        APP_PORT: String(port),
        DATABASE_URL: `sqlite:///${dbPath}`,
        ODYSSEUS_DATA_DIR: dataDir,
        CHROMADB_HOST: '127.0.0.1',
        CHROMADB_PORT: '1',
        ODYSSEUS_DISABLE_MCP: '1',
        PYTHONUNBUFFERED: '1',
      },
      stdio: ['ignore', 'pipe', 'pipe'],
    },
  );
  proc.stdout.on('data', (d) => logs.push(d.toString()));
  proc.stderr.on('data', (d) => logs.push(d.toString()));
  try {
    await waitForServer(`http://127.0.0.1:${port}`);
  } catch (err) {
    console.error('--- App startup logs (tail) ---\n' + logs.join('').slice(-2000));
    await stopApp(proc);
    throw err;
  }
  return { proc, logs };
}

async function registerMockEndpoint(page, baseUrl, llmUrl) {
  const epRes = await page.evaluate(
    async ({ baseUrl, llmUrl }) => {
      const fd = new FormData();
      fd.append('name', 'mock-llm');
      fd.append('base_url', llmUrl);
      fd.append('skip_probe', 'true');
      fd.append('supports_tools', 'true');
      fd.append('pinned_models', 'mock-a,mock-b');
      fd.append('shared', 'true');
      const r = await fetch(`${baseUrl}/api/model-endpoints`, {
        method: 'POST',
        credentials: 'same-origin',
        body: fd,
      });
      return { ok: r.ok, status: r.status, body: await r.text() };
    },
    { baseUrl, llmUrl },
  );
  assert.equal(epRes.ok, true, `registerMockEndpoint failed: ${epRes.status} ${epRes.body}`);
}

async function createMockSession(page, baseUrl, llmUrl, model) {
  const res = await page.evaluate(
    async ({ baseUrl, llmUrl, model }) => {
      const fd = new FormData();
      fd.append('endpoint_url', llmUrl);
      fd.append('model', model);
      fd.append('skip_validation', 'true');
      const r = await fetch(`${baseUrl}/api/session`, {
        method: 'POST',
        credentials: 'same-origin',
        body: fd,
      });
      return { ok: r.ok, status: r.status, body: await r.text() };
    },
    { baseUrl, llmUrl, model },
  );
  assert.equal(res.ok, true, `createMockSession failed: ${res.status} ${res.body}`);
  const data = JSON.parse(res.body);
  return data.session_id || data.id;
}

async function runPass({ authEnabled, llmUrl, telemetry, browser }) {
  const label = authEnabled ? 'AUTH_ENABLED=true' : 'AUTH_ENABLED=false';
  console.log(`\n=== Running ${label} ===`);
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'odysseus-group-rt-'));
  const dbPath = path.join(tmpDir, 'app.db');
  let proc = null;
  let logs = [];
  let context = null;

  const results = {};
  try {
    const port = await getFreePort();
    const baseUrl = `http://127.0.0.1:${port}`;
    localSignIn.writeLocalKey(tmpDir);
    ({ proc, logs } = await spawnApp({ authEnabled, port, dataDir: tmpDir, dbPath }));

    const unauthGroup = await fetch(`${baseUrl}/api/group/turns`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        participants: [{ participant_id: 'p0', session_id: 's0' }],
        message: 'unauth check',
      }),
    });
    const unauthJob = await fetch(`${baseUrl}/api/jobs/nonexistent/resume`);
    assert.equal(unauthGroup.status, 401, `${label}: unauth /api/group/turns should be 401`);
    assert.equal(unauthJob.status, 401, `${label}: unauth /api/jobs/.../resume should be 401`);
    results.unauth_blocked = 'PASS (401/401)';
    if (!authEnabled) {
      const signedInJob = await fetch(`${baseUrl}/api/jobs/nonexistent/resume`, { headers: localSignIn.localHeaders });
      assert.equal(signedInJob.status, 404, `${label}: /api/jobs/nonexistent/resume should be 404`);
      results.local_sign_in_job_resume = `PASS (${signedInJob.status})`;
    }

    context = await browser.newContext();
    if (!authEnabled) await context.addCookies([localSignIn.localCookie(baseUrl)]);
    const page = await context.newPage();
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));

    if (authEnabled) {
      const setup = await page.request.post(`${baseUrl}/api/auth/setup`, {
        data: { username: 'alice', password: 'disposable-test-password-123' },
      });
      assert.equal(setup.ok(), true, `auth setup failed: ${setup.status()}`);
      const login = await page.request.post(`${baseUrl}/api/auth/login`, {
        data: { username: 'alice', password: 'disposable-test-password-123' },
      });
      assert.equal(login.ok(), true, `auth login failed: ${login.status()}`);
    }

    await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(500);
    results.page_errors = pageErrors.length === 0 ? 'PASS (0)' : `FAIL (${pageErrors.join('; ')})`;
    assert.equal(pageErrors.length, 0, `${label}: browser page errors: ${pageErrors.join('; ')}`);

    await registerMockEndpoint(page, baseUrl, llmUrl);
    const sA = await createMockSession(page, baseUrl, llmUrl, 'mock-a');
    const sB = await createMockSession(page, baseUrl, llmUrl, 'mock-b');

    const turnRes = await page.evaluate(
      async ({ baseUrl, sA, sB }) => {
        const r = await fetch(`${baseUrl}/api/group/turns`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            participants: [
              { participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' },
              { participant_id: 'p1', session_id: sB, display_name: 'MockB', model: 'mock-b' },
            ],
            message: 'HELLO_GROUP_TEST',
            mode: 'round_robin',
            shuffle: false,
            allow_bash: false,
            allow_web_search: false,
          }),
        });
        return { status: r.status, turnId: r.headers.get('x-group-turn-id'), text: await r.text() };
      },
      { baseUrl, sA, sB },
    );
    assert.equal(turnRes.status, 200, `${label}: /api/group/turns failed: ${turnRes.status}`);
    const events = parseSSE(turnRes.text);
    const completed = events.filter((e) => e.event === 'participant_completed');
    const roundDone = events.find((e) => e.event === 'round_completed');
    assert.ok(roundDone, `${label}: missing round_completed event`);
    const p0Reply = completed.find((e) => e.participant_id === 'p0')?.content || '';
    const p1Reply = completed.find((e) => e.participant_id === 'p1')?.content || '';
    assert.ok(p0Reply.includes('[mock-a]'), `${label}: p0 reply missing [mock-a]`);
    assert.ok(p1Reply.includes('[mock-b]'), `${label}: p1 reply missing [mock-b]`);
    results.group_turn_two_participants = 'PASS';

    // 1. Independent server-side cancellation check (keep browser SSE reader open; no ac.abort()).
    telemetry.resetSlow();
    const serverCancelRes = await page.evaluate(
      async ({ baseUrl, sA }) => {
        const turnId = 'grp-rt-server-cancel';
        const r = await fetch(`${baseUrl}/api/group/turns`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            participants: [{ participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' }],
            message: 'SLOW_CANCEL_TEST',
            turn_id: turnId,
          }),
        });
        const reader = r.body.getReader();
        const firstChunk = await reader.read();
        await new Promise((res) => setTimeout(res, 250));
        const cancelResp = await fetch(`${baseUrl}/api/group/turns/${turnId}/cancel`, {
          method: 'POST',
          credentials: 'same-origin',
        });
        // Drain the server-terminated SSE stream without aborting the client fetch.
        const drain = async () => {
          while (true) {
            const { done } = await reader.read();
            if (done) break;
          }
        };
        await drain();
        let reuseStatus = 0;
        for (let i = 0; i < 12; i++) {
          await new Promise((res) => setTimeout(res, 150));
          const r2 = await fetch(`${baseUrl}/api/group/turns`, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              participants: [{ participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' }],
              message: 'AFTER_SERVER_CANCEL',
              turn_id: turnId,
            }),
          });
          reuseStatus = r2.status;
          if (reuseStatus === 200) {
            await r2.text();
            break;
          }
        }
        return {
          startStatus: r.status,
          hadFirst: firstChunk.value?.length > 0,
          cancelStatus: cancelResp.status,
          reuseStatus,
        };
      },
      { baseUrl, sA },
    );
    assert.equal(serverCancelRes.startStatus, 200);
    assert.equal(serverCancelRes.cancelStatus, 200);
    assert.equal(serverCancelRes.reuseStatus, 200);
    const serverCancelSettled = await telemetry.waitForSlowClose(3000);
    assert.equal(serverCancelSettled, true, `${label}: server cancel response did not settle within 3000ms`);
    assert.equal(telemetry.slowStreamStarted, true, `${label}: server cancel stream never started`);
    assert.equal(telemetry.slowStreamClosed, true, `${label}: server cancel did not close inference response`);
    assert.equal(telemetry.slowStreamFinished, false, `${label}: server cancel stream finished normally`);
    assert.ok(
      telemetry.slowTicksEmitted < SLOW_MAX_TICKS,
      `${label}: server cancel stream ran to completion (${telemetry.slowTicksEmitted} ticks)`,
    );
    results.server_cancel = `PASS (closed=${telemetry.slowStreamClosed}, finished=${telemetry.slowStreamFinished}, ticks=${telemetry.slowTicksEmitted}/${SLOW_MAX_TICKS})`;

    // 2. Independent browser disconnect check (abort fetch WITHOUT calling /cancel endpoint).
    telemetry.resetSlow();
    const disconnectRes = await page.evaluate(
      async ({ baseUrl, sA }) => {
        const ac = new AbortController();
        const turnId = 'grp-rt-disconnect';
        const r = await fetch(`${baseUrl}/api/group/turns`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            participants: [{ participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' }],
            message: 'SLOW_CANCEL_TEST',
            turn_id: turnId,
          }),
          signal: ac.signal,
        });
        const reader = r.body.getReader();
        const firstChunk = await reader.read();
        await new Promise((res) => setTimeout(res, 250));
        ac.abort();
        let reuseStatus = 0;
        for (let i = 0; i < 12; i++) {
          await new Promise((res) => setTimeout(res, 150));
          const r2 = await fetch(`${baseUrl}/api/group/turns`, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              participants: [{ participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' }],
              message: 'AFTER_DISCONNECT',
              turn_id: turnId,
            }),
          });
          reuseStatus = r2.status;
          if (reuseStatus === 200) {
            await r2.text();
            break;
          }
        }
        return {
          startStatus: r.status,
          hadFirst: firstChunk.value?.length > 0,
          reuseStatus,
        };
      },
      { baseUrl, sA },
    );
    assert.equal(disconnectRes.startStatus, 200);
    assert.equal(disconnectRes.reuseStatus, 200);
    const disconnectSettled = await telemetry.waitForSlowClose(3000);
    assert.equal(disconnectSettled, true, `${label}: client disconnect response did not settle within 3000ms`);
    assert.equal(telemetry.slowStreamStarted, true, `${label}: disconnect stream never started`);
    assert.equal(telemetry.slowStreamClosed, true, `${label}: client disconnect did not close inference response`);
    assert.equal(telemetry.slowStreamFinished, false, `${label}: client disconnect stream finished normally`);
    assert.ok(
      telemetry.slowTicksEmitted < SLOW_MAX_TICKS,
      `${label}: client disconnect stream ran to completion (${telemetry.slowTicksEmitted} ticks)`,
    );
    results.client_disconnect = `PASS (closed=${telemetry.slowStreamClosed}, finished=${telemetry.slowStreamFinished}, ticks=${telemetry.slowTicksEmitted}/${SLOW_MAX_TICKS})`;

    if (authEnabled) {
      const crossCancel = await page.request.post(`${baseUrl}/api/group/turns/does-not-exist/cancel`);
      assert.equal(crossCancel.status(), 404);
      results.cancel_unknown_404 = 'PASS (404)';
    }

    console.log(`${label} RESULTS:`, JSON.stringify(results, null, 2));
    return { label, results };
  } catch (err) {
    console.error(`${label} FAILED:`, err.message);
    console.error('--- App logs (tail) ---\n' + logs.join('').slice(-2000));
    throw err;
  } finally {
    if (context) {
      await context.close().catch(() => {});
    }
    await stopApp(proc);
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

async function main() {
  const { server, url, telemetry } = await startMockLLM();
  console.log(`Mock LLM running at ${url}`);
  const browser = await chromium.launch({ headless: true });
  try {
    const passA = await runPass({ authEnabled: false, llmUrl: url, telemetry, browser });
    const passB = await runPass({ authEnabled: true, llmUrl: url, telemetry, browser });
    console.log('\n=== ALL RUNTIME CHECKS PASSED ===');
    console.log(JSON.stringify({ passA, passB }, null, 2));
  } finally {
    await browser.close();
    server.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
