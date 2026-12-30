/**
 * Which parts of a message were pasted rather than typed.
 *
 * The server reads requests from typed text only, so the composer records
 * pastes as they happen and sends their offsets with the message. A range only
 * ever removes text from what the message asks for.
 */

const PASTE_INPUTS = new Set(['insertFromPaste', 'insertFromDrop', 'insertFromPasteAsQuotation', 'insertFromYank']);
const REMEMBERED = 200;

// Sent messages that held pastes, so sending one again keeps its marks:
// resend, regenerate, fork, arrow-up recall and queued messages set the text
// without a paste.
const remembered = new Map();
const recorders = new WeakMap();

const lines = (text) => String(text || '').replace(/\r\n/g, '\n');

function merge(ranges) {
  const out = [];
  for (const [start, end] of [...ranges].sort((a, b) => a[0] - b[0] || a[1] - b[1])) {
    if (end <= start) continue;
    const last = out[out.length - 1];
    if (last && start <= last[1]) last[1] = Math.max(last[1], end);
    else out.push([start, end]);
  }
  return out;
}

/** The unchanged head and tail lengths between two values. */
function unchanged(before, after) {
  const limit = Math.min(before.length, after.length);
  let head = 0;
  while (head < limit && before[head] === after[head]) head += 1;
  let tail = 0;
  while (tail < limit - head && before[before.length - 1 - tail] === after[after.length - 1 - tail]) tail += 1;
  return [head, tail];
}

/** Move ranges through one edit. Text written inside a paste counts as typed. */
export function shiftRanges(ranges, before, after, replaced = null) {
  if (before === after && !replaced) return ranges;
  const [commonHead, tail] = unchanged(before, after);
  const [head, oldEnd] = replaced || [commonHead, before.length - tail];
  const delta = after.length - before.length;
  const out = [];
  for (const [start, end] of ranges) {
    if (start < head) out.push([start, Math.min(end, head)]);
    if (end > oldEnd) out.push([Math.max(start, oldEnd) + delta, end + delta]);
  }
  return merge(out);
}

export function segmentsOf(text, ranges) {
  const value = lines(text);
  return (ranges || []).map(([start, end]) => value.slice(start, end)).filter(Boolean);
}

/** Ranges of `value` as offsets into `sent`, which is `value` with parts left out. */
export function rangesWithin(ranges, value, sent) {
  const whole = lines(value);
  const part = lines(sent);
  if (!part || !ranges?.length) return [];
  const at = whole.indexOf(part);
  if (at >= 0) {
    return merge(ranges.map(([start, end]) => [Math.max(0, start - at), Math.min(part.length, end - at)]));
  }
  // Something was left out of the middle: line the two up character by character.
  const kept = [];
  let next = 0;
  for (let i = 0; i < whole.length; i += 1) {
    kept.push(next);
    if (whole[i] === part[next]) next += 1;
  }
  kept.push(next);
  // If they do not line up, none of it can be shown to be typed.
  if (next < part.length) return [[0, part.length]];
  return merge(ranges.map(([start, end]) => [kept[start] ?? next, kept[end] ?? next]));
}

/** Join queued messages, each trimmed, keeping every paste where it lands. */
export function joinMessages(items, separator = '\n\n') {
  const texts = [];
  const pasted = [];
  const blocked = [];
  let at = 0;
  for (const item of items) {
    const text = lines(item.message).trim();
    if (!text) continue;
    for (const [start, end] of item.pasted || []) pasted.push([start + at, end + at]);
    // A paste-only queued item remains evidence even beside a typed item.
    const protectedRanges = nothingTyped(text, item.pasted || [])
      ? item.pasted : (item.blocked || []);
    for (const [start, end] of protectedRanges || []) blocked.push([start + at, end + at]);
    texts.push(text);
    at += text.length + separator.length;
  }
  return { message: texts.join(separator), pasted, blocked };
}

/** Ranges of `value` that a message remembered as `value` trimmed had. */
function recalled(value, keyName = 'ranges') {
  const whole = lines(value);
  const key = whole.trim();
  const at = whole.indexOf(key);
  return (remembered.get(key)?.[keyName] || []).map(([start, end]) => [start + at, end + at]);
}

export function nothingTyped(text, ranges) {
  let rest = lines(text);
  for (const [start, end] of [...ranges].reverse()) rest = rest.slice(0, start) + rest.slice(end);
  return !rest.trim();
}

