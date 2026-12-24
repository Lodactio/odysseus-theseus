/**
 * The smallest single replacement that turns one string into another: the
 * common prefix and suffix are kept and only the middle is replaced. Editors
 * use it to apply a programmatic rewrite (an AI update, a version restore) as
 * one small change, so undo history and cursor positions outside the edited
 * region survive.
 *
 * Returns { from, to, insert } (offsets into `before`), or null when the
 * strings are equal. Offsets never split a UTF-16 surrogate pair.
 */
export function minimalTextChange(before, after) {
  const a = String(before ?? '');
  const b = String(after ?? '');
  if (a === b) return null;
  const max = Math.min(a.length, b.length);
  let start = 0;
  while (start < max && a.charCodeAt(start) === b.charCodeAt(start)) start++;
  // Do not end the prefix between a high and a low surrogate.
  if (start > 0 && start < max) {
    const code = a.charCodeAt(start - 1);
    if (code >= 0xd800 && code <= 0xdbff) start--;
  }
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a.charCodeAt(endA - 1) === b.charCodeAt(endB - 1)) {
    endA--;
    endB--;
  }
  // Do not start the suffix on a low surrogate: both characters are replaced whole.
  if (endA < a.length) {
    const code = a.charCodeAt(endA);
    if (code >= 0xdc00 && code <= 0xdfff) { endA++; endB++; }
  }
  return { from: start, to: endA, insert: b.slice(start, endB) };
}
