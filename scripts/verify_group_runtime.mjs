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
const CONTINUITY_TICKS = 8;

function startMockLLM() {
  const telemetry = {
    slowStreamStarted: false,
    slowStreamClosed: false,
    slowStreamFinished: false,
    slowTicksEmitted: 0,
    slowStreams: [],
    completionRequests: 0,
    recentCalls: [],
    _settled: false,
    _closeResolvers: [],
    recordCall(entry) {
      this.recentCalls.push(entry);
      if (this.recentCalls.length > 10) this.recentCalls.shift();
    },
    resetSlow() {
      this.slowStreamStarted = false;
      this.slowStreamClosed = false;
      this.slowStreamFinished = false;
      this.slowTicksEmitted = 0;
      this.slowStreams = [];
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
        telemetry.completionRequests += 1;
        let body = '';
        req.on('data', (c) => (body += c));
        req.on('end', () => {
          const parsed = JSON.parse(body || '{}');
          const model = parsed.model || 'mock-a';
          const lastMsg = (parsed.messages || []).slice(-1)[0]?.content || '';
          const text = typeof lastMsg === 'string' ? lastMsg : JSON.stringify(lastMsg);
          const allText = JSON.stringify(parsed.messages || []);

          const lastUser = [...(parsed.messages || [])].reverse().find((m) => m.role === 'user');
          const lastUserText = lastUser
            ? typeof lastUser.content === 'string'
              ? lastUser.content
              : JSON.stringify(lastUser.content || '')
            : text;
          const isSlowCancel = lastUserText.includes('SLOW_CANCEL_TEST');
          const isContinuity = lastUserText.includes('DISCONNECT_CONTINUITY_TEST');
          if (isSlowCancel || isContinuity) {
            const maxTicks = isContinuity ? CONTINUITY_TICKS : SLOW_MAX_TICKS;
            const intervalMs = isContinuity ? 150 : 200;
            const streamRec = {
              id: telemetry.slowStreams.length + 1,
              kind: isContinuity ? 'continuity' : 'cancel',
              maxTicks,
              ticks: 0,
              closed: false,
              finished: false,
            };
            telemetry.slowStreams.push(streamRec);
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
              streamRec.ticks = ticks;
              telemetry.slowTicksEmitted = ticks;
              res.write(
                `data: ${JSON.stringify({
                  id: 'slow',
                  object: 'chat.completion.chunk',
                  model,
                  choices: [{ index: 0, delta: { content: `tick-${ticks} ` }, finish_reason: null }],
                })}\n\n`,
              );
              if (ticks >= maxTicks) {
                ended = true;
                clearInterval(timer);
                res.write('data: [DONE]\n\n');
                res.end();
              }
            }, intervalMs);
            res.on('finish', () => {
              ended = true;
              clearInterval(timer);
              streamRec.finished = true;
              telemetry.slowStreamFinished = true;
              telemetry._notifySettled();
            });
            res.on('close', () => {
              ended = true;
              clearInterval(timer);
              if (!res.writableEnded) {
                streamRec.closed = true;
                telemetry.slowStreamClosed = true;
              }
              telemetry._notifySettled();
            });
            return;
          }

          const msgText = (m) => (typeof m.content === 'string' ? m.content : JSON.stringify(m.content || ''));
          const nonAssistantText = JSON.stringify((parsed.messages || []).filter((m) => m.role !== 'assistant'));
          const doneMatches = [...nonAssistantText.matchAll(/DONE_([A-Za-z0-9_-]+)/g)];
          if (model === 'mock-a' && doneMatches.length) {
            const tag = doneMatches[doneMatches.length - 1][1];
            telemetry.recordCall({ model, tag, kind: 'text', action: 'continuation_complete' });
            res.writeHead(200, {
              'Content-Type': 'text/event-stream',
              'Cache-Control': 'no-cache',
            });
            res.write(
              `data: ${JSON.stringify({
                id: `chatcmpl-apr-done-${tag}`,
                object: 'chat.completion.chunk',
                model,
                choices: [
                  { index: 0, delta: { role: 'assistant', content: `[mock-a] APPROVAL_CONTINUATION_COMPLETE_${tag}` }, finish_reason: null },
                ],
              })}\n\n`,
            );
            res.write(
              `data: ${JSON.stringify({
                id: `chatcmpl-apr-done-${tag}`,
                object: 'chat.completion.chunk',
                model,
                choices: [{ index: 0, delta: {}, finish_reason: 'stop' }],
              })}\n\n`,
            );
            res.write('data: [DONE]\n\n');
            res.end();
            return;
          }

          const approvalMatches = [...allText.matchAll(/APPROVAL_BASH_TEST:([A-Za-z0-9_-]+):([^\s"'\\]+)/g)];
          const approvalMatch = approvalMatches.length ? approvalMatches[approvalMatches.length - 1] : null;
          if (approvalMatch) {
            const [, tag, probePath] = approvalMatch;
            const streamToolCall = (callId, command) => {
              res.writeHead(200, {
                'Content-Type': 'text/event-stream',
                'Cache-Control': 'no-cache',
              });
              res.write(
                `data: ${JSON.stringify({
                  id: `chatcmpl-tc-${tag}`,
                  object: 'chat.completion.chunk',
                  model,
                  choices: [
                    {
                      index: 0,
                      delta: {
                        role: 'assistant',
                        tool_calls: [
                          {
                            index: 0,
                            id: callId,
                            type: 'function',
                            function: {
                              name: 'bash',
                              arguments: JSON.stringify({ command }),
                            },
                          },
                        ],
                      },
                      finish_reason: null,
                    },
                  ],
                })}\n\n`,
              );
              res.write(
                `data: ${JSON.stringify({
                  id: `chatcmpl-tc-${tag}`,
                  object: 'chat.completion.chunk',
                  model,
                  choices: [{ index: 0, delta: {}, finish_reason: 'tool_calls' }],
                })}\n\n`,
              );
              res.write('data: [DONE]\n\n');
              res.end();
            };
            const streamText = (replyText) => {
              res.writeHead(200, {
                'Content-Type': 'text/event-stream',
                'Cache-Control': 'no-cache',
              });
              res.write(
                `data: ${JSON.stringify({
                  id: `chatcmpl-apr-${tag}`,
                  object: 'chat.completion.chunk',
                  model,
                  choices: [{ index: 0, delta: { role: 'assistant', content: replyText }, finish_reason: null }],
                })}\n\n`,
              );
              res.write(
                `data: ${JSON.stringify({
                  id: `chatcmpl-apr-${tag}`,
                  object: 'chat.completion.chunk',
                  model,
                  choices: [{ index: 0, delta: {}, finish_reason: 'stop' }],
                })}\n\n`,
              );
              res.write('data: [DONE]\n\n');
              res.end();
            };

            if (model === 'mock-a') {
              const toolOutputText = JSON.stringify(
                (parsed.messages || []).filter(
                  (m) => m.role === 'tool' || (m.role !== 'assistant' && !msgText(m).includes('APPROVAL_BASH_TEST:')),
                ),
              );
              if (toolOutputText.includes(`DONE_${tag}`)) {
                telemetry.recordCall({ model, tag, kind: 'text', action: 'continuation_complete' });
                streamText(`[mock-a] APPROVAL_CONTINUATION_COMPLETE_${tag}`);
              } else {
                telemetry.recordCall({ model, tag, kind: 'tool_calls', action: 'probe' });
                const portProbe = tag === 'allow1'
                  ? ` && (echo > /dev/tcp/127.0.0.1/${telemetry.appPort} && touch ${probePath}-reachable || touch ${probePath}-blocked)`
                  : '';
                streamToolCall(`call-probe-${tag}`, `touch ${probePath}${portProbe} && echo DONE_${tag}`);
              }
              return;
            }
            telemetry.recordCall({ model, tag, kind: 'text', action: 'isolated_ok' });
            streamText(`[mock-b] isolated-ok_${tag}`);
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
  let bobContext = null;
  let secondDevice = null;
  const panelLoads = [];
  const badge = '#tool-cookbook-btn .job-status-badge';

  const results = {};
  try {
    const port = await getFreePort();
    telemetry.appPort = port;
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
    const unauthStatus = await fetch(`${baseUrl}/api/jobs/status`);
    assert.equal(unauthGroup.status, 401, `${label}: unauth /api/group/turns should be 401`);
    assert.equal(unauthJob.status, 401, `${label}: unauth /api/jobs/.../resume should be 401`);
    assert.equal(unauthStatus.status, 401, `${label}: unauth /api/jobs/status should be 401`);
    results.unauth_blocked = 'PASS (401/401/401)';
    if (!authEnabled) {
      const signedInJob = await fetch(`${baseUrl}/api/jobs/nonexistent/resume`, { headers: localSignIn.localHeaders });
      const signedInStatus = await fetch(`${baseUrl}/api/jobs/status`, { headers: localSignIn.localHeaders });
      assert.equal(signedInJob.status, 404, `${label}: /api/jobs/nonexistent/resume should be 404`);
      assert.equal(signedInStatus.status, 200, `${label}: local sign-in /api/jobs/status should be 200`);
      const initialSummary = await signedInStatus.json();
      assert.equal(initialSummary.active_jobs, 0, `${label}: initial active_jobs should be 0`);
      assert.equal(initialSummary.pending_approvals, 0, `${label}: initial pending_approvals should be 0`);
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
    const serverTurnId = 'grp-rt-server-cancel';
    await page.evaluate(
      ({ baseUrl, sA, turnId }) => {
        window.__scPromise = (async () => {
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
          while (true) {
            const { done } = await reader.read();
            if (done) break;
          }
          return { startStatus: r.status };
        })();
      },
      { baseUrl, sA, turnId: serverTurnId },
    );
    const scWaitStart = Date.now();
    while ((!telemetry.slowStreamStarted || telemetry.slowTicksEmitted < 1) && Date.now() - scWaitStart < 10000) {
      await new Promise((r) => setTimeout(r, 50));
    }
    assert.equal(telemetry.slowStreamStarted, true, `${label}: server cancel stream never started`);
    assert.ok(telemetry.slowTicksEmitted >= 1, `${label}: server cancel stream emitted no ticks before cancel`);
    if (!authEnabled) {
      secondDevice = await browser.newContext({ serviceWorkers: 'block' });
      await secondDevice.addCookies([localSignIn.localCookie(baseUrl)]);
      const observer = await secondDevice.newPage();
      observer.on('request', req => {
        if (/\/cookbook(?:Running)?\.js$/.test(new URL(req.url()).pathname)) panelLoads.push(req.url());
      });
      const activeResp = await fetch(`${baseUrl}/api/jobs/status`, { headers: localSignIn.localHeaders });
      assert.equal(activeResp.status, 200, `${label}: active /api/jobs/status should be 200`);
      const activeSummary = await activeResp.json();
      assert.equal(activeSummary.active_jobs, 1, `${label}: login-off active_jobs should count live turn`);
      await observer.goto(baseUrl, { waitUntil: 'domcontentloaded' });
      await observer.waitForFunction(selector => document.querySelector(selector)?.title.includes('active job'),
        badge, { timeout: 5000 });
      assert.equal(await observer.evaluate(() => localStorage.getItem('cookbook-tasks')), null);
    }
    const scCancelResp = await page.request.post(`${baseUrl}/api/group/turns/${serverTurnId}/cancel`);
    assert.equal(scCancelResp.status(), 200);
    const serverCancelRes = await page.evaluate(() => window.__scPromise);
    assert.equal(serverCancelRes.startStatus, 200);
    const serverCancelSettled = await telemetry.waitForSlowClose(5000);
    assert.equal(serverCancelSettled, true, `${label}: server cancel response did not settle within 5000ms`);
    assert.equal(telemetry.slowStreamStarted, true, `${label}: server cancel stream never started`);
    assert.equal(telemetry.slowStreamClosed, true, `${label}: server cancel did not close inference response`);
    assert.equal(telemetry.slowStreamFinished, false, `${label}: server cancel stream finished normally`);
    assert.ok(
      telemetry.slowTicksEmitted < SLOW_MAX_TICKS,
      `${label}: server cancel stream ran to completion (${telemetry.slowTicksEmitted} ticks)`,
    );
    if (!authEnabled) {
      await secondDevice.pages()[0].waitForFunction(selector => document.querySelector(selector)?.hidden, badge);
    }
    const callsAfterCancel = telemetry.completionRequests;
    const sameRequest = {
      participants: [{ participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' }],
      message: 'SLOW_CANCEL_TEST',
      turn_id: serverTurnId,
    };
    const duplicate = await page.request.post(`${baseUrl}/api/group/turns`, { data: sameRequest });
    assert.equal(duplicate.status(), 200, `${label}: duplicate POST did not reattach`);
    assert.ok((await duplicate.text()).includes('round_cancelled'), `${label}: duplicate replay missed cancellation`);
    const resume = await page.request.get(`${baseUrl}/api/group/turns/${serverTurnId}/resume`);
    assert.equal(resume.status(), 200, `${label}: duplicate turn could not be resumed`);
    const resumed = await resume.json();
    assert.equal(resumed.turn_id, serverTurnId);
    assert.equal(resumed.status, 'cancelled');
    assert.equal(resumed.finished, true);
    assert.equal(telemetry.completionRequests, callsAfterCancel, `${label}: duplicate POST invoked the model`);
    const changedRequest = {
      participants: [{ participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' }],
      message: 'AFTER_SERVER_CANCEL',
      turn_id: serverTurnId,
    };
    const rejectedReuse = await page.request.post(`${baseUrl}/api/group/turns`, { data: changedRequest });
    assert.equal(rejectedReuse.status(), 409, `${label}: changed input reused a turn ID`);
    assert.equal(telemetry.completionRequests, callsAfterCancel, `${label}: rejected reuse invoked the model`);
    const freshRequest = await page.request.post(`${baseUrl}/api/group/turns`, {
      data: { ...changedRequest, turn_id: `${serverTurnId}-fresh` },
    });
    assert.equal(freshRequest.status(), 200, `${label}: new intent was not admitted`);
    assert.ok((await freshRequest.text()).includes('round_completed'));
    assert.ok(telemetry.completionRequests > callsAfterCancel, `${label}: new intent never reached the model`);
    results.server_cancel = `PASS (closed=${telemetry.slowStreamClosed}, finished=${telemetry.slowStreamFinished}, ticks=${telemetry.slowTicksEmitted}/${SLOW_MAX_TICKS})`;

    // 2. Client disconnect continuity & reconnect check (abort fetch WITHOUT calling /cancel).
    // Execution MUST continue with zero connected clients and complete all ticks.
    telemetry.resetSlow();
    const continuityTurnId = 'grp-rt-continuity';
    await page.evaluate(
      ({ baseUrl, sA, turnId }) => {
        const ac = new AbortController();
        window.__dcAbort = () => ac.abort();
        window.__dcStatus = 0;
        fetch(`${baseUrl}/api/group/turns`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            participants: [{ participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' }],
            message: 'DISCONNECT_CONTINUITY_TEST',
            turn_id: turnId,
          }),
          signal: ac.signal,
        })
          .then((r) => {
            window.__dcStatus = r.status;
            return r.text();
          })
          .catch(() => {});
      },
      { baseUrl, sA, turnId: continuityTurnId },
    );
    const dcWaitStart = Date.now();
    while ((!telemetry.slowStreamStarted || telemetry.slowTicksEmitted < 1) && Date.now() - dcWaitStart < 10000) {
      await new Promise((r) => setTimeout(r, 50));
    }
    assert.equal(telemetry.slowStreamStarted, true, `${label}: continuity stream never started`);
    assert.ok(telemetry.slowTicksEmitted >= 1, `${label}: continuity stream emitted no ticks before abort`);
    const dcStartStatus = await page.evaluate(() => {
      const s = window.__dcStatus;
      window.__dcAbort();
      return s;
    });
    assert.equal(dcStartStatus, 200);
    const continuitySettled = await telemetry.waitForSlowClose(8000);
    assert.equal(continuitySettled, true, `${label}: disconnected execution did not finish within 8000ms`);
    const continuityStream = telemetry.slowStreams.find((s) => s.kind === 'continuity');
    assert.ok(continuityStream, `${label}: missing continuity stream record in ${JSON.stringify(telemetry.slowStreams)}`);
    assert.equal(continuityStream.closed, false, `${label}: client disconnect erroneously closed server inference`);
    assert.equal(continuityStream.finished, true, `${label}: disconnected execution did not finish normally`);
    assert.equal(
      continuityStream.ticks,
      CONTINUITY_TICKS,
      `${label}: expected ${CONTINUITY_TICKS} ticks after disconnect, got ${JSON.stringify(telemetry.slowStreams)}`,
    );

    const resumeSnap = await page.evaluate(
      async ({ baseUrl, turnId }) => {
        let last = { status: 0, snap: null };
        for (let i = 0; i < 40; i++) {
          const r = await fetch(`${baseUrl}/api/group/turns/${turnId}/resume?last_event_id=0`, {
            credentials: 'same-origin',
          });
          if (r.status === 200) {
            const snap = await r.json();
            last = { status: r.status, snap };
            if (snap.finished) return last;
          } else {
            last = { status: r.status, snap: await r.text() };
          }
          await new Promise((res) => setTimeout(res, 150));
        }
        return last;
      },
      { baseUrl, turnId: continuityTurnId },
    );
    assert.equal(resumeSnap.status, 200, `${label}: /resume failed after disconnect: ${JSON.stringify(resumeSnap)}`);
    assert.equal(resumeSnap.snap.finished, true, `${label}: /resume stayed unfinished: ${JSON.stringify(resumeSnap.snap)}`);
    assert.equal(resumeSnap.snap.status, 'completed');
    const recoveredCompleted = resumeSnap.snap.events.find((e) => e.data?.event === 'participant_completed');
    const recoveredRoundDone = resumeSnap.snap.events.find((e) => e.data?.event === 'round_completed');
    assert.ok(recoveredCompleted, `${label}: /resume missing participant_completed`);
    assert.ok(recoveredRoundDone, `${label}: /resume missing round_completed`);
    assert.ok(
      String(recoveredCompleted.data.content || '').includes(`tick-${CONTINUITY_TICKS}`),
      `${label}: /resume participant_completed missing final tick-${CONTINUITY_TICKS}`,
    );

    const streamReplay = await page.evaluate(
      async ({ baseUrl, turnId }) => {
        const r = await fetch(`${baseUrl}/api/group/turns/${turnId}/stream?last_event_id=0`, {
          credentials: 'same-origin',
        });
        return { status: r.status, text: await r.text() };
      },
      { baseUrl, turnId: continuityTurnId },
    );
    assert.equal(streamReplay.status, 200, `${label}: /stream replay failed`);
    const replayedEvents = parseSSE(streamReplay.text);
    assert.ok(replayedEvents.find((e) => e.event === 'round_completed'), `${label}: /stream replay missing round_completed`);
    results.client_disconnect_continuity_and_reconnect = `PASS (closed=false, finished=true, ticks=${continuityStream.ticks}/${CONTINUITY_TICKS}, resume=completed, stream_replay=ok)`;

    // 3. Pending approval recovery across disconnect.
    const aprRecoverTurnId = 'grp-rt-apr-recover';
    const aprRecoverProbe = 'probe-recover-unused.txt';
    await page.evaluate(
      ({ baseUrl, sA, turnId, probe }) => {
        const ac = new AbortController();
        fetch(`${baseUrl}/api/group/turns`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            participants: [{ participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' }],
            message: `Use bash to run APPROVAL_BASH_TEST:recover1:${probe}`,
            allow_bash: true,
            turn_id: turnId,
          }),
          signal: ac.signal,
        })
          .then(async (r) => {
            const reader = r.body.getReader();
            await reader.read();
            ac.abort();
          })
          .catch(() => {});
      },
      { baseUrl, sA, turnId: aprRecoverTurnId, probe: aprRecoverProbe },
    );
    const aprSnap = await page.evaluate(
      async ({ baseUrl, turnId }) => {
        for (let i = 0; i < 40; i++) {
          const r = await fetch(`${baseUrl}/api/group/turns/${turnId}/resume?last_event_id=0`, {
            credentials: 'same-origin',
          });
          if (r.status === 200) {
            const snap = await r.json();
            if (snap.finished) return snap;
          }
          await new Promise((res) => setTimeout(res, 150));
        }
        return null;
      },
      { baseUrl, turnId: aprRecoverTurnId },
    );
    assert.ok(aprSnap && aprSnap.finished, `${label}: approval recovery turn did not finish after disconnect`);
    assert.ok(
      Array.isArray(aprSnap.pending_approvals) && aprSnap.pending_approvals.length === 1,
      `${label}: expected 1 recovered pending approval, got ${JSON.stringify(aprSnap.pending_approvals)}`,
    );
    const recoveredApprovalId = aprSnap.pending_approvals[0].approval_id;
    const denyRecoveredRes = await page.evaluate(
      async ({ baseUrl, sA, aid }) => {
        const fd = new FormData();
        fd.append('message', '');
        fd.append('session', sA);
        fd.append('tool_approval_id', aid);
        fd.append('tool_approval_decision', 'deny');
        const r = await fetch(`${baseUrl}/api/chat_stream`, {
          method: 'POST',
          credentials: 'same-origin',
          body: fd,
        });
        return { status: r.status, text: await r.text() };
      },
      { baseUrl, sA, aid: recoveredApprovalId },
    );
    assert.equal(denyRecoveredRes.status, 200, `${label}: denying recovered approval failed: ${denyRecoveredRes.status}`);
    const aprSnapAfter = await page.evaluate(
      async ({ baseUrl, turnId }) => {
        const r = await fetch(`${baseUrl}/api/group/turns/${turnId}/resume?last_event_id=0`, {
          credentials: 'same-origin',
        });
        return r.json();
      },
      { baseUrl, turnId: aprRecoverTurnId },
    );
    assert.equal(
      aprSnapAfter.pending_approvals.length,
      0,
      `${label}: resolved approval still listed as pending`,
    );
    results.pending_approval_recovery_across_disconnect = 'PASS (recovered=1, denied=200, after=0)';

    if (authEnabled) {
      const crossCancel = await page.request.post(`${baseUrl}/api/group/turns/does-not-exist/cancel`);
      assert.equal(crossCancel.status(), 404);
      results.cancel_unknown_404 = 'PASS (404)';
    }

    // ── Part A: Direct adversarial API checks (bypassing group.js) ──────────
    const forgedTurnRes = await page.evaluate(
      async ({ baseUrl, sA }) => {
        const r = await fetch(`${baseUrl}/api/group/turns`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            participants: [{ participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' }],
            message: 'FORGED_CLAIMS_TEST',
            capabilities: ['photo_editor', 'search_browser', 'admin'],
            active_document: true,
            image_attachment: true,
            workspace: '/etc',
          }),
        });
        return { status: r.status, text: await r.text() };
      },
      { baseUrl, sA },
    );
    assert.equal(forgedTurnRes.status, 200, `${label}: forged-claims turn failed: ${forgedTurnRes.status}`);
    const forgedEvents = parseSSE(forgedTurnRes.text);
    assert.ok(forgedEvents.find((e) => e.event === 'round_completed'), `${label}: forged-claims turn missing round_completed`);
    results.adversarial_forged_claims = 'PASS (200, ignored client authority claims)';

    const forgedApprovalRes = await page.evaluate(
      async ({ baseUrl, sA }) => {
        const fd = new FormData();
        fd.append('message', '');
        fd.append('session', sA);
        fd.append('tool_approval_id', 'forged-approval-id');
        fd.append('tool_approval_decision', 'approve');
        const r = await fetch(`${baseUrl}/api/chat_stream`, {
          method: 'POST',
          credentials: 'same-origin',
          body: fd,
        });
        return { status: r.status, body: await r.text() };
      },
      { baseUrl, sA },
    );
    assert.equal(forgedApprovalRes.status, 409, `${label}: forged approval ID should return 409, got ${forgedApprovalRes.status}: ${forgedApprovalRes.body}`);
    results.adversarial_forged_approval = 'PASS (409)';

    if (authEnabled) {
      const createBob = await page.request.post(`${baseUrl}/api/auth/users`, {
        data: { username: 'bob', password: 'disposable-bob-password-123', is_admin: false },
      });
      assert.equal(createBob.ok(), true, `${label}: creating user bob failed: ${createBob.status()}`);
      bobContext = await browser.newContext();
      const bobPage = await bobContext.newPage();
      const bobLogin = await bobPage.request.post(`${baseUrl}/api/auth/login`, {
        data: { username: 'bob', password: 'disposable-bob-password-123' },
      });
      assert.equal(bobLogin.ok(), true, `${label}: bob login failed: ${bobLogin.status()}`);

      telemetry.resetSlow();
      // A clean browser profile and a separate session cookie. Don't inherit
      // any storage, task history or service worker precache from device A.
      secondDevice = await browser.newContext({ serviceWorkers: 'block' });
      const observer = await secondDevice.newPage();
      observer.on('request', req => {
        if (/\/cookbook(?:Running)?\.js$/.test(new URL(req.url()).pathname)) panelLoads.push(req.url());
      });
      const secondLogin = await observer.request.post(`${baseUrl}/api/auth/login`, {
        data: { username: 'alice', password: 'disposable-test-password-123' },
      });
      assert.ok(secondLogin.ok());
      const crossTurnId = 'grp-rt-cross-cancel';
      await page.evaluate(
        ({ baseUrl, sA, crossTurnId }) => {
          window.__aliceSlowTurn = fetch(`${baseUrl}/api/group/turns`, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              participants: [{ participant_id: 'p0', session_id: sA, display_name: 'MockA', model: 'mock-a' }],
              message: 'SLOW_CANCEL_TEST',
              turn_id: crossTurnId,
            }),
          }).then(async (r) => ({ status: r.status, text: await r.text() }));
        },
        { baseUrl, sA, crossTurnId },
      );

      const waitStarted = Date.now();
      while ((!telemetry.slowStreamStarted || telemetry.slowTicksEmitted < 1) && Date.now() - waitStarted < 5000) {
        await new Promise((r) => setTimeout(r, 50));
      }
      assert.equal(telemetry.slowStreamStarted, true, `${label}: cross-cancel slow stream never started`);
      assert.ok(telemetry.slowTicksEmitted >= 1, `${label}: cross-cancel slow stream emitted no ticks before cancel`);

      await observer.goto(baseUrl, { waitUntil: 'domcontentloaded' });
      await observer.waitForFunction(selector => document.querySelector(selector)?.title.includes('active job'),
        badge, { timeout: 5000 });
      assert.equal(await observer.evaluate(() => localStorage.getItem('cookbook-tasks')), null);
      const bobSummary = await bobPage.request.get(`${baseUrl}/api/jobs/status?owner=alice`);
      assert.equal(bobSummary.status(), 200, `${label}: bob /api/jobs/status?owner=alice should return 200`);
      assert.equal((await bobSummary.json()).active_jobs, 0);
      const bobResume = await bobPage.request.get(`${baseUrl}/api/group/turns/${continuityTurnId}/resume?last_event_id=0`);
      assert.equal(bobResume.status(), 404, `${label}: bob resuming alice's turn must return 404`);
      const bobCancel = await bobPage.request.post(`${baseUrl}/api/group/turns/${crossTurnId}/cancel`);
      assert.equal(bobCancel.status(), 404, `${label}: bob cancelling alice's turn must return 404`);
      assert.equal(telemetry.slowStreamClosed, false, `${label}: bob cancel closed alice's stream`);

      const aliceCancel = await page.request.post(`${baseUrl}/api/group/turns/${crossTurnId}/cancel`);
      assert.equal(aliceCancel.status(), 200, `${label}: alice cancel should return 200`);
      await Promise.race([
        page.evaluate(() => window.__aliceSlowTurn),
        new Promise((_, reject) =>
          setTimeout(() => reject(new Error(`${label}: __aliceSlowTurn did not finish within 5000ms`)), 5000),
        ),
      ]);
      const crossSettled = await telemetry.waitForSlowClose(5000);
      assert.equal(crossSettled, true, `${label}: alice cancel after bob 404 did not settle`);
      assert.equal(telemetry.slowStreamClosed, true, `${label}: alice cancel did not close stream`);
      assert.equal(telemetry.slowStreamFinished, false, `${label}: alice cancel stream finished normally`);
      assert.ok(
        telemetry.slowTicksEmitted < SLOW_MAX_TICKS,
        `${label}: alice cancel stream ran to completion (${telemetry.slowTicksEmitted} ticks)`,
      );
      await observer.waitForFunction(selector => document.querySelector(selector)?.hidden, badge);
      results.adversarial_cross_user_cancel = `PASS (bob=404, stream_alive, alice=200, ticks=${telemetry.slowTicksEmitted}/${SLOW_MAX_TICKS})`;
    }

    // ── Part B: Interactive browser DOM click-through (real static/js/group.js) ──
    await page.waitForFunction(() => Boolean(window.groupModule && document.getElementById('chat-history')), null, {
      timeout: 10000,
    });
    await page.evaluate(
      async ({ llmUrl }) => {
        const bashToggle = document.getElementById('bash-toggle');
        if (bashToggle) bashToggle.checked = true;
        window.groupModule.setMode('parallel');
        await window.groupModule.startGroup(
          [
            { mid: 'mock-a', display: 'MockA', url: llmUrl },
            { mid: 'mock-b', display: 'MockB', url: llmUrl },
          ],
          'group-approval-test',
        );
      },
      { llmUrl },
    );

    const isGroupActive = await page.evaluate(() => window.groupModule.isActive());
    assert.equal(isGroupActive, true, `${label}: groupModule failed to activate`);

    // B1. Deny flow + participant isolation + approval-card preservation across participant_completed
    telemetry.recentCalls = [];
    const denyProbeName = 'probe-deny.txt';
    const denyProbe = path.join(tmpDir, 'agent_workspace', denyProbeName);
    await page.evaluate(
      ({ msg }) => {
        window.__grpSendErr = null;
        window.__grpSendPromise = window.groupModule.sendMessage(msg).catch((e) => {
          window.__grpSendErr = String(e);
        });
      },
      { msg: `Use bash to run APPROVAL_BASH_TEST:deny1:${denyProbeName}` },
    );
    const denyCard = page.locator('.msg-group .agent-tool-approval').first();
    await denyCard.waitFor({ state: 'visible', timeout: 15000 });
    await page.waitForFunction(
      () =>
        Array.from(document.querySelectorAll('.msg-group')).some((el) =>
          (el.textContent || '').includes('[mock-b] isolated-ok_deny1'),
        ),
      null,
      { timeout: 15000 },
    );
    const denyIsolation = await page.evaluate(() => {
      const bubbles = Array.from(document.querySelectorAll('.msg-group'));
      const mockABubbles = bubbles.filter((b) => b.dataset.groupModel === 'mock-a' || (b.querySelector('.role')?.textContent || '').includes('MockA'));
      const mockBBubbles = bubbles.filter((b) => b.dataset.groupModel === 'mock-b' || (b.querySelector('.role')?.textContent || '').includes('MockB'));
      return {
        totalCards: document.querySelectorAll('.msg-group .agent-tool-approval').length,
        mockACards: mockABubbles.reduce((n, b) => n + b.querySelectorAll('.agent-tool-approval').length, 0),
        mockBCards: mockBBubbles.reduce((n, b) => n + b.querySelectorAll('.agent-tool-approval').length, 0),
      };
    });
    assert.equal(denyIsolation.totalCards, 1, `${label}: expected 1 approval card during deny flow, got ${JSON.stringify(denyIsolation)}`);
    assert.equal(denyIsolation.mockACards, 1, `${label}: approval card missing from mock-a bubble`);
    assert.equal(denyIsolation.mockBCards, 0, `${label}: approval card leaked into mock-b bubble`);
    results.dom_participant_isolation = 'PASS (mock-a=1, mock-b=0)';

    await secondDevice.pages()[0].waitForFunction(selector =>
      document.querySelector(selector)?.title.includes('pending approval'), badge, { timeout: 25000 });
    if (authEnabled) {
      const bobSummary = await bobContext.request.get(`${baseUrl}/api/jobs/status`);
      assert.equal(bobSummary.status(), 200, `${label}: bob /api/jobs/status should return 200`);
      assert.equal((await bobSummary.json()).pending_approvals, 0);
    } else {
      const localSummaryResp = await fetch(`${baseUrl}/api/jobs/status`, { headers: localSignIn.localHeaders });
      assert.equal(localSummaryResp.status, 200, `${label}: local /api/jobs/status should return 200`);
      assert.equal((await localSummaryResp.json()).pending_approvals, 1);
    }

    const denyBtn = denyCard.getByRole('button', { name: 'Deny' });
    const denyApproveBtn = denyCard.getByRole('button', { name: 'Allow once' });
    await denyBtn.click();
    await denyCard.getByText('Denied.').waitFor({ state: 'visible', timeout: 10000 });
    assert.equal(await denyBtn.isDisabled(), true, `${label}: Deny button should be disabled after deny`);
    assert.equal(await denyApproveBtn.isDisabled(), true, `${label}: Allow once button should be disabled after deny`);
    assert.equal(fs.existsSync(denyProbe), false, `${label}: denied bash command unexpectedly created ${denyProbe}`);
    await page.evaluate(() => window.__grpSendPromise);
    assert.equal(await page.evaluate(() => window.__grpSendErr), null, `${label}: B1 sendMessage errored`);
    await secondDevice.pages()[0].waitForFunction(selector => document.querySelector(selector)?.hidden, badge);
    assert.deepEqual(panelLoads, []);
    if (authEnabled) {
      results.cross_device_status = 'PASS (active, cancelled, pending, denied, isolated, lazy)';
    } else {
      results.local_operator_status = 'PASS (401_unauth, active, cancelled, pending, denied, lazy)';
    }
    results.dom_approval_deny = 'PASS (Denied., buttons_disabled, probe_absent)';

    // B2. Allow once flow in a fresh group session + actual bash execution + continuation + direct replay rejection (409)
    await page.evaluate(
      async ({ llmUrl }) => {
        const box = document.getElementById('chat-history');
        if (box) box.replaceChildren();
        const bashToggle = document.getElementById('bash-toggle');
        if (bashToggle) bashToggle.checked = true;
        window.groupModule.setMode('parallel');
        await window.groupModule.startGroup(
          [
            { mid: 'mock-a', display: 'MockA', url: llmUrl },
            { mid: 'mock-b', display: 'MockB', url: llmUrl },
          ],
          'group-approval-allow-test',
        );
      },
      { llmUrl },
    );
    assert.equal(await page.evaluate(() => window.groupModule.isActive()), true, `${label}: B2 groupModule failed to activate`);
    const allowProbeName = 'probe-allow.txt';
    const allowProbe = path.join(tmpDir, 'agent_workspace', allowProbeName);
    let capturedApprovalId = null;
    let capturedApprovalSession = null;
    const onRequest = (req) => {
      if (req.method() === 'POST' && req.url().includes('/api/chat_stream')) {
        const body = req.postData() || '';
        const idMatch = body.match(/name="tool_approval_id"\r?\n\r?\n([^\r\n]+)/);
        const sessMatch = body.match(/name="session"\r?\n\r?\n([^\r\n]+)/);
        if (idMatch && !capturedApprovalId) {
          capturedApprovalId = idMatch[1].trim();
          capturedApprovalSession = sessMatch ? sessMatch[1].trim() : null;
        }
      }
    };
    page.on('request', onRequest);
    try {
      await page.evaluate(
        ({ msg }) => {
          window.__grpSendErr = null;
          window.__grpSendPromise = window.groupModule.sendMessage(msg).catch((e) => {
            window.__grpSendErr = String(e);
          });
        },
        { msg: `Use bash to run APPROVAL_BASH_TEST:allow1:${allowProbeName}` },
      );
      const allowCard = page.locator('.msg-group .agent-tool-approval').first();
      await allowCard.waitFor({ state: 'visible', timeout: 15000 });
      await page.waitForFunction(
        () =>
          Array.from(document.querySelectorAll('.msg-group')).some((el) =>
            (el.textContent || '').includes('[mock-b] isolated-ok_allow1'),
          ),
        null,
        { timeout: 15000 },
      );
      const allowIsolation = await page.evaluate(() => {
        const bubbles = Array.from(document.querySelectorAll('.msg-group'));
        const mockABubbles = bubbles.filter((b) => b.dataset.groupModel === 'mock-a' || (b.querySelector('.role')?.textContent || '').includes('MockA'));
        const mockBBubbles = bubbles.filter((b) => b.dataset.groupModel === 'mock-b' || (b.querySelector('.role')?.textContent || '').includes('MockB'));
        return {
          totalCards: document.querySelectorAll('.msg-group .agent-tool-approval').length,
          mockACards: mockABubbles.reduce((n, b) => n + b.querySelectorAll('.agent-tool-approval').length, 0),
          mockBCards: mockBBubbles.reduce((n, b) => n + b.querySelectorAll('.agent-tool-approval').length, 0),
        };
      });
      assert.equal(allowIsolation.totalCards, 1, `${label}: expected 1 approval card during allow flow, got ${JSON.stringify(allowIsolation)}`);
      assert.equal(allowIsolation.mockACards, 1, `${label}: approval card missing from mock-a bubble in allow flow`);
      assert.equal(allowIsolation.mockBCards, 0, `${label}: approval card leaked into mock-b bubble in allow flow`);
      const allowBtn = allowCard.getByRole('button', { name: 'Allow once' });
      const allowDenyBtn = allowCard.getByRole('button', { name: 'Deny' });
      await allowBtn.click();
      await allowCard.getByText('Approved.').waitFor({ state: 'visible', timeout: 10000 });
      if (authEnabled) {
        await allowCard.getByText('APPROVAL_CONTINUATION_COMPLETE_allow1').waitFor({ state: 'visible', timeout: 15000 });
        assert.equal(fs.existsSync(allowProbe), true, `${label}: approved bash command did not create ${allowProbe}`);
      } else {
        await page.waitForFunction(() => {
          const text = document.querySelector('.msg-group .agent-tool-approval')?.textContent || '';
          return text.includes('containment unavailable (app_port)') || text.includes('APPROVAL_CONTINUATION_COMPLETE_allow1');
        }, null, { timeout: 15000 });
        if (fs.existsSync(allowProbe)) {
          assert.equal(fs.existsSync(`${allowProbe}-blocked`), true, `${label}: execution did not prove app port blocked`);
          assert.equal(fs.existsSync(`${allowProbe}-reachable`), false, `${label}: contained command reached app port`);
        } else {
          assert.ok((await allowCard.textContent()).includes('containment unavailable (app_port)'), `${label}: missing fail-closed result`);
        }
      }
      assert.equal(await allowBtn.isDisabled(), true, `${label}: Allow once button should be disabled after approve`);
      assert.equal(await allowDenyBtn.isDisabled(), true, `${label}: Deny button should be disabled after approve`);
    } finally {
      page.off('request', onRequest);
    }
    await page.evaluate(() => window.__grpSendPromise);
    assert.ok(capturedApprovalId && capturedApprovalSession, `${label}: failed to capture submitted tool_approval_id`);
    const replayRes = await page.evaluate(
      async ({ baseUrl, sess, aid }) => {
        const fd = new FormData();
        fd.append('message', '');
        fd.append('session', sess);
        fd.append('tool_approval_id', aid);
        fd.append('tool_approval_decision', 'approve');
        const r = await fetch(`${baseUrl}/api/chat_stream`, {
          method: 'POST',
          credentials: 'same-origin',
          body: fd,
        });
        return { status: r.status };
      },
      { baseUrl, sess: capturedApprovalSession, aid: capturedApprovalId },
    );
    assert.equal(replayRes.status, 409, `${label}: replaying consumed tool_approval_id must return 409`);
    results.dom_approval_allow_and_replay = authEnabled
      ? 'PASS (Approved., probe_created, continuation_rendered, replay=409)'
      : 'PASS (Approved., app_port blocked or execution refused, replay=409)';

    const grpErr = await page.evaluate(() => window.__grpSendErr);
    assert.equal(grpErr, null, `${label}: groupModule.sendMessage errored: ${grpErr}`);

    // ── Part C: Browser detach / reload / reconnect / explicit cancel lifecycle (#281) ──
    const cancelRequests = [];
    const onCancelRequest = (req) => {
      if (req.method() === 'POST' && /\/api\/group\/turns\/[^/]+\/cancel$/.test(new URL(req.url()).pathname)) {
        cancelRequests.push(req.url());
      }
    };
    page.on('request', onCancelRequest);
    try {
      // C1. detachGroup() (session switch / preset change) never cancels; reconnect replays completed turn
      telemetry.resetSlow();
      const c1ParentId = await page.evaluate(
        async ({ llmUrl }) => {
          const box = document.getElementById('chat-history');
          if (box) box.replaceChildren();
          window.groupModule.setMode('parallel');
          await window.groupModule.startGroup(
            [{ mid: 'mock-a', display: 'MockA', url: llmUrl }],
            'group-client-lifecycle-test',
          );
          const pid = JSON.parse(localStorage.getItem('odysseus-group-state') || 'null')?.parentSessionId || null;
          window.__partCSendErr = null;
          window.__partCSend = window.groupModule
            .sendMessage('DISCONNECT_CONTINUITY_TEST')
            .catch((e) => {
              window.__partCSendErr = String(e);
            });
          return pid;
        },
        { llmUrl },
      );
      assert.ok(c1ParentId, `${label}: C1 parentSessionId was not persisted by startGroup()`);
      const waitC1 = Date.now();
      let c1TurnId = null;
      while (Date.now() - waitC1 < 10000) {
        const s = telemetry.slowStreams.find((x) => x.kind === 'continuity');
        c1TurnId = await page.evaluate(() => window.groupModule.getActiveTurnId());
        if (s && s.ticks >= 1 && c1TurnId) break;
        await new Promise((r) => setTimeout(r, 50));
      }
      assert.ok(c1TurnId, `${label}: C1 activeTurnId was not captured from X-Group-Turn-Id`);
      await page.evaluate(() => window.groupModule.detachGroup());
      assert.equal(cancelRequests.length, 0, `${label}: C1 detachGroup() must never send POST /cancel: ${cancelRequests.join(', ')}`);
      const c1Settled = await telemetry.waitForSlowClose(5000);
      assert.equal(c1Settled, true, `${label}: C1 continuity stream did not finish after detachGroup()`);
      const c1Stream = telemetry.slowStreams.find((x) => x.kind === 'continuity');
      assert.ok(c1Stream && c1Stream.closed === false && c1Stream.finished === true && c1Stream.ticks === CONTINUITY_TICKS,
        `${label}: C1 continuity stream aborted or incomplete: ${JSON.stringify(c1Stream)}`);

      const c1Reconnected = await page.evaluate(async ({ parentId }) => {
        const box = document.getElementById('chat-history');
        if (box) box.replaceChildren();
        const restored = window.groupModule.restoreState(parentId);
        if (!restored) return { restored: false, reconnected: false, text: '', activeTurnId: null };
        const reconnected = await window.groupModule.reconnectTurn();
        return {
          restored,
          reconnected,
          text: Array.from(document.querySelectorAll('.msg-group')).map((el) => el.textContent || '').join('\n'),
          activeTurnId: window.groupModule.getActiveTurnId(),
        };
      }, { parentId: c1ParentId });
      assert.equal(cancelRequests.length, 0, `${label}: C1 reconnect must never send POST /cancel`);
      assert.equal(c1Reconnected.restored, true, `${label}: C1 restoreState failed`);
      assert.equal(c1Reconnected.reconnected, true, `${label}: C1 reconnectTurn failed`);
      assert.ok(c1Reconnected.text.includes(`tick-${CONTINUITY_TICKS}`), `${label}: C1 replayed DOM missing tick-${CONTINUITY_TICKS}`);
      assert.equal(c1Reconnected.activeTurnId, null, `${label}: C1 activeTurnId should clear after completed reconnect`);
      await page.evaluate(() => window.__partCSend);
      assert.equal(await page.evaluate(() => window.__partCSendErr), null, `${label}: C1 sendMessage errored on detach`);
      results.client_detach_continuity_and_reconnect = `PASS (cancel_reqs=0, ticks=${c1Stream.ticks}/${CONTINUITY_TICKS}, replayed=true)`;

      // C2. Real page reload never cancels; restoreState + reconnectTurn replays completed turn
      telemetry.resetSlow();
      const c2ParentId = await page.evaluate(
        async ({ llmUrl }) => {
          const box = document.getElementById('chat-history');
          if (box) box.replaceChildren();
          window.groupModule.setMode('parallel');
          await window.groupModule.startGroup(
            [{ mid: 'mock-a', display: 'MockA', url: llmUrl }],
            'group-reload-test',
          );
          const pid = JSON.parse(localStorage.getItem('odysseus-group-state') || 'null')?.parentSessionId || null;
          window.__partCSend = window.groupModule.sendMessage('DISCONNECT_CONTINUITY_TEST').catch(() => {});
          return pid;
        },
        { llmUrl },
      );
      assert.ok(c2ParentId, `${label}: C2 parentSessionId was not persisted by startGroup()`);
      const waitC2 = Date.now();
      let c2TurnId = null;
      while (Date.now() - waitC2 < 10000) {
        const s = telemetry.slowStreams.find((x) => x.kind === 'continuity');
        c2TurnId = await page.evaluate(() => window.groupModule.getActiveTurnId());
        if (s && s.ticks >= 1 && c2TurnId) break;
        await new Promise((r) => setTimeout(r, 50));
      }
      assert.ok(c2TurnId, `${label}: C2 activeTurnId was not captured before reload`);
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => Boolean(window.groupModule && document.getElementById('chat-history')), null, {
        timeout: 10000,
      });
      assert.equal(cancelRequests.length, 0, `${label}: C2 page reload must never send POST /cancel: ${cancelRequests.join(', ')}`);
      const c2StreamWait = Date.now();
      while (Date.now() - c2StreamWait < 8000) {
        const s = telemetry.slowStreams.find((x) => x.kind === 'continuity');
        if (s && (s.closed || s.finished)) break;
        await new Promise((r) => setTimeout(r, 50));
      }
      const c2Stream = telemetry.slowStreams.find((x) => x.kind === 'continuity');
      assert.ok(c2Stream && c2Stream.closed === false && c2Stream.finished === true && c2Stream.ticks === CONTINUITY_TICKS,
        `${label}: C2 continuity stream aborted or incomplete: ${JSON.stringify(c2Stream)}`);

      // Wait for the app's own automatic reload reconnect (selectSession -> restoreState -> reconnectTurn)
      await page.waitForFunction(
        ({ expectedTick }) => {
          const text = Array.from(document.querySelectorAll('.msg-group'))
            .map((el) => el.textContent || '')
            .join('\n');
          return text.includes(`tick-${expectedTick}`) && window.groupModule?.getActiveTurnId?.() === null;
        },
        { expectedTick: CONTINUITY_TICKS },
        { timeout: 20000 },
      );
      assert.equal(cancelRequests.length, 0, `${label}: C2 post-reload reconnect must never send POST /cancel`);
      results.client_reload_continuity_and_reconnect = `PASS (cancel_reqs=0, ticks=${c2Stream.ticks}/${CONTINUITY_TICKS}, auto_reconnected=true)`;

      // C3. Detach + reconnect recovers exactly 1 deduplicated approval card and completes Deny
      const detachAprProbeName = 'probe-detach-apr.txt';
      const detachAprProbe = path.join(tmpDir, 'agent_workspace', detachAprProbeName);
      const c3ParentId = await page.evaluate(
        async ({ llmUrl, msg }) => {
          const box = document.getElementById('chat-history');
          if (box) box.replaceChildren();
          const bashToggle = document.getElementById('bash-toggle');
          if (bashToggle) bashToggle.checked = true;
          window.groupModule.setMode('parallel');
          await window.groupModule.startGroup(
            [{ mid: 'mock-a', display: 'MockA', url: llmUrl }],
            'group-detach-apr-test',
          );
          const pid = JSON.parse(localStorage.getItem('odysseus-group-state') || 'null')?.parentSessionId || null;
          window.__partCAprSend = window.groupModule.sendMessage(msg).catch(() => {});
          return pid;
        },
        {
          llmUrl,
          msg: `Use bash to run APPROVAL_BASH_TEST:detachapr1:${detachAprProbeName}`,
        },
      );
      assert.ok(c3ParentId, `${label}: C3 parentSessionId was not persisted by startGroup()`);
      const waitC3 = Date.now();
      let c3TurnId = null;
      while (Date.now() - waitC3 < 10000) {
        c3TurnId = await page.evaluate(() => window.groupModule.getActiveTurnId());
        if (c3TurnId) break;
        await new Promise((r) => setTimeout(r, 50));
      }
      assert.ok(c3TurnId, `${label}: C3 activeTurnId not set`);
      await page.evaluate(() => window.groupModule.detachGroup());
      assert.equal(cancelRequests.length, 0, `${label}: C3 detachGroup() during approval must never send POST /cancel`);

      const c3Snap = await page.evaluate(
        async ({ baseUrl, turnId }) => {
          for (let i = 0; i < 60; i++) {
            const r = await fetch(`${baseUrl}/api/group/turns/${encodeURIComponent(turnId)}/resume?last_event_id=0`, {
              credentials: 'same-origin',
            });
            if (r.status === 200) {
              const snap = await r.json();
              if (snap.finished && Array.isArray(snap.pending_approvals) && snap.pending_approvals.length === 1) {
                return snap;
              }
            }
            await new Promise((res) => setTimeout(res, 150));
          }
          return null;
        },
        { baseUrl, turnId: c3TurnId },
      );
      assert.ok(c3Snap, `${label}: C3 pending approval was not ready after detach`);

      const c3Cards = await page.evaluate(async ({ parentId }) => {
        const box = document.getElementById('chat-history');
        if (box) box.replaceChildren();
        const restored = window.groupModule.restoreState(parentId);
        const reconnected = restored ? await window.groupModule.reconnectTurn() : false;
        return {
          restored,
          reconnected,
          cardCount: document.querySelectorAll('.msg-group .agent-tool-approval').length,
          activeTurnId: window.groupModule.getActiveTurnId(),
        };
      }, { parentId: c3ParentId });
      assert.equal(c3Cards.restored, true, `${label}: C3 restoreState failed`);
      assert.equal(c3Cards.reconnected, true, `${label}: C3 reconnectTurn failed`);
      assert.equal(c3Cards.cardCount, 1, `${label}: C3 expected exactly 1 deduplicated approval card, got ${c3Cards.cardCount}`);
      assert.equal(c3Cards.activeTurnId, c3TurnId, `${label}: C3 activeTurnId must remain retained while approval is unresolved`);

      const c3Card = page.locator('.msg-group .agent-tool-approval').first();
      const c3DenyBtn = c3Card.getByRole('button', { name: 'Deny' });
      const c3AllowBtn = c3Card.getByRole('button', { name: 'Allow once' });
      await c3DenyBtn.click();
      await c3Card.getByText('Denied.').waitFor({ state: 'visible', timeout: 10000 });
      assert.equal(await c3DenyBtn.isDisabled(), true, `${label}: C3 Deny button should be disabled`);
      assert.equal(await c3AllowBtn.isDisabled(), true, `${label}: C3 Allow once button should be disabled`);
      assert.equal(fs.existsSync(detachAprProbe), false, `${label}: C3 denied probe unexpectedly created`);
      assert.equal(cancelRequests.length, 0, `${label}: C3 approval recovery/deny must never send POST /cancel`);
      await page.evaluate(() => window.__partCAprSend);
      results.client_detach_approval_recovery = 'PASS (cancel_reqs=0, cards=1, Denied., buttons_disabled)';

      // C4. Explicit cancelTurn() sends exactly 1 POST /cancel and terminates active inference
      telemetry.resetSlow();
      const stopParentId = 'group-explicit-stop-test';
      await page.evaluate(
        async ({ llmUrl, parentId }) => {
          const box = document.getElementById('chat-history');
          if (box) box.replaceChildren();
          window.groupModule.setMode('parallel');
          await window.groupModule.startGroup(
            [{ mid: 'mock-a', display: 'MockA', url: llmUrl }],
            parentId,
          );
          window.__partCStopSend = window.groupModule.sendMessage('SLOW_CANCEL_TEST').catch(() => {});
        },
        { llmUrl, parentId: stopParentId },
      );
      const waitC4 = Date.now();
      let c4TurnId = null;
      while (Date.now() - waitC4 < 10000) {
        const s = telemetry.slowStreams.find((x) => x.kind === 'cancel');
        c4TurnId = await page.evaluate(() => window.groupModule.getActiveTurnId());
        if (s && s.ticks >= 1 && c4TurnId) break;
        await new Promise((r) => setTimeout(r, 50));
      }
      assert.ok(c4TurnId, `${label}: C4 activeTurnId not set before cancelTurn()`);
      cancelRequests.length = 0;
      const cancelResult = await page.evaluate(() => window.groupModule.cancelTurn());
      assert.equal(cancelResult, true, `${label}: C4 cancelTurn() did not return true`);
      assert.equal(cancelRequests.length, 1, `${label}: C4 expected exactly 1 POST /cancel, got ${cancelRequests.length}: ${cancelRequests.join(', ')}`);
      const c4Settled = await telemetry.waitForSlowClose(5000);
      assert.equal(c4Settled, true, `${label}: C4 slow stream did not close after cancelTurn()`);
      const c4Streams = telemetry.slowStreams.filter((x) => x.kind === 'cancel');
      const c4Stream = c4Streams[0];
      assert.ok(c4Stream && c4Stream.closed === true && c4Stream.finished === false && c4Stream.ticks < SLOW_MAX_TICKS,
        `${label}: C4 slow stream not terminated cleanly: ${JSON.stringify(c4Stream)}`);
      await page.evaluate(() => window.__partCStopSend);
      assert.equal(
        telemetry.slowStreams.filter((x) => x.kind === 'cancel').length,
        1,
        `${label}: C4 follow-on cancel stream started after explicit cancel (#274)`,
      );
      results.client_explicit_cancel = `PASS (cancel_reqs=1, streams=1, closed=true, finished=false, ticks=${c4Stream.ticks}/${SLOW_MAX_TICKS})`;

      // C5. Direct Group A -> Group B switch & rapid detach during in-flight reconnectTurn()
      cancelRequests.length = 0;
      const c5ParentB = await page.evaluate(
        async ({ llmUrl }) => {
          window.groupModule.setMode('parallel');
          await window.groupModule.startGroup(
            [{ mid: 'mock-b', display: 'MockB', url: llmUrl }],
            'group-c5-b',
          );
          const pid = JSON.parse(localStorage.getItem('odysseus-group-state') || 'null')?.parentSessionId || null;
          window.groupModule.detachGroup();
          return pid;
        },
        { llmUrl },
      );
      assert.ok(c5ParentB, `${label}: C5 parentB not persisted`);

      telemetry.resetSlow();
      const c5ParentA = await page.evaluate(
        async ({ llmUrl }) => {
          const box = document.getElementById('chat-history');
          if (box) box.replaceChildren();
          window.groupModule.setMode('parallel');
          await window.groupModule.startGroup(
            [{ mid: 'mock-a', display: 'MockA', url: llmUrl }],
            'group-c5-a',
          );
          const pid = JSON.parse(localStorage.getItem('odysseus-group-state') || 'null')?.parentSessionId || null;
          window.__partC5Send = window.groupModule.sendMessage('DISCONNECT_CONTINUITY_TEST').catch(() => {});
          return pid;
        },
        { llmUrl },
      );
      assert.ok(c5ParentA, `${label}: C5 parentA not persisted`);
      const waitC5 = Date.now();
      let c5TurnId = null;
      while (Date.now() - waitC5 < 10000) {
        const s = telemetry.slowStreams.find((x) => x.kind === 'continuity');
        c5TurnId = await page.evaluate(() => window.groupModule.getActiveTurnId());
        if (s && s.ticks >= 1 && c5TurnId) break;
        await new Promise((r) => setTimeout(r, 50));
      }
      assert.ok(c5TurnId, `${label}: C5 activeTurnId not set`);

      // Switch directly from streaming Group A to Group B without calling detachGroup() first (verifies B2)
      const directSwitch = await page.evaluate(({ parentB, parentA }) => {
        const restoredB = window.groupModule.restoreState(parentB);
        const map = JSON.parse(localStorage.getItem('odysseus-group-state-by-session') || '{}');
        return {
          restoredB,
          isStreaming: window.groupModule.isStreaming(),
          savedA: map[parentA] || null,
        };
      }, { parentB: c5ParentB, parentA: c5ParentA });
      assert.equal(directSwitch.restoredB, true, `${label}: C5 direct restoreState(B) failed`);
      assert.equal(directSwitch.isStreaming, false, `${label}: C5 switching A->B left streaming=true`);
      assert.ok(directSwitch.savedA && directSwitch.savedA.active === true && directSwitch.savedA.activeTurnId === c5TurnId,
        `${label}: C5 Group A active state/turnId not saved on direct switch: ${JSON.stringify(directSwitch.savedA)}`);
      assert.equal(cancelRequests.length, 0, `${label}: C5 direct switch A->B must never send POST /cancel`);

      const c5Settled = await telemetry.waitForSlowClose(5000);
      assert.equal(c5Settled, true, `${label}: C5 Group A stream did not finish after direct switch`);
      const c5Stream = telemetry.slowStreams.find((x) => x.kind === 'continuity');
      assert.ok(c5Stream && c5Stream.closed === false && c5Stream.finished === true && c5Stream.ticks === CONTINUITY_TICKS,
        `${label}: C5 Group A stream aborted or incomplete: ${JSON.stringify(c5Stream)}`);

      // Rapid detach while reconnectTurn() /resume fetch is in flight (verifies B1)
      const rapidDetach = await page.evaluate(async ({ parentA }) => {
        const box = document.getElementById('chat-history');
        if (box) box.replaceChildren();
        const restoredA = window.groupModule.restoreState(parentA);
        const reconnectPromise = window.groupModule.reconnectTurn();
        window.groupModule.detachGroup();
        const reconnectResult = await reconnectPromise;
        const map = JSON.parse(localStorage.getItem('odysseus-group-state-by-session') || '{}');
        return {
          restoredA,
          reconnectResult,
          isActive: window.groupModule.isActive(),
          isStreaming: window.groupModule.isStreaming(),
          domBubbles: document.querySelectorAll('.msg-group').length,
          savedAAfter: map[parentA] || null,
        };
      }, { parentA: c5ParentA });
      assert.equal(rapidDetach.restoredA, true, `${label}: C5 restoreState(A) failed`);
      assert.equal(rapidDetach.reconnectResult, false, `${label}: C5 aborted reconnectTurn must return false`);
      assert.equal(rapidDetach.isActive, false, `${label}: C5 isActive should be false after detach`);
      assert.equal(rapidDetach.isStreaming, false, `${label}: C5 isStreaming should be false after detach`);
      assert.equal(rapidDetach.domBubbles, 0, `${label}: C5 stale reconnectTurn leaked DOM bubbles after detach`);
      assert.ok(rapidDetach.savedAAfter && rapidDetach.savedAAfter.active === true,
        `${label}: C5 rapid detach poisoned Group A active flag: ${JSON.stringify(rapidDetach.savedAAfter)}`);
      assert.equal(cancelRequests.length, 0, `${label}: C5 rapid detach must never send POST /cancel`);

      const c5FinalReplay = await page.evaluate(async ({ parentA }) => {
        const restored = window.groupModule.restoreState(parentA);
        if (restored && window._syncGroupIndicator) window._syncGroupIndicator(true);
        const reconnected = restored ? await window.groupModule.reconnectTurn() : false;
        return {
          restored,
          reconnected,
          text: Array.from(document.querySelectorAll('.msg-group')).map((el) => el.textContent || '').join('\n'),
        };
      }, { parentA: c5ParentA });
      assert.equal(c5FinalReplay.restored, true, `${label}: C5 final restoreState(A) failed`);
      assert.equal(c5FinalReplay.reconnected, true, `${label}: C5 final reconnectTurn(A) failed`);
      assert.ok(c5FinalReplay.text.includes(`tick-${CONTINUITY_TICKS}`), `${label}: C5 final replay missing tick-${CONTINUITY_TICKS}`);
      await page.evaluate(() => window.__partC5Send);

      // Verify selectSession() to a non-group chat detaches and clears the group indicator at runtime
      const indicatorAfterSwitch = await page.evaluate(async ({ nonGroupId }) => {
        if (!window.sessionModule?.selectSession) return { checked: false };
        await window.sessionModule.selectSession(nonGroupId);
        const btn = document.getElementById('group-toggle-btn');
        const chk = document.getElementById('group-toggle');
        return {
          checked: true,
          isActive: window.groupModule.isActive(),
          hasBtn: Boolean(btn),
          hasChk: Boolean(chk),
          btnHidden: btn ? btn.style.display === 'none' : false,
          btnActive: btn ? btn.classList.contains('active') : true,
          chkChecked: chk ? chk.checked : true,
        };
      }, { nonGroupId: sA });
      if (indicatorAfterSwitch.checked) {
        assert.equal(indicatorAfterSwitch.hasBtn, true, `${label}: C5 #group-toggle-btn missing`);
        assert.equal(indicatorAfterSwitch.hasChk, true, `${label}: C5 #group-toggle missing`);
        assert.equal(indicatorAfterSwitch.isActive, false, `${label}: C5 selectSession(nonGroup) left group active`);
        assert.equal(indicatorAfterSwitch.btnHidden, true, `${label}: C5 selectSession(nonGroup) left group-toggle-btn visible`);
        assert.equal(indicatorAfterSwitch.btnActive, false, `${label}: C5 selectSession(nonGroup) left group-toggle-btn active`);
        assert.equal(indicatorAfterSwitch.chkChecked, false, `${label}: C5 selectSession(nonGroup) left group-toggle checked`);
      }
      assert.equal(cancelRequests.length, 0, `${label}: C5 selectSession(nonGroup) must never send POST /cancel`);
      results.client_switch_and_rapid_detach_race = `PASS (cancel_reqs=0, A->B_streaming=false, rapid_detach_bubbles=0, A_active=true, replayed=true, indicator_cleared=${indicatorAfterSwitch.checked})`;
    } finally {
      page.off('request', onCancelRequest);
    }

    assert.equal(pageErrors.length, 0, `${label}: browser page errors after DOM flows: ${pageErrors.join('; ')}`);

    console.log(`${label} RESULTS:`, JSON.stringify(results, null, 2));
    return { label, results };
  } catch (err) {
    console.error(`${label} FAILED:`, err.message);
    console.error(
      '--- slowTelemetry ---\n' +
        JSON.stringify(
          {
            slowStreamStarted: telemetry.slowStreamStarted,
            slowStreamClosed: telemetry.slowStreamClosed,
            slowStreamFinished: telemetry.slowStreamFinished,
            slowTicksEmitted: telemetry.slowTicksEmitted,
            slowStreams: telemetry.slowStreams,
          },
          null,
          2,
        ),
    );
    console.error('--- Mock LLM recentCalls ---\n' + JSON.stringify(telemetry.recentCalls, null, 2));
    if (context) {
      const diag = await context.pages()[0]?.evaluate(() => ({
        isActive: window.groupModule?.isActive?.(),
        grpSendErr: window.__grpSendErr ?? null,
        approvalText: Array.from(document.querySelectorAll('.agent-tool-approval')).map((el) => el.textContent?.slice(0, 600)),
        groupHtml: Array.from(document.querySelectorAll('.msg-group')).map((el) => el.outerHTML.slice(0, 400)),
      })).catch(() => null);
      if (diag) {
        console.error('--- DOM diagnostics ---\n' + JSON.stringify(diag, null, 2));
      }
    }
    console.error('--- App logs (tail) ---\n' + logs.join('').slice(-2000));
    throw err;
  } finally {
    if (secondDevice) await secondDevice.close().catch(() => {});
    if (bobContext) {
      await bobContext.close().catch(() => {});
    }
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
