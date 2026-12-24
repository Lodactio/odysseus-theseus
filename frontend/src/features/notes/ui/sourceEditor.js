/**
 * The note window's Markdown source mode on CodeMirror 6 (Settings ->
 * Appearance -> Editors -> Editor engine). The editor is mounted over the
 * existing source <textarea> through shared/ui/codeMirrorTextarea.js the
 * first time source mode is shown, so richBody.js keeps reading and writing
 * the textarea as before. With the classic engine, or when the bundle cannot
 * load, the textarea is used directly.
 */
import { usesModernEditor } from '../../../shared/domain/editorSettings.js';
import { loadCodeMirror } from '../../../shared/platform/editorBundles.js';
import { onEditorSettingsChange, readEditorSettings } from '../../../shared/platform/editorSettingsStore.js';
import { attachCodeMirrorToTextarea, codeMirrorFor } from '../../../shared/ui/codeMirrorTextarea.js';

/** Mount (lazily) and follow the engine setting; returns { destroy }. */
export function mountNoteSourceEditor(textarea, { getKey = () => null } = {}) {
  if (!textarea) return { destroy() {} };
  const lifetime = new AbortController();
  let loading = false;

  const shown = () => !textarea.classList.contains('hidden') && !textarea.hidden;
  const wanted = () => usesModernEditor(readEditorSettings(), textarea.value.length);
  const config = () => {
    const settings = readEditorSettings();
    return { language: 'markdown', wrap: true, lineNumbers: false, activeLine: settings.activeLine, highlightMaxChars: settings.highlightMaxChars };
  };

  function sync() {
    if (lifetime.signal.aborted) return;
    const bridge = codeMirrorFor(textarea);
    if (readEditorSettings().engine !== 'codemirror') { bridge?.destroy(); return; }
    if (bridge) { bridge.configure(config()); bridge.refresh(); return; }
    if (!shown() || loading) return;
    loading = true;
    loadCodeMirror().then(cm => {
      loading = false;
      if (lifetime.signal.aborted || codeMirrorFor(textarea) || readEditorSettings().engine !== 'codemirror') return;
      attachCodeMirrorToTextarea(textarea, cm, {
        layout: 'replace',
        hostClass: 'note-cmx-host',
        getKey,
        isSuspended: () => !wanted(),
        ...config(),
      });
    }, error => {
      loading = false;
      console.warn('[notes] CodeMirror could not be loaded; using the plain source editor.', error);
    });
  }

  const observer = new MutationObserver(sync);
  observer.observe(textarea, { attributes: true, attributeFilter: ['class', 'hidden'] });
  onEditorSettingsChange(sync, { signal: lifetime.signal });
  sync();
  return {
    destroy() {
      lifetime.abort();
      observer.disconnect();
      codeMirrorFor(textarea)?.destroy();
    },
  };
}
