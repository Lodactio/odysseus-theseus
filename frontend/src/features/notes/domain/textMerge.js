/**
 * Line-based three-way merge for a note save that met a newer copy (409).
 *
 * The approach follows node-diff3's diff3MergeRegions (MIT) as Joplin uses it
 * in boundedDiff3.ts: diff the base against each side, group the hunks that
 * touch the same base lines, take a side's text where only it changed and
 * report a conflict where both changed it differently. The diff is Myers'
 * O(ND) algorithm with a work bound, so a note rewritten from end to end
 * gives up (a conflict) instead of stalling the window.
 *
 * Unlike GNU diff3, two changes to neighbouring lines (ticking task 3 here and
 * task 4 elsewhere) are not a conflict: only changes to the same base line,
 * or two insertions at the same place, are.
 */

// Line comparisons a single diff may spend before giving up. A guard against
// a frozen window, not a tuning knob: a merge that gives up shows the usual
// Reload / Keep mine choice.
const MAX_DIFF_WORK = 20_000_000;

/**
 * The hunks that turn `a` into `b`: [{ start, length, sideStart, sideLength }],
 * with start/length on `a`. null when the diff would cost more than the bound.
 */
export function diffHunks(a, b, maxWork = MAX_DIFF_WORK) {
  let head = 0;
  while (head < a.length && head < b.length && a[head] === b[head]) head++;
  let tail = 0;
  while (tail < a.length - head && tail < b.length - head && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++;
  const n = a.length - head - tail;
  const m = b.length - head - tail;
  if (n === 0 && m === 0) return [];
  if (n === 0 || m === 0) return [{ start: head, length: n, sideStart: head, sideLength: m }];
  const A = i => a[head + i];
  const B = j => b[head + j];

  // Myers: v[k] is the furthest x on diagonal k = x - y after d edits.
  const max = n + m;
  const offset = max + 1;
  const v = new Int32Array(2 * max + 3);
  const trace = [];
  let work = 0;
  let found = -1;
  for (let d = 0; d <= max && found < 0; d++) {
    trace.push(v.slice(offset - d - 1, offset + d + 2));
    for (let k = -d; k <= d; k += 2) {
      let x = (k === -d || (k !== d && v[offset + k - 1] < v[offset + k + 1])) ? v[offset + k + 1] : v[offset + k - 1] + 1;
      let y = x - k;
      while (x < n && y < m && A(x) === B(y)) { x++; y++; }
      v[offset + k] = x;
      if (x >= n && y >= m) { found = d; break; }
    }
    work += n + m;
    if (work > maxWork) return null;
  }

  // Walk back to collect the matched line pairs.
  const matches = [];
  let x = n;
  let y = m;
  for (let d = found; d >= 0; d--) {
    const snap = trace[d];
    const at = k => snap[k + d + 1];
    const k = x - y;
    const prevK = (k === -d || (k !== d && at(k - 1) < at(k + 1))) ? k + 1 : k - 1;
    const prevX = d === 0 ? 0 : at(prevK);
    const prevY = d === 0 ? 0 : prevX - prevK;
    while (x > prevX && y > prevY) { x--; y--; matches.push([x, y]); }
    x = prevX;
    y = prevY;
  }
  matches.reverse();

  const hunks = [];
  let ai = 0;
  let bi = 0;
  for (const [mx, my] of [...matches, [n, m]]) {
    if (mx > ai || my > bi) hunks.push({ start: head + ai, length: mx - ai, sideStart: head + bi, sideLength: my - bi });
    ai = mx + 1;
    bi = my + 1;
  }
  return hunks;
}

/**
 * Merge two edits of `base`. Each argument is an array of lines.
 * Returns { clean: true, lines } or { clean: false } on any overlapping
 * change the two sides made differently (or when the diff gave up).
 */
export function merge3Lines(base, local, server) {
  const localHunks = diffHunks(base, local);
  const serverHunks = diffHunks(base, server);
  if (!localHunks || !serverHunks) return { clean: false };
  const hunks = [
    ...localHunks.map(h => ({ ...h, side: local })),
    ...serverHunks.map(h => ({ ...h, side: server })),
  ].sort((p, q) => p.start - q.start || p.length - q.length);

  const out = [];
  let at = 0;
  let i = 0;
  while (i < hunks.length) {
    const group = [hunks[i]];
    let end = hunks[i].start + hunks[i].length;
    // An insertion sitting at `end` touches anything else that starts there.
    let insertionAtEnd = hunks[i].length === 0;
    i++;
    while (i < hunks.length) {
      const next = hunks[i];
      if (!(next.start < end || (next.start === end && (next.length === 0 || insertionAtEnd)))) break;
      group.push(next);
      const nextEnd = next.start + next.length;
      if (nextEnd > end) { end = nextEnd; insertionAtEnd = next.length === 0; }
      else if (nextEnd === end && next.length === 0) insertionAtEnd = true;
      i++;
    }
    const start = group[0].start;
    for (; at < start; at++) out.push(base[at]);
    const sides = new Set(group.map(h => h.side));
    if (sides.size === 1) {
      for (const h of group) out.push(...h.side.slice(h.sideStart, h.sideStart + h.sideLength));
    } else {
      const mine = regionText(base, start, end, group.filter(h => h.side === local));
      const theirs = regionText(base, start, end, group.filter(h => h.side === server));
      if (mine.length !== theirs.length || mine.some((line, index) => line !== theirs[index])) return { clean: false };
      out.push(...mine);
    }
    at = end;
  }
  for (; at < base.length; at++) out.push(base[at]);
  return { clean: true, lines: out };
}

// One side's text over base lines [start, end), given that side's hunks there.
function regionText(base, start, end, hunks) {
  const lines = [];
  let at = start;
  for (const h of hunks) {
    for (; at < h.start; at++) lines.push(base[at]);
    lines.push(...h.side.slice(h.sideStart, h.sideStart + h.sideLength));
    at = h.start + h.length;
  }
  for (; at < end; at++) lines.push(base[at]);
  return lines;
}

/** Three-way merge of note text, line by line. Returns the merged text, or null on a conflict. */
export function mergeText(base, local, server) {
  const split = text => String(text ?? '').replace(/\r\n/g, '\n').split('\n');
  const result = merge3Lines(split(base), split(local), split(server));
  return result.clean ? result.lines.join('\n') : null;
}

/** A title changed on at most one side, or the same way on both: that title; null otherwise. */
export function mergeTitle(base, local, server) {
  if (local === server || server === base) return local;
  if (local === base) return server;
  return null;
}
