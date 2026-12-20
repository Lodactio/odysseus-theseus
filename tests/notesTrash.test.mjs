import test from 'node:test';
import assert from 'node:assert/strict';
import { countText, deletedText, purgeTime, removalText, retentionText, trashSnippet, trashTitle } from '../frontend/src/features/notes/domain/trashText.js';
import { createTrash } from '../frontend/src/features/notes/application/trash.js';
import { createNotesApi } from '../frontend/src/features/notes/infrastructure/http.js';

// Server timestamps are naive UTC.
const DELETED = '2026-12-10T12:00:00';
const at = iso => new Date(`${iso}Z`);

test('the removal time is deleted_at plus the server retention, not a number of our own', () => {
  assert.equal(purgeTime(DELETED, 30).toISOString(), '2027-01-09T12:00:00.000Z');
  assert.equal(purgeTime(DELETED, 7).toISOString(), '2026-12-17T12:00:00.000Z');
  assert.equal(purgeTime(DELETED, null), null, 'unknown retention: no date');
  assert.equal(purgeTime(null, 30), null);
  assert.equal(purgeTime('not a date', 30), null);
  assert.equal(purgeTime('2026-12-10T12:00:00+00:00', 1).toISOString(), '2026-12-11T12:00:00.000Z', 'an offset is kept as given');
});

test('the removal line counts down in days, then hours, then says the next sweep', () => {
  assert.equal(removalText(DELETED, 30, at('2026-12-10T12:00:00')), 'Removed for good in 30 days');
  assert.equal(removalText(DELETED, 30, at('2026-12-10T12:00:05')), 'Removed for good in 30 days', 'just deleted: the full retention');
  assert.equal(removalText(DELETED, 30, at('2027-01-07T11:00:00')), 'Removed for good in 3 days');
  assert.equal(removalText(DELETED, 30, at('2027-01-08T10:00:00')), 'Removed for good in 2 days');
  assert.equal(removalText(DELETED, 30, at('2027-01-09T07:30:00')), 'Removed for good in about 5 hours');
  assert.equal(removalText(DELETED, 30, at('2027-01-09T11:30:00')), 'Removed for good within the hour');
  assert.equal(removalText(DELETED, 30, at('2027-01-09T12:00:01')), 'Removed for good at the next sweep');
  assert.equal(removalText(DELETED, 0, at('2026-12-10T12:00:01')), 'Removed for good at the next sweep', 'retention 0: the sweep takes what is left');
  assert.equal(removalText(DELETED, null, at('2026-12-10T12:00:00')), '');
  // A different retention moves the date with it.
  assert.equal(removalText(DELETED, 90, at('2026-12-10T12:00:00')), 'Removed for good in 90 days');
});

test('the deleted line reads as a sentence', () => {
  assert.equal(deletedText('2026-12-10T12:00:00', at('2026-12-10T12:00:30')), 'Deleted just now');
  assert.equal(deletedText('2026-12-10T12:00:00', at('2026-12-10T12:05:00')), 'Deleted 5 min ago');
  // Local times, so "earlier today" is today in every zone.
  const morning = new Date(2026, 11, 10, 9, 0).toISOString();
  assert.match(deletedText(morning, new Date(2026, 11, 10, 15, 0)), /^Deleted at \d/, 'earlier today: a bare clock');
  const older = deletedText('2026-11-01T12:00:00', at('2026-12-10T12:00:00'));
  assert.ok(older.startsWith('Deleted ') && !older.startsWith('Deleted at'), older);
  assert.equal(deletedText(null, at('2026-12-10T12:00:00')), 'Deleted');
});

test('title and snippet: the title, else the first words; markdown marks and task boxes are not shown', () => {
  assert.equal(trashTitle({ title: '  Trip  ', content: '' }), 'Trip');
  assert.equal(trashTitle({ title: '', content: '## Pack\n- [ ] cabin bag' }), 'Pack cabin bag');
  assert.equal(trashTitle({ title: '', content: '', note_type: 'drawing' }), 'Drawing');
  assert.equal(trashTitle({}), 'Untitled note');
  assert.equal(trashSnippet({ title: 'Trip', content: '- [x] **passport**\n- [ ] ![img](/api/upload/1) tickets' }), 'passport tickets');
  assert.equal(trashSnippet({ title: '', content: 'short' }), '', 'an untitled short note is all title');
  const long = 'word '.repeat(80);
  const snip = trashSnippet({ title: 'T', content: long });
  assert.ok(snip.endsWith('…') && Array.from(snip).length <= 161);
});

test('the intro says how long the Trash keeps a note', () => {
  assert.match(retentionText(30), /30 days/);
  assert.match(retentionText(1), /1 day,/);
  assert.match(retentionText(0), /removed at once/);
  assert.match(retentionText(null), /until they are removed/);
  assert.equal(countText(1, 'one', '{n} many'), 'one');
  assert.equal(countText(3, 'one', '{n} many'), '3 many');
});

