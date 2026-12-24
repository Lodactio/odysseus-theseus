// ui/editor/codeMirrorSource.js
/**
 * The Documents source editor on CodeMirror 6 (Settings -> Appearance ->
 * Editors -> Editor engine). CodeMirror is mounted over #doc-editor-textarea
 * through shared/ui/codeMirrorTextarea.js, so every module that reads or
 * writes the textarea keeps working unchanged, and gains a real undo history
 * that survives AI updates and other programmatic edits.
 *
 * The bridge is suspended, and the classic textarea shown, while the legacy
 * diff review is open, for email documents (their composer keeps its own
 * font and plain textarea), and for documents above the "plain editor above"
 * size setting. If the bundle cannot load (offline before first use, an old
 * browser), the classic editor simply stays.
 */
import { activeDocId, docs } from '../../application/documentState.js';
import { usesModernEditor } from '/static/js/shared/domain/editorSettings.js';
import { loadCodeMirror } from '/static/js/shared/platform/editorBundles.js';
import { onEditorSettingsChange, readEditorSettings } from '/static/js/shared/platform/editorSettingsStore.js';
import { attachCodeMirrorToTextarea, codeMirrorFor } from '/static/js/shared/ui/codeMirrorTextarea.js';

/** Document languages that are prose (soft-wrapped) rather than code. */
const PROSE_LANGUAGES = new Set(['markdown', 'text', 'plaintext', 'richtext', 'email', 'csv', 'docx', 'pdf', '']);
/** Languages with no CodeMirror grammar: plain text. */
const NO_GRAMMAR = new Set(['text', 'plaintext', 'richtext', 'email', 'csv', 'docx', 'pdf']);

let mountToken = 0;

function textarea() {
  return document.getElementById('doc-editor-textarea');
}

function wrapEl() {
  return document.getElementById('doc-editor-wrap');
}

/** The live (not suspended) CodeMirror bridge of the source editor, or null. */
export function activeSourceBridge() {
  const bridge = codeMirrorFor(textarea());
  return bridge && !bridge.suspended && !bridge.host.hidden ? bridge : null;
}

/** Same, including a bridge that is currently suspended or hidden. */
export function sourceBridge() {
  return codeMirrorFor(textarea());
}

function currentLanguage() {
  const doc = activeDocId && docs.get(activeDocId);
  return String(document.getElementById('doc-language-select')?.value || doc?.language || '').toLowerCase();
}

function shouldSuspend() {
  const ta = textarea();
  if (!ta) return true;
  const wrap = wrapEl();
  if (wrap?.classList.contains('diff-mode')) return true;
  if (currentLanguage() === 'email' || ta.classList.contains('email-mode')) return true;
  return !usesModernEditor(readEditorSettings(), ta.value.length);
}

function editorConfig(language = currentLanguage()) {
  const settings = readEditorSettings();
  const lang = String(language || '').toLowerCase();
  return {
    language: NO_GRAMMAR.has(lang) || !lang ? null : lang,
    wrap: PROSE_LANGUAGES.has(lang),
    lineNumbers: settings.lineNumbers,
    activeLine: settings.activeLine,
    highlightMaxChars: settings.highlightMaxChars,
  };
}

/**
 * Called by syncHighlighting(): apply the document language to CodeMirror.
 * Returns true when CodeMirror owns the display (skip the hljs overlay work).
 */
export function syncCodeMirrorSource(language) {
  const bridge = sourceBridge();
  if (!bridge) return false;
  bridge.refresh();
  if (bridge.suspended) return false;
  bridge.configure(editorConfig(language));
  return true;
}

function attach(cm, onMounted) {
  const ta = textarea();
  if (!ta || codeMirrorFor(ta)) return;
  const bridge = attachCodeMirrorToTextarea(ta, cm, {
    layout: 'overlay',
    hostClass: 'doc-cmx-host',
    getKey: () => document.getElementById('doc-editor-pane')?.dataset.activeDocumentId || activeDocId || null,
    isSuspended: shouldSuspend,
    observe: [wrapEl()],
    ...editorConfig(),
  });
  if (bridge) onMounted?.(bridge);
}

function detach() {
  sourceBridge()?.destroy();
}

/**
 * Mount the modern editor when the setting asks for it, and follow later
 * changes of the setting for the life of the pane.
 */
export function mountCodeMirrorSource({ paneLifetime, onMounted, onUnmounted } = {}) {
  const apply = settings => {
    const token = ++mountToken;
    if (settings.engine !== 'codemirror') {
      if (sourceBridge()) { detach(); onUnmounted?.(); }
      return;
    }
    const bridge = sourceBridge();
    if (bridge) {
      bridge.configure(editorConfig());
      bridge.refresh();
      onMounted?.(bridge);
      return;
    }
    loadCodeMirror().then(cm => {
      if (token !== mountToken || paneLifetime?.signal?.aborted) return;
      attach(cm, onMounted);
    }, error => {
      console.warn('[documents] CodeMirror could not be loaded; using the classic editor.', error);
    });
  };
  apply(readEditorSettings());
  onEditorSettingsChange(apply, { signal: paneLifetime?.signal });
  paneLifetime?.signal?.addEventListener('abort', () => { mountToken++; detach(); }, { once: true });
}

