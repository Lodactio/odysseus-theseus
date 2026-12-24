import assert from 'node:assert/strict';
import { beforeEach, mock, test } from 'node:test';

const storage = new Map();
globalThis.localStorage = {
  getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value),
};
globalThis.document = { hidden: true };
globalThis.window = {};
let source;
globalThis.EventSource = class { constructor() { source = this; } close() {} };

const jobs = await import('../static/js/research/jobs.js');

const reply = (body, status = 200) => ({
  ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body),
});
let starts;
let onStart;
let onStatus;
beforeEach(() => {
  starts = [];
  onStart = () => reply({ session_id: 'rp-1' });
  onStatus = () => reply({ status: 'running' });
  jobs.clearAll();
  globalThis.fetch = async (url, options = {}) => {
    if (url.endsWith('/start')) { starts.push(JSON.parse(options.body)); return onStart(); }
    if (url.includes('/status/')) return onStatus();
    return reply({});
  };
});

test('a retry after a lost answer asks for the same research', async () => {
  onStart = () => { throw new TypeError('network down'); };
  const job = await jobs.startJob('q', { max_rounds: 2 });
  assert.equal(job.status, 'error');
  onStart = () => reply({ session_id: 'rp-1' });
  await jobs.retryJob(job.id);
  assert.equal(job.id, 'rp-1');
  assert.match(starts[0].repeat_key, /^[0-9a-f]{32}$/);
  assert.equal(starts[1].repeat_key, starts[0].repeat_key);
});

test('a retry after an answer is new research', async () => {
  onStart = () => reply({ detail: 'no model' }, 400);
  const job = await jobs.startJob('q', {});
  onStart = () => reply({ session_id: 'rp-2' });
  await jobs.retryJob(job.id);
  assert.notEqual(starts[1].repeat_key, starts[0].repeat_key);
});

test('research stays listed as running while the server restarts', async () => {
  const waits = [];
  const timers = mock.method(globalThis, 'setTimeout', call => { waits.push(call); });
  const job = await jobs.startJob('q', {});
  source.onerror();
  for (const answer of [() => { throw new TypeError('refused'); }, () => reply({}, 502)]) {
    onStatus = answer;
    await waits.shift()();
    assert.equal(job.status, 'running');
  }
  onStatus = () => reply({ status: 'running', progress: { phase: 'resuming', round: 2 } });
  await waits.shift()();
  assert.equal(jobs.formatPhase(job.progress, 8), 'Round 2/8: Resuming after an interruption...');
  onStatus = () => reply({ status: 'done' });
  await waits.shift()();
  assert.equal(job.status, 'done');
  timers.mock.restore();
});