function harness({ confirm = true, fail = {} } = {}) {
  const calls = [];
  const effects = { toasts: [], errors: [], confirms: [], changed: 0 };
  let trashed = [
    { id: 'a', title: 'A', deleted_at: '2026-12-10T12:00:00' },
    { id: 'b', title: 'B', deleted_at: '2026-12-09T12:00:00', archived: true },
    { id: 'c', title: 'C', deleted_at: '2026-12-08T12:00:00' },
  ];
  const err = status => Object.assign(new Error('x'), { status });
  const api = {
    listTrash: async () => { calls.push(['list']); if (fail.list) throw err(500); return { notes: trashed, retention_days: 14, me: 'me' }; },
    restoreTrashed: async id => { calls.push(['restore', id]); if (fail[id]) throw err(fail[id]); const n = trashed.find(t => t.id === id); trashed = trashed.filter(t => t.id !== id); return { ...n, deleted_at: undefined }; },
    purgeTrashed: async id => { calls.push(['purge', id]); if (fail[id]) throw err(fail[id]); trashed = trashed.filter(t => t.id !== id); return { ok: true }; },
  };
  const trash = createTrash({
    api,
    effects: {
      confirm: async (message, options) => { effects.confirms.push({ message, ...options }); return confirm; },
      showToast: m => effects.toasts.push(m),
      showError: m => effects.errors.push(m),
      notesChanged: async () => { effects.changed += 1; },
    },
  });
  return { trash, calls, effects };
}

test('load keeps the notes and the retention the server sent', async () => {
  const { trash } = harness();
  const snap = await trash.load();
  assert.deepEqual(snap.notes.map(n => n.id), ['a', 'b', 'c']);
  assert.equal(snap.retentionDays, 14);
  const { trash: broken } = harness({ fail: { list: true } });
  await assert.rejects(broken.load());
});

test('restore takes the note out of the Trash and re-reads the notes list', async () => {
  const { trash, calls, effects } = harness();
  await trash.load();
  assert.equal(await trash.restore('a'), true);
  assert.equal(await trash.restore('b'), true);
  assert.deepEqual(calls.slice(1), [['restore', 'a'], ['restore', 'b']]);
  assert.deepEqual(trash.snapshot().notes.map(n => n.id), ['c']);
  assert.equal(effects.changed, 2);
  assert.deepEqual(effects.toasts, ['Restored', 'Restored to the archive']);
  assert.equal(effects.confirms.length, 0, 'restoring needs no confirm');
});

test('a restore the server refuses keeps the row; a 404 drops it', async () => {
  const { trash, effects } = harness({ fail: { a: 500, b: 404 } });
  await trash.load();
  assert.equal(await trash.restore('a'), false);
  assert.equal(await trash.restore('b'), true);
  assert.deepEqual(trash.snapshot().notes.map(n => n.id), ['a', 'c']);
  assert.equal(effects.changed, 0);
  assert.equal(effects.errors.length, 2);
});

test('delete forever asks first with a danger confirm, and does nothing when cancelled', async () => {
  const cancelled = harness({ confirm: false });
  await cancelled.trash.load();
  assert.equal(await cancelled.trash.purge('a'), false);
  assert.deepEqual(cancelled.calls, [['list']]);
  assert.equal(cancelled.effects.confirms[0].danger, true);
  assert.equal(cancelled.effects.confirms[0].confirmText, 'Delete forever');

  const { trash, calls, effects } = harness();
  await trash.load();
  assert.equal(await trash.purge('a'), true);
  assert.deepEqual(calls.at(-1), ['purge', 'a']);
  assert.deepEqual(trash.snapshot().notes.map(n => n.id), ['b', 'c']);
  assert.deepEqual(effects.toasts, ['Deleted forever']);
});

test('empty trash asks once, purges each note, and reports the ones that stayed', async () => {
  const { trash, calls, effects } = harness({ fail: { b: 500 } });
  await trash.load();
  assert.equal(await trash.empty(), 2);
  assert.equal(effects.confirms.length, 1);
  assert.match(effects.confirms[0].message, /all 3 notes/);
  assert.deepEqual(calls.slice(1), [['purge', 'a'], ['purge', 'b'], ['purge', 'c']]);
  assert.deepEqual(trash.snapshot().notes.map(n => n.id), ['b']);
  assert.deepEqual(effects.errors, ['Could not delete 1 note; it is still in the Trash']);

  const cancelled = harness({ confirm: false });
  await cancelled.trash.load();
  assert.equal(await cancelled.trash.empty(), 0);
  assert.deepEqual(cancelled.calls, [['list']]);
});

test('the HTTP port uses the Trash routes', async () => {
  const seen = [];
  const api = createNotesApi({
    origin: 'http://x',
    request: async (url, init = {}) => { seen.push([init.method || 'GET', url]); return { ok: true, status: 200, json: async () => ({ ok: true }) }; },
  });
  await api.listTrash();
  await api.restoreTrashed('n 1');
  await api.purgeTrashed('n1');
  assert.deepEqual(seen, [
    ['GET', 'http://x/api/notes/trash'],
    ['POST', 'http://x/api/notes/n%201/restore'],
    ['DELETE', 'http://x/api/notes/n1/purge'],
  ]);
});
