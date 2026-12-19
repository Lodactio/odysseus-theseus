import test from 'node:test';
import assert from 'node:assert/strict';
import { createNotesPersistence } from '../frontend/src/features/notes/infrastructure/storage.js';
import { createNoteSession } from '../frontend/src/features/notes/application/noteSession.js';
import { diffHunks, mergeText, mergeTitle } from '../frontend/src/features/notes/domain/textMerge.js';

// --- The merge itself -------------------------------------------------------

test('edits to different lines on each side merge', () => {
  assert.equal(mergeText('a\nb\nc\nd', 'a\nB\nc\nd', 'a\nb\nc\nD'), 'a\nB\nc\nD');
});

test('ticking neighbouring checklist items on each side keeps both ticks', () => {
  const base = '- [ ] milk\n- [ ] eggs\n- [ ] bread';
  assert.equal(
    mergeText(base, '- [x] milk\n- [ ] eggs\n- [ ] bread', '- [ ] milk\n- [x] eggs\n- [ ] bread'),
    '- [x] milk\n- [x] eggs\n- [ ] bread',
  );
});

test('the same change on both sides is not a conflict', () => {
  assert.equal(mergeText('- [ ] a\n- [ ] b', '- [x] a\n- [ ] b', '- [x] a\n- [ ] b'), '- [x] a\n- [ ] b');
});

test('different changes to the same line conflict', () => {
  assert.equal(mergeText('a\nb\nc', 'a\nmine\nc', 'a\ntheirs\nc'), null);
});

test('two different insertions at the same place conflict', () => {
  assert.equal(mergeText('a\nb', 'a\nb\nmine', 'a\nb\ntheirs'), null);
});

test('an insertion at the top and one at the bottom merge', () => {
  assert.equal(mergeText('a\nb', 'a\nb\nlater', 'first\na\nb'), 'first\na\nb\nlater');
});

test('a deletion on one side and an edit elsewhere on the other merge', () => {
  assert.equal(mergeText('a\nb\nc\nd\ne', 'a\nc\nd\ne', 'a\nb\nc\nd\nE'), 'a\nc\nd\nE');
});

test('deleting a line the other side edited conflicts', () => {
  assert.equal(mergeText('a\nb\nc', 'a\nc', 'a\nB\nc'), null);
});

test('CRLF text merges as LF', () => {
  assert.equal(mergeText('a\r\nb', 'A\r\nb', 'a\r\nB'), 'A\nB');
});

test('the diff gives up instead of stalling on a huge rewrite', () => {
  const a = Array.from({ length: 2000 }, (_, i) => `a${i}`);
  const b = Array.from({ length: 2000 }, (_, i) => `b${i}`);
  assert.equal(diffHunks(a, b, 1000), null);
  assert.ok(diffHunks(a, b), 'within the default bound it completes');
});

test('applying the hunks of a diff gives the other text (random inputs)', () => {
  let seed = 7;
  const rand = n => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed % n; };
  const lines = () => Array.from({ length: rand(14) }, () => 'abcd'[rand(4)]);
  for (let round = 0; round < 1500; round++) {
    const a = lines();
    const b = lines();
    const out = [];
    let at = 0;
    for (const h of diffHunks(a, b)) {
      out.push(...a.slice(at, h.start), ...b.slice(h.sideStart, h.sideStart + h.sideLength));
      at = h.start + h.length;
    }
    out.push(...a.slice(at));
    assert.deepEqual(out, b);
    // One side unchanged: the merge is the other side.
    assert.equal(mergeText(a.join('\n'), b.join('\n'), a.join('\n')), b.join('\n'));
    assert.equal(mergeText(a.join('\n'), a.join('\n'), b.join('\n')), b.join('\n'));
  }
});

test('titles merge when only one side renamed', () => {
  assert.equal(mergeTitle('T', 'Mine', 'T'), 'Mine');
  assert.equal(mergeTitle('T', 'T', 'Theirs'), 'Theirs');
  assert.equal(mergeTitle('T', 'Same', 'Same'), 'Same');
  assert.equal(mergeTitle('T', 'Mine', 'Theirs'), null);
});

// --- The session on a 409 ---------------------------------------------------

// A server that refuses a write made on an older version and carries its copy
// in the 409, as the notes routes do.
function harness({ stored, note, merged = true }) {
  const data = new Map();
  const storage = { getItem: k => data.get(k) ?? null, setItem: (k, v) => data.set(k, v), removeItem: k => data.delete(k) };
  const timers = new Map();
  let nextTimer = 0;
  let now = 1000;
  let version = 2;
  const writes = [];
  const events = [];
  const view = { title: note.title, content: note.content };
  const api = {
    patchNote: async (id, body) => {
      writes.push(body);
      if (body.base_updated_at !== stored.updated_at) {
        throw Object.assign(new Error('conflict'), { status: 409, body: { detail: { note: { ...stored } } } });
      }
      Object.assign(stored, { title: body.title, content: body.content, updated_at: `u${++version}`, body_revision: `r${version}` });
      return { ...stored };
    },
    getNote: async () => ({ ...stored }),
  };
  const effects = {
    saved: n => events.push(['saved', n.content]),
    conflict: c => events.push(['conflict', c]),
    failed: e => events.push(['failed', e.message]),
  };
  if (merged) effects.merged = m => { events.push(['merged', m]); view.title = m.title; view.content = m.content; };
  const session = createNoteSession({
    api, note,
    persistence: createNotesPersistence({ storage }),
    clock: { now: () => (now += 1) },
    scheduler: { setTimeout: f => { timers.set(++nextTimer, f); return nextTimer; }, clearTimeout: t => timers.delete(t) },
    collect: () => ({ ...view }),
    effects,
  });
  return {
    session, view, writes, events, stored, data,
    type: (content, title) => { view.content = content; if (title !== undefined) view.title = title; session.markDirty(); },
    drain: async () => { for (const f of [...timers.values()]) f(); timers.clear(); for (let i = 0; i < 6; i++) await new Promise(setImmediate); },
  };
}

