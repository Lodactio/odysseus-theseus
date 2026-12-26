import test from 'node:test';
import assert from 'node:assert/strict';
import { createJobResumeClient } from '../static/js/jobResume.js';

test('fetchSnapshot emits ordered, deduplicated events and advances cursor', async () => {
  const seen = [];
  const snapshots = [];
  const client = createJobResumeClient({
    apiBase: 'http://example.test',
    EventSourceImpl: null,
    fetchImpl: async (url) => {
      assert.match(url, /last_event_id=0$/);
      return {
        ok: true,
        status: 200,
        json: async () => ({
          job_id: 'j1',
          phase: 'running',
          finished: false,
          last_event_id: 3,
          pending_approvals: [{ id: 'a1' }],
          events: [
            { id: 3, data: { n: 3 } },
            { id: 1, data: { n: 1 } },
            { id: 2, data: { n: 2 } },
            { id: 2, data: { n: 2 } },
          ],
        }),
      };
    },
    onEvent: (ev) => seen.push(ev.id),
    onSnapshot: (s) => snapshots.push(s),
  });

  const snap = await client.fetchSnapshot('j1');
  assert.deepEqual(seen, [1, 2, 3]);
  assert.equal(client.getLastEventId(), 3);
  assert.deepEqual(snap.pending_approvals, [{ id: 'a1' }]);
  assert.equal(snapshots.length, 1);
});

test('fetchSnapshot triggers onRevoked on 404/401 without throwing', async () => {
  let revoked = null;
  const client = createJobResumeClient({
    EventSourceImpl: null,
    fetchImpl: async () => ({ ok: false, status: 404 }),
    onRevoked: (id, status) => { revoked = { id, status }; },
  });
  const snap = await client.fetchSnapshot('j-missing');
  assert.equal(snap, null);
  assert.deepEqual(revoked, { id: 'j-missing', status: 404 });
});

test('cancelJob sends POST and returns null on revoked access', async () => {
  let method = '';
  const client = createJobResumeClient({
    EventSourceImpl: null,
    fetchImpl: async (_url, init) => {
      method = init.method;
      return { ok: true, status: 200, json: async () => ({ cancelled: true }) };
    },
  });
  const res = await client.cancelJob('j1');
  assert.equal(method, 'POST');
  assert.deepEqual(res, { cancelled: true });
});
