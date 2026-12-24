/**
 * Find and replace over plain text, shared by every editor engine (the classic
 * textarea, the CodeMirror source editor and the rich-text find bar), so the
 * same query highlights the same matches whichever editor is showing.
 *
 * Options: caseSensitive, wholeWord, regexp. Matches are [start, end) UTF-16
 * offsets into the ORIGINAL text.
 *
 * Case-insensitive literal search folds case per character and maps every
 * folded code unit back to the character that produced it, the approach of
 * CodeMirror's SearchCursor (MIT, Marijn Haverbeke): lowercasing can change
 * length ('İ' becomes 'i' plus a combining dot), so offsets found in a
 * lowercased copy cannot be used on the original directly.
 */

const NON_ASCII = /[^\x00-\x7f]/;
// A word character for whole-word matching: letters, marks and digits in any
// script, plus underscore (CodeMirror's default word test, Unicode-aware).
const WORD_CHAR = /[\p{L}\p{M}\p{N}_]/u;

/** Hard cap on the matches one search returns; a pathological query never builds a huge array. */
export const MAX_SEARCH_MATCHES = 100000;

function foldWithMap(s) {
  const chunks = [];
  const owner = [];
  const ownerEnd = [];
  for (let i = 0; i < s.length;) {
    const cp = s.codePointAt(i);
    const width = cp > 0xffff ? 2 : 1;
    const folded = s.slice(i, i + width).toLowerCase();
    chunks.push(folded);
    for (let k = 0; k < folded.length; k++) {
      owner.push(i);
      ownerEnd.push(i + width);
    }
    i += width;
  }
  return { folded: chunks.join(''), owner, ownerEnd };
}

function foldCase(s) {
  return NON_ASCII.test(s) ? foldWithMap(s).folded : s.toLowerCase();
}

/** Case-insensitive literal matches (the find bar's historic behaviour). */
export function findLiteralMatches(text, query) {
  const matches = [];
  if (!text || !query) return matches;
  const needle = foldCase(query);
  const len = needle.length;
  if (!len) return matches;
  if (!NON_ASCII.test(text)) {
    const hay = text.toLowerCase();
    for (let hit = hay.indexOf(needle); hit >= 0 && matches.length < MAX_SEARCH_MATCHES; hit = hay.indexOf(needle, hit + len)) {
      matches.push([hit, hit + len]);
    }
    return matches;
  }
  const { folded, owner, ownerEnd } = foldWithMap(text);
  let from = 0;
  while (from <= folded.length - len && matches.length < MAX_SEARCH_MATCHES) {
    const hit = folded.indexOf(needle, from);
    if (hit < 0) break;
    const last = hit + len - 1;
    // Only accept matches that cover whole original characters, so a
    // replacement never splits a character's folded expansion.
    const alignedStart = hit === 0 || owner[hit - 1] !== owner[hit];
    const alignedEnd = last + 1 === folded.length || owner[last + 1] !== owner[last];
    if (alignedStart && alignedEnd) {
      matches.push([owner[hit], ownerEnd[last]]);
      from = hit + len;
    } else {
      from = hit + 1;
    }
  }
  return matches;
}

function caseSensitiveLiteral(text, query) {
  const matches = [];
  if (!text || !query) return matches;
  for (let hit = text.indexOf(query); hit >= 0 && matches.length < MAX_SEARCH_MATCHES; hit = text.indexOf(query, hit + query.length)) {
    matches.push([hit, hit + query.length]);
  }
  return matches;
}

function charBefore(text, at) {
  if (at <= 0) return '';
  const low = text.charCodeAt(at - 1);
  if (low >= 0xdc00 && low <= 0xdfff && at >= 2) return text.slice(at - 2, at);
  return text[at - 1];
}

function charAt(text, at) {
  if (at >= text.length) return '';
  return String.fromCodePoint(text.codePointAt(at));
}

/** True when [start, end) is bounded by non-word characters (or the text edges). */
export function isWholeWord(text, start, end) {
  if (end <= start) return false;
  const before = charBefore(text, start);
  const after = charAt(text, end);
  const first = charAt(text, start);
  const last = charBefore(text, end);
  // A boundary only matters on the sides where the match itself is a word character.
  if (WORD_CHAR.test(first) && before && WORD_CHAR.test(before)) return false;
  if (WORD_CHAR.test(last) && after && WORD_CHAR.test(after)) return false;
  return true;
}