export function rememberPasted(text, ranges, blocked = []) {
  const key = lines(text).trim();
  const kept = rangesWithin(ranges, text, key);
  if (!kept.length) return;
  remembered.delete(key);
  remembered.set(key, { ranges: kept, blocked: rangesWithin(blocked, text, key) });
  if (remembered.size > REMEMBERED) remembered.delete(remembered.keys().next().value);
}

export function pasteRecorder(textarea) {
  if (!textarea) return null;
  let recorder = recorders.get(textarea);
  if (recorder) return recorder;

  let value = textarea.value;
  let ranges = [];
  let blocked = [];
  let selection = null;
  // Identical text can have different provenance at different edit points.
  const states = [{ value, ranges, blocked }];
  let stateIndex = 0;

  const sync = (replaced = null) => {
    const next = textarea.value;
    if (next === value && !replaced) return;
    ranges = shiftRanges(ranges, value, next, replaced);
    blocked = shiftRanges(blocked, value, next, replaced);
    value = next;
  };
  const keep = () => {
    const current = states[stateIndex];
    if (current && current.value === value
      && JSON.stringify(current.ranges) === JSON.stringify(ranges)
      && JSON.stringify(current.blocked) === JSON.stringify(blocked)) return;
    states.splice(stateIndex + 1);
    states.push({ value, ranges, blocked });
    if (states.length > REMEMBERED) states.shift();
    stateIndex = states.length - 1;
  };

  // A sent message that a script puts back gets its marks again. Typing the
  // same words never does: the person asked for them.
  const takeScripted = () => {
    if (textarea.value === value) return;
    sync();
    ranges = merge([...ranges, ...recalled(value)]);
    blocked = merge([...blocked, ...recalled(value, 'blocked')]);
  };
  // Whether the next input event is something the person did.
  let announced = false;

  textarea.addEventListener('beforeinput', (event) => {
    takeScripted();
    announced = true;
    keep();
    selection = [textarea.selectionStart, textarea.selectionEnd];
  });
  textarea.addEventListener('input', (event) => {
    const before = value;
    // A cancelled/no-op beforeinput may not produce an input. A later
    // scripted replacement must still recover the remembered paste ranges.
    if (event.isTrusted === false && !event.inputType) takeScripted();
    else if (announced || PASTE_INPUTS.has(event.inputType)) {
      // Selection and the final caret disambiguate repeated text. A deletion
      // can extend beyond a collapsed selection (Backspace, Delete or a word).
      let replaced = null;
      if (selection && event.inputType?.startsWith('insert')) replaced = selection;
      if (selection && event.inputType?.startsWith('delete')) {
        const start = textarea.selectionStart;
        replaced = [start, start + value.length - textarea.value.length];
      }
      if (replaced && (replaced[1] < replaced[0]
        || value.slice(0, replaced[0]) !== textarea.value.slice(0, replaced[0])
        || value.slice(replaced[1]) !== textarea.value.slice(textarea.selectionStart))) replaced = null;
      sync(replaced);
    }
    else takeScripted();
    announced = false;
    if (event.inputType === 'historyUndo' || event.inputType === 'historyRedo') {
      const direction = event.inputType === 'historyUndo' ? -1 : 1;
      let index = stateIndex + direction;
      while (index >= 0 && index < states.length && states[index].value !== value) index += direction;
      if (index >= 0 && index < states.length) {
        stateIndex = index;
        ({ ranges, blocked } = states[index]);
      }
    } else if (PASTE_INPUTS.has(event.inputType)) {
      // A paste put back by a script has no beforeinput: take what changed.
      const [head, tail] = unchanged(before, value);
      const [start, end] = selection ? [selection[0], textarea.selectionStart] : [head, value.length - tail];
      ranges = merge([...ranges, [start, end]]);
    }
    selection = null;
    if (event.inputType !== 'historyUndo' && event.inputType !== 'historyRedo') keep();
  });

  recorder = {
    /** Offsets of the pasted text within `sent`. */
    rangesFor(sent) {
      takeScripted();
      return rangesWithin(ranges, value, sent);
    },
    blockedFor(sent) {
      takeScripted();
      return rangesWithin(blocked, value, sent);
    },
    /** Mark, in the text the textarea holds now, what was pasted in `text`. */
    restore(text, saved, savedBlocked = []) {
      value = textarea.value;
      const key = lines(text).trim();
      const at = lines(value).indexOf(key);
      ranges = at < 0 || !key ? []
        : rangesWithin(saved, text, key).map(([start, end]) => [start + at, end + at]);
      blocked = at < 0 || !key ? []
        : rangesWithin(savedBlocked, text, key).map(([start, end]) => [start + at, end + at]);
    },
  };
  recorders.set(textarea, recorder);
  return recorder;
}
