import test from 'node:test';
import assert from 'node:assert/strict';

import {
  folderSupportsThreading,
  formatParticipants,
  groupEmailsByThread,
  parseThreadedPreference,
  participantNames,
  threadKeyFor,
} from '../frontend/src/features/emailThreads/domain/threadGrouping.js';
import {
  dedupeThreadMessages,
  planConversation,
  rowHasConversation,
} from '../frontend/src/features/emailThreads/domain/conversation.js';
import { createThreadApi } from '../frontend/src/features/emailThreads/infrastructure/threadApi.js';
import {
  THREADED_LIST_KEY,
  loadThreadedPreference,
  saveThreadedPreference,
} from '../frontend/src/features/emailThreads/infrastructure/threadPreference.js';

const row = (uid, extra = {}) => ({
  uid,
  folder: 'INBOX',
  message_id: `<m${uid}@x>`,
  from_name: `Sender ${uid}`,
  from_address: `s${uid}@x.test`,
  date_epoch: 1000 - uid,
  is_read: true,
  thread_id: null,
  thread_size: 1,
  ...extra,
});

test('groups rows by thread_id and keeps the newest member at the first slot', () => {
  const emails = [
    row(1, { thread_id: 'A', thread_size: 3, date_epoch: 900 }),
    row(2, { thread_id: 'B', thread_size: 1, date_epoch: 800 }),
    row(3, { thread_id: 'A', thread_size: 3, date_epoch: 700, is_read: false }),
    row(4, { date_epoch: 600 }),
  ];
  const groups = groupEmailsByThread(emails);
  assert.deepEqual(groups.map(g => g.latest.uid), [1, 2, 4]);
  const a = groups[0];
  assert.equal(a.size, 3, 'server thread_size wins over the loaded count');
  assert.equal(a.hasUnread, true, 'any unread member marks the row unread');
  assert.deepEqual(a.memberUids, [1, 3]);
  assert.deepEqual(a.participants, ['Sender 3', 'Sender 1'], 'oldest sender first');
  assert.equal(groups[1].hasUnread, false);
});

test('rows without a thread id never merge, even with equal uids in other folders', () => {
  const groups = groupEmailsByThread([row(5), row(5, { folder: 'Sent' }), row(6)]);
  assert.equal(groups.length, 3);
  assert.notEqual(threadKeyFor(row(5)), threadKeyFor(row(5, { folder: 'Sent' })));
  assert.equal(threadKeyFor(row(5, { thread_id: 'T' })), 't:T');
});

test('the newest member is chosen by date even if the server order is off', () => {
  const groups = groupEmailsByThread([
    row(1, { thread_id: 'A', date_epoch: 10 }),
    row(2, { thread_id: 'A', date_epoch: 20 }),
  ]);
  assert.equal(groups[0].latest.uid, 2);
  assert.equal(groups[0].size, 2, 'loaded members count when thread_size is stale');
});

test('participants are unique per address and formatted compactly', () => {
  const names = participantNames([
    row(1, { from_name: 'Ann Lee', from_address: 'ann@x', date_epoch: 1 }),
    row(2, { from_name: 'Bob Roy', from_address: 'bob@x', date_epoch: 2 }),
    row(3, { from_name: 'Ann L.', from_address: 'ANN@x', date_epoch: 3 }),
  ]);
  assert.deepEqual(names, ['Ann Lee', 'Bob Roy']);
  assert.equal(formatParticipants(['Ann Lee']), 'Ann Lee');
  assert.equal(formatParticipants(['Ann Lee', 'Bob Roy']), 'Ann, Bob');
  assert.equal(formatParticipants(['Ann', 'Bob', 'Cat', 'Dan', 'Eve']), 'Ann, Bob +3');
  assert.equal(formatParticipants([]), '');
});

test('drafts and scheduled are never grouped', () => {
  assert.equal(folderSupportsThreading('INBOX'), true);
  assert.equal(folderSupportsThreading('[Gmail]/Sent Mail'), true);
  assert.equal(folderSupportsThreading('Drafts'), false);
  assert.equal(folderSupportsThreading('__scheduled__'), false);
});

