// frontend/src/features/documents/domain/textDiff.js
/**
 * Line and word diffs for the document editor, backed by jsdiff.
 *
 * jsdiff (BSD-3-Clause, `static/lib/diff.min.js`) is a classic script that
 * `static/index.html` loads before any module runs. This domain module never
 * reads page globals: callers pass the library as `options.jsdiff` (the UI gets
 * it from ui/vendorLibraries.js; tests load the same vendored file).
 *
 * Lines are compared as `text.split('\n')` arrays, so `\r` stays part of a line
 * and a trailing newline is an empty last line -- the same line model the diff
 * review and its accept/reject reconstruction have always used.
 */

/**
 * UI responsiveness guard: how long one diff may run on the main thread
 * before it gives up. A time budget rather than a size cap, so a faster machine
 * diffs larger documents within the same budget. The documents frontend has no
 * settings store, so this is a constant; callers can pass `{ timeout }` (or
 * jsdiff's `maxEditLength`) to override it per call.
 */
export const DIFF_TIME_BUDGET_MS = 1000;

function jsdiff(options = {}) {
  const lib = options.jsdiff;
  if (!lib || typeof lib.diffArrays !== 'function') {
    throw new Error('textDiff needs the jsdiff library as options.jsdiff');
  }
  return lib;
}

function budget(options = {}) {
  const out = { timeout: options.timeout ?? DIFF_TIME_BUDGET_MS };
  if (options.maxEditLength != null) out.maxEditLength = options.maxEditLength;
  return out;
}

/**
 * Line diff of two texts.
 * Returns [{ type: 'equal'|'delete'|'insert', text }] (one entry per line,
 * deletions before insertions within a change), or null when the diff runs over
 * its budget.
 */
export function diffTextLines(oldText, newText, options = {}) {
  const oldLines = String(oldText ?? '').split('\n');
  const newLines = String(newText ?? '').split('\n');
  const parts = jsdiff(options).diffArrays(oldLines, newLines, budget(options));
  if (!parts) return null;
  const entries = [];
  for (const part of parts) {
    const type = part.added ? 'insert' : (part.removed ? 'delete' : 'equal');
    for (const text of part.value) entries.push({ type, text });
  }
  return entries;
}

/**
 * Word-level diff of one changed line against its replacement, whitespace kept
 * as tokens so concatenating each side's pieces reproduces that side exactly.
 * Returns [{ type: 'equal'|'delete'|'insert', text }] or null over budget.
 */
export function diffLineWords(oldLine, newLine, options = {}) {
  const parts = jsdiff(options).diffWordsWithSpace(String(oldLine ?? ''), String(newLine ?? ''), budget(options));
  if (!parts) return null;
  return parts.map(part => ({
    type: part.added ? 'insert' : (part.removed ? 'delete' : 'equal'),
    text: part.value,
  }));
}