/**
 * Compile a search query. Returns { regexp } for regex mode, or { error } when
 * the pattern does not compile. Regex mode is multiline (^/$ per line) and
 * Unicode-aware; case-insensitivity adds the i flag.
 */
export function compileSearchRegExp(query, options = {}) {
  try {
    return { regexp: new RegExp(query, `gmu${options.caseSensitive ? '' : 'i'}`) };
  } catch (error) {
    return { error: String(error?.message || error) };
  }
}

/**
 * All matches of a query in text. Returns { matches, error }; error is a
 * message when a regular expression does not compile (matches is then []).
 */
export function findTextMatches(text, query, options = {}) {
  const source = String(text ?? '');
  const q = String(query ?? '');
  if (!q || !source) return { matches: [], error: null };
  let matches;
  if (options.regexp) {
    const compiled = compileSearchRegExp(q, options);
    if (compiled.error) return { matches: [], error: compiled.error };
    matches = [];
    const re = compiled.regexp;
    re.lastIndex = 0;
    let found;
    while ((found = re.exec(source)) && matches.length < MAX_SEARCH_MATCHES) {
      const start = found.index;
      const end = start + found[0].length;
      if (end === start) {
        // Empty matches (e.g. ^ or \b) highlight nothing; step past them.
        re.lastIndex = start + (source.codePointAt(start) > 0xffff ? 2 : 1);
        continue;
      }
      matches.push([start, end]);
    }
  } else {
    matches = options.caseSensitive ? caseSensitiveLiteral(source, q) : findLiteralMatches(source, q);
  }
  if (options.wholeWord) matches = matches.filter(([start, end]) => isWholeWord(source, start, end));
  return { matches, error: null };
}

/**
 * The replacement for one regex match: $& (whole match), $1..$99 (groups),
 * $<name> (named groups) and $$ (a dollar). Literal mode inserts the text as is.
 */
export function expandReplacement(replacement, match, options = {}) {
  const template = String(replacement ?? '');
  if (!options.regexp || !match) return template;
  return template.replace(/\$(\$|&|<([^>]*)>|(\d{1,2}))/g, (whole, token, name, digits) => {
    if (token === '$') return '$';
    if (token === '&') return match[0];
    if (name !== undefined) return match.groups && Object.hasOwn(match.groups, name) ? match.groups[name] ?? '' : whole;
    // $10 means group 10 only when it exists; otherwise group 1 followed by "0".
    if (digits.length === 2 && Number(digits) >= match.length) {
      const one = Number(digits[0]);
      return one > 0 && one < match.length ? (match[one] ?? '') + digits[1] : whole;
    }
    const index = Number(digits);
    return index > 0 && index < match.length ? match[index] ?? '' : whole;
  });
}

/** The replacement text for the match at [start, end) in text (re-runs the regex there for its groups). */
export function replacementFor(text, [start, end], query, replacement, options = {}) {
  if (!options.regexp) return String(replacement ?? '');
  const compiled = compileSearchRegExp(query, options);
  if (compiled.error) return String(replacement ?? '');
  const re = new RegExp(compiled.regexp.source, compiled.regexp.flags.replace('g', 'y'));
  re.lastIndex = start;
  const found = re.exec(text);
  if (!found || found.index !== start || found[0].length !== end - start) return String(replacement ?? '');
  return expandReplacement(replacement, found, options);
}

/** Replace every match. Returns { text, count, error }. */
export function replaceAllMatches(text, query, replacement, options = {}) {
  const source = String(text ?? '');
  const { matches, error } = findTextMatches(source, query, options);
  if (error || !matches.length) return { text: source, count: 0, error };
  const parts = [];
  let cursor = 0;
  for (const range of matches) {
    parts.push(source.slice(cursor, range[0]), replacementFor(source, range, query, replacement, options));
    cursor = range[1];
  }
  parts.push(source.slice(cursor));
  return { text: parts.join(''), count: matches.length, error: null };
}