test('threaded preference defaults on and round-trips through storage', () => {
  assert.equal(parseThreadedPreference(null), true);
  assert.equal(parseThreadedPreference('0'), false);
  assert.equal(parseThreadedPreference('1'), true);
  const store = new Map();
  const storage = { getItem: k => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, v) };
  assert.equal(loadThreadedPreference(storage), true);
  saveThreadedPreference(false, storage);
  assert.equal(store.get(THREADED_LIST_KEY), '0');
  assert.equal(loadThreadedPreference(storage), false);
  const broken = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); } };
  assert.equal(loadThreadedPreference(broken), true);
  assert.doesNotThrow(() => saveThreadedPreference(true, broken));
});

test('copies of one message across folders fold into one, preferring the open folder', () => {
  const out = dedupeThreadMessages([
    row(1, { folder: '[Gmail]/All Mail', message_id: '<a>', date_epoch: 1, is_read: true }),
    row(9, { folder: 'INBOX', message_id: '<a>', date_epoch: 1, is_read: false }),
    row(2, { folder: '[Gmail]/All Mail', message_id: '<b>', date_epoch: 2 }),
  ], 'INBOX');
  assert.equal(out.length, 2);
  assert.equal(out[0].folder, 'INBOX');
  assert.equal(out[0].uid, 9);
  assert.equal(out[0].is_read, true, 'read once any copy is seen');
});

test('conversation plan splits around the opened message and expands unread ones', () => {
  const thread = [
    row(1, { message_id: '<1>', date_epoch: 1 }),
    row(2, { message_id: '<2>', date_epoch: 2, is_read: false }),
    row(3, { message_id: '<3>', date_epoch: 3 }),
    row(4, { folder: 'Sent', message_id: '<4>', date_epoch: 4 }),
  ];
  const plan = planConversation(thread, row(3, { message_id: '<3>', date_epoch: 3 }), 'INBOX');
  assert.equal(plan.total, 4);
  assert.deepEqual(plan.before.map(e => e.email.uid), [1, 2]);
  assert.deepEqual(plan.before.map(e => e.expanded), [false, true]);
  assert.deepEqual(plan.after.map(e => e.email.uid), [4]);
});

test('conversation plan falls back to dates when the opened message is not indexed yet', () => {
  const plan = planConversation(
    [row(1, { message_id: '<1>', date_epoch: 1 }), row(5, { message_id: '<5>', date_epoch: 5 })],
    { uid: 3, folder: 'INBOX', message_id: '', date_epoch: 3 },
  );
  assert.deepEqual(plan.before.map(e => e.email.uid), [1]);
  assert.deepEqual(plan.after.map(e => e.email.uid), [5]);
  assert.equal(plan.total, 3);
});

test('only rows of multi-message conversations load the thread', () => {
  assert.equal(rowHasConversation(row(1, { thread_id: 'A', thread_size: 2 })), true);
  assert.equal(rowHasConversation(row(1, { thread_id: 'A', thread_size: 1 })), false);
  assert.equal(rowHasConversation(row(1, { thread_id: 'A', thread_size: 1 }), 2), true);
  assert.equal(rowHasConversation({ uid: 1, thread_size: 3 }), false, 'no ids to look up');
  assert.equal(rowHasConversation(null), false);
});

test('thread API builds the documented query strings', async () => {
  const calls = [];
  const fetchImpl = async (url) => {
    calls.push(url);
    return { ok: true, json: async () => ({ emails: [] }) };
  };
  const api = createThreadApi({ apiBase: 'http://h', fetchImpl });
  await api.fetchThread({ threadId: 'T 1', accountId: 'acc' });
  await api.fetchThread({ messageId: '<m@x>' });
  await api.fetchMessage({ uid: 42, folder: 'Sent Items', accountId: 'acc', markSeen: true });
  assert.deepEqual(calls, [
    'http://h/api/email/thread?thread_id=T+1&account_id=acc',
    'http://h/api/email/thread?message_id=%3Cm%40x%3E',
    'http://h/api/email/read/42?folder=Sent+Items&account_id=acc&mark_seen=true',
  ]);
  const failing = createThreadApi({ fetchImpl: async () => ({ ok: true, json: async () => ({ error: 'gone' }) }) });
  await assert.rejects(failing.fetchMessage({ uid: 1 }), /gone/);
  const http = createThreadApi({ fetchImpl: async () => ({ ok: false, status: 404 }) });
  await assert.rejects(http.fetchThread({ threadId: 'x' }), /HTTP 404/);
});
