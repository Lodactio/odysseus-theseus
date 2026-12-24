// Source entry for static/lib/codemirror/codemirror.min.js, built by
// scripts/build_editor_bundles.mjs. Every CodeMirror package shares the one
// @codemirror/state instance bundled here, so callers must take all editor
// pieces from this module. Language grammars beyond Markdown load on demand
// from chunks/ (esbuild code splitting), so opening a Markdown note never
// downloads the Rust or PHP parsers.
//
// The app has no bundler and its maintained modules may only import
// /static/js/ paths, so the module also publishes itself as
// globalThis.OdysseusCodeMirror for the lazy loader in
// frontend/src/shared/platform/editorBundles.js.
import {
  EditorState, EditorSelection, Compartment, StateEffect, StateField, Transaction, Prec, Annotation, RangeSetBuilder,
} from '@codemirror/state';
import {
  EditorView, Decoration, ViewPlugin, keymap, placeholder, lineNumbers, highlightActiveLine,
  highlightActiveLineGutter, drawSelection, highlightSpecialChars, dropCursor, rectangularSelection,
  crosshairCursor,
} from '@codemirror/view';
import {
  history, historyKeymap, defaultKeymap, indentWithTab, insertTab, undo, redo, undoDepth, redoDepth,
  isolateHistory, indentMore, indentLess,
} from '@codemirror/commands';
import { highlightSelectionMatches, selectNextOccurrence, gotoLine, SearchQuery } from '@codemirror/search';
import {
  syntaxHighlighting, HighlightStyle, bracketMatching, indentOnInput, foldGutter, foldKeymap,
  LanguageDescription, LanguageSupport, StreamLanguage, indentUnit,
} from '@codemirror/language';
import { tags } from '@lezer/highlight';
import { markdown, markdownLanguage } from '@codemirror/lang-markdown';
import { unifiedMergeView, getChunks, acceptChunk, rejectChunk } from '@codemirror/merge';

const legacy = (load, name) => () => load().then(mode => new LanguageSupport(StreamLanguage.define(mode[name])));

/** Grammar loaders keyed by the document language ids the app uses (doc-language-select). */
const LOADERS = {
  javascript: () => import('@codemirror/lang-javascript').then(m => m.javascript({ jsx: true })),
  typescript: () => import('@codemirror/lang-javascript').then(m => m.javascript({ typescript: true, jsx: true })),
  python: () => import('@codemirror/lang-python').then(m => m.python()),
  html: () => import('@codemirror/lang-html').then(m => m.html()),
  css: () => import('@codemirror/lang-css').then(m => m.css()),
  json: () => import('@codemirror/lang-json').then(m => m.json()),
  yaml: () => import('@codemirror/lang-yaml').then(m => m.yaml()),
  xml: () => import('@codemirror/lang-xml').then(m => m.xml()),
  svg: () => import('@codemirror/lang-xml').then(m => m.xml()),
  sql: () => import('@codemirror/lang-sql').then(m => m.sql()),
  rust: () => import('@codemirror/lang-rust').then(m => m.rust()),
  go: () => import('@codemirror/lang-go').then(m => m.go()),
  java: () => import('@codemirror/lang-java').then(m => m.java()),
  c: () => import('@codemirror/lang-cpp').then(m => m.cpp()),
  cpp: () => import('@codemirror/lang-cpp').then(m => m.cpp()),
  php: () => import('@codemirror/lang-php').then(m => m.php()),
  bash: legacy(() => import('@codemirror/legacy-modes/mode/shell'), 'shell'),
  csharp: legacy(() => import('@codemirror/legacy-modes/mode/clike'), 'csharp'),
  ruby: legacy(() => import('@codemirror/legacy-modes/mode/ruby'), 'ruby'),
  toml: legacy(() => import('@codemirror/legacy-modes/mode/toml'), 'toml'),
  ini: legacy(() => import('@codemirror/legacy-modes/mode/properties'), 'properties'),
};

/** Fenced-code names Markdown documents use for each grammar. */
const FENCE_ALIASES = {
  javascript: ['js', 'jsx', 'mjs', 'cjs', 'node'], typescript: ['ts', 'tsx'], python: ['py', 'python3'],
  html: ['htm', 'xhtml'], css: [], json: ['jsonc', 'json5'], yaml: ['yml'], xml: [], svg: [], sql: [],
  rust: ['rs'], go: ['golang'], java: [], c: ['h'], cpp: ['c++', 'cc', 'cxx', 'hpp'], php: [],
  bash: ['sh', 'shell', 'zsh', 'console'], csharp: ['cs', 'c#'], ruby: ['rb'], toml: [], ini: ['properties', 'cfg', 'conf'],
};

const cache = new Map();

/** The LanguageSupport for a document language id, loading its grammar chunk once; null when none. */
export function loadLanguage(id) {
  const key = String(id || '').toLowerCase();
  if (key === 'markdown') return Promise.resolve(markdownSupport());
  if (!Object.hasOwn(LOADERS, key)) return Promise.resolve(null);
  if (!cache.has(key)) cache.set(key, LOADERS[key]().catch(error => { cache.delete(key); throw error; }));
  return cache.get(key);
}

export const languageIds = Object.freeze(['markdown', ...Object.keys(LOADERS)]);

const codeLanguages = Object.keys(LOADERS).map(name => LanguageDescription.of({
  name, alias: FENCE_ALIASES[name] || [], load: () => loadLanguage(name),
}));

let markdownCache = null;
/** Markdown (GFM) with fenced code blocks highlighted by the grammars above. */
export function markdownSupport() {
  markdownCache ||= markdown({ base: markdownLanguage, codeLanguages });
  return markdownCache;
}

/* global __ODYSSEUS_BUNDLE_VERSION__ */
export const version = __ODYSSEUS_BUNDLE_VERSION__;

const api = Object.freeze({
  version, languageIds, loadLanguage, markdownSupport,
  EditorState, EditorSelection, Compartment, StateEffect, StateField, Transaction, Prec, Annotation, RangeSetBuilder,
  EditorView, Decoration, ViewPlugin, keymap, placeholder, lineNumbers, highlightActiveLine, highlightActiveLineGutter,
  drawSelection, highlightSpecialChars, dropCursor, rectangularSelection, crosshairCursor,
  history, historyKeymap, defaultKeymap, indentWithTab, insertTab, undo, redo, undoDepth, redoDepth, isolateHistory,
  indentMore, indentLess,
  highlightSelectionMatches, selectNextOccurrence, gotoLine, SearchQuery,
  syntaxHighlighting, HighlightStyle, bracketMatching, indentOnInput, foldGutter, foldKeymap, LanguageDescription,
  LanguageSupport, StreamLanguage, indentUnit, tags,
  unifiedMergeView, getChunks, acceptChunk, rejectChunk,
});

globalThis.OdysseusCodeMirror = api;
export default api;