const opened = { id: 'n1', title: 'List', content: '- [ ] milk\n- [ ] eggs\n- [ ] bread', updated_at: 'u1', body_revision: 'r1' };

test('a stale save whose edits do not overlap is merged and saved on the newer version', async () => {
  const stored = { ...opened, content: '- [ ] milk\n- [ ] eggs\n- [ ] bread\n- [ ] jam', updated_at: 'u2', body_revision: 'r2' };
  const h = harness({ stored, note: { ...opened } });
  h.type('- [x] milk\n- [ ] eggs\n- [ ] bread');
  await h.drain();
  assert.equal(h.events.filter(([kind]) => kind === 'conflict').length, 0, 'no conflict banner');
  assert.equal(stored.content, '- [x] milk\n- [ ] eggs\n- [ ] bread\n- [ ] jam', 'both edits are kept');
  assert.equal(h.view.content, stored.content, 'the window shows the merge');
  assert.equal(h.writes.length, 2);
  assert.equal(h.writes[1].base_updated_at, 'u2', 'the merge is written on the newer version');
  assert.equal(h.writes[1].body_revision, 'r2');
  assert.equal(h.session.dirty, false);
  assert.equal(h.session.conflict, null);
  assert.equal(h.session.saved.content, stored.content);
  assert.equal(h.data.get('odysseus-note-draft-n1') ?? null, null, 'the draft is cleared once the merge is saved');
});

test('a renamed title on the other side is kept when only the body was edited here', async () => {
  const stored = { ...opened, title: 'Groceries', updated_at: 'u2', body_revision: 'r2' };
  const h = harness({ stored, note: { ...opened } });
  h.type('- [ ] milk\n- [x] eggs\n- [ ] bread');
  await h.drain();
  assert.equal(stored.title, 'Groceries');
  assert.equal(stored.content, '- [ ] milk\n- [x] eggs\n- [ ] bread');
  assert.equal(h.view.title, 'Groceries');
});

test('overlapping edits fall back to the Reload / Keep mine choice, unmerged', async () => {
  const stored = { ...opened, content: '- [ ] oat milk\n- [ ] eggs\n- [ ] bread', updated_at: 'u2', body_revision: 'r2' };
  const h = harness({ stored, note: { ...opened } });
  h.type('- [ ] soy milk\n- [ ] eggs\n- [ ] bread');
  await h.drain();
  const conflicts = h.events.filter(([kind]) => kind === 'conflict');
  assert.equal(conflicts.length, 1);
  assert.equal(conflicts[0][1].local.content, '- [ ] soy milk\n- [ ] eggs\n- [ ] bread');
  assert.equal(h.events.some(([kind]) => kind === 'merged'), false);
  assert.equal(h.writes.length, 1, 'nothing more is written');
  assert.equal(h.view.content, '- [ ] soy milk\n- [ ] eggs\n- [ ] bread', 'the local text is untouched');
  assert.equal(stored.content, '- [ ] oat milk\n- [ ] eggs\n- [ ] bread');
});

test('both sides renaming the title differently is a conflict', async () => {
  const stored = { ...opened, title: 'Theirs', content: opened.content + '\n- [ ] jam', updated_at: 'u2', body_revision: 'r2' };
  const h = harness({ stored, note: { ...opened } });
  h.type(opened.content, 'Mine');
  await h.drain();
  assert.equal(h.events.filter(([kind]) => kind === 'conflict').length, 1);
});

test('a merged save that meets yet another version asks instead of merging again', async () => {
  const stored = { ...opened, content: opened.content + '\n- [ ] jam', updated_at: 'u2', body_revision: 'r2' };
  const h = harness({ stored, note: { ...opened } });
  // Someone writes again between the 409 and the merged save.
  let first = true;
  const original = h.writes.push.bind(h.writes);
  h.writes.push = body => { if (!first && stored.updated_at === 'u2') stored.updated_at = 'u9'; first = false; return original(body); };
  h.type('- [x] milk\n- [ ] eggs\n- [ ] bread');
  await h.drain();
  assert.ok(h.session.conflict, 'the second 409 shows the choice');
  assert.equal(h.writes.length, 2);
});

test('without a view to show the merge, the session keeps the old choice', async () => {
  const stored = { ...opened, content: opened.content + '\n- [ ] jam', updated_at: 'u2', body_revision: 'r2' };
  const h = harness({ stored, note: { ...opened }, merged: false });
  h.type('- [x] milk\n- [ ] eggs\n- [ ] bread');
  await h.drain();
  assert.ok(h.session.conflict);
  assert.equal(h.writes.length, 1);
});
