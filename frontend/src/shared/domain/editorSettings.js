/**
 * Editor engine preferences for Documents and Notes (Settings -> Appearance ->
 * Editors). Pure normalization and decisions; storage lives in
 * shared/platform/editorSettingsStore.js.
 *
 * Every size limit is a user setting rather than a constant: what a device can
 * edit smoothly depends on its hardware.
 */

export const EDITOR_ENGINES = Object.freeze(['codemirror', 'classic']);

export const EDITOR_SETTING_DEFAULTS = Object.freeze({
  /** Source and Markdown editing: 'codemirror' (CodeMirror 6) or 'classic' (plain textarea). */
  engine: 'codemirror',
  /** Above this many characters the modern editor drops syntax highlighting, bracket matching and match highlighting. */
  highlightMaxChars: 1000000,
  /** Above this many characters a document opens in the classic textarea instead. 0 means no limit. */
  modernMaxChars: 20000000,
  /** Show CodeMirror's line-number gutter in Documents (the classic editor's gutter follows the same switch). */
  lineNumbers: true,
  /** Highlight the line the caret is on. */
  activeLine: true,
  /** Find bar toggles, remembered between documents. */
  findCaseSensitive: false,
  findWholeWord: false,
  findRegexp: false,
});

const LIMITS = Object.freeze({
  highlightMaxChars: [0, 1000000000],
  modernMaxChars: [0, 1000000000],
});

function clampInteger(value, [min, max], fallback) {
  const number = typeof value === 'string' && value.trim() !== '' ? Number(value) : value;
  if (typeof number !== 'number' || !Number.isFinite(number)) return fallback;
  return Math.min(max, Math.max(min, Math.round(number)));
}

/** A complete, valid settings object from anything stored (unknown keys are dropped). */
export function normalizeEditorSettings(raw) {
  const input = raw && typeof raw === 'object' ? raw : {};
  const out = { ...EDITOR_SETTING_DEFAULTS };
  if (EDITOR_ENGINES.includes(input.engine)) out.engine = input.engine;
  for (const key of Object.keys(LIMITS)) out[key] = clampInteger(input[key], LIMITS[key], EDITOR_SETTING_DEFAULTS[key]);
  for (const key of ['lineNumbers', 'activeLine', 'findCaseSensitive', 'findWholeWord', 'findRegexp']) {
    if (typeof input[key] === 'boolean') out[key] = input[key];
  }
  return out;
}

/** Whether a text of `length` characters opens in the modern editor. */
export function usesModernEditor(settings, length = 0) {
  const s = normalizeEditorSettings(settings);
  if (s.engine !== 'codemirror') return false;
  return !s.modernMaxChars || length <= s.modernMaxChars;
}

/** Whether a text of `length` characters keeps syntax highlighting (0 disables highlighting entirely). */
export function allowsHighlighting(settings, length = 0) {
  const s = normalizeEditorSettings(settings);
  return length <= s.highlightMaxChars;
}

/** The find-bar options object the search helpers take. */
export function findOptionsFrom(settings) {
  const s = normalizeEditorSettings(settings);
  return { caseSensitive: s.findCaseSensitive, wholeWord: s.findWholeWord, regexp: s.findRegexp };
}
