// ui/richEditor/visualSurface/mount.js
/**
 * Puts ProseMirror on the visual body once a Markdown document is shown there.
 *
 * The classic surface is rendered first and stays whenever ProseMirror cannot
 * take over: the engine is off or the document is over the size limit in
 * Settings, the bundle did not load, or ProseMirror would write a different
 * Markdown than the baseline the document was opened with.
 */
import { usesModernVisualEditor } from '/static/js/shared/domain/editorSettings.js';
import { readEditorSettings } from '/static/js/shared/platform/editorSettingsStore.js';
import { loadProseMirror, loadedProseMirror } from '/static/js/shared/platform/editorBundles.js';
import { markdownToVisualHtml } from '../../../domain/markdownVisualCodec.js';
import { _scheduleDocumentHistoryControls } from '../../status/documentStatus.js';
import {
  captureVisualBaseline, getVisualCaretBlockInfo, isVisualSurfaceBoundTo, restoreVisualCaret, syncVisualMarkdownToDoc,
} from '../markdownVisualSync.js';
import { registerVisualSurface, visualSurfaceFor } from './registry.js';
import { createVisualSurface } from './surface.js';

export function wantsProseMirror(doc) {
  return usesModernVisualEditor(readEditorSettings(), (doc.content || '').length);
}

function mount(rich, doc, pm, onChange) {
  const html = markdownToVisualHtml(doc.content || '');
  const kept = doc._visualEditorState;
  const surface = createVisualSurface(rich, pm, {
    html,
    state: kept,
    onChange,
    onDestroy: state => { doc._visualEditorState = state; },
  });
  // The document changed while it was not shown here (an AI update, Source mode):
  // bring the kept editor to it as one more undoable step.
  if (kept) surface.setHtml(html);
  const { blocks, lossless } = surface.serialize();
  const baseline = doc._visualBaselineBlocks || [];
  if (lossless && blocks.length === baseline.length && blocks.every((block, index) => block === baseline[index])) {
    registerVisualSurface(rich, surface);
    doc._visualBlockNodeIds = surface.blockIds();
    _scheduleDocumentHistoryControls();
    return;
  }
  surface.destroy();
  doc._visualEditorState = null;
  rich.innerHTML = html;
  captureVisualBaseline(rich, doc);
}

const typedText = element => element.textContent.replace(/\u00a0/g, ' ').replace(/\n/g, '');

/**
 * Whether Markdown can hold what is being typed. A space at the end of a line or
 * a new empty paragraph cannot be written yet, so replacing the body from
 * Markdown at that moment would take it away.
 */
function holdsTypedText(rich, doc, blockIndex) {
  const rendered = document.createElement('template');
  rendered.innerHTML = markdownToVisualHtml(doc.content || '');
  const next = rendered.content.children;
  if (next.length !== rich.children.length) return false;
  const block = rich.children[blockIndex];
  return !block || typedText(block) === typedText(next[blockIndex]);
}

function upgradeWhenSafe(rich, doc, pm, onChange) {
  if (!isVisualSurfaceBoundTo(rich, doc) || visualSurfaceFor(rich)) return;
  const retry = () => {
    const events = ['input', 'compositionend', 'focusout'];
    const again = () => {
      events.forEach(name => rich.removeEventListener(name, again));
      // After the browser and the other listeners have finished with the event.
      setTimeout(() => upgradeWhenSafe(rich, doc, pm, onChange));
    };
    events.forEach(name => rich.addEventListener(name, again));
  };
  if (rich._isComposing) {
    retry();
    return;
  }
  const caret = document.activeElement === rich ? getVisualCaretBlockInfo(rich) : null;
  syncVisualMarkdownToDoc(rich, { doc });
  if (doc._visualSyncBlocked) return;
  if (caret && !holdsTypedText(rich, doc, caret.blockIndex)) {
    retry();
    return;
  }
  const { scrollTop } = rich;
  mount(rich, doc, pm, onChange);
  if (caret) restoreVisualCaret(rich, caret.blockIndex, caret.offsetInBlock);
  rich.scrollTop = scrollTop;
}

/**
 * Upgrade the visual body showing `doc` to ProseMirror: at once when the bundle
 * is loaded, otherwise as soon as it is, keeping the caret and anything typed.
 */
export function upgradeVisualSurface(rich, doc, onChange) {
  if (doc._visualSyncBlocked || !wantsProseMirror(doc)) return;
  const pm = loadedProseMirror();
  if (pm) {
    mount(rich, doc, pm, onChange);
    return;
  }
  loadProseMirror()
    .then(loaded => upgradeWhenSafe(rich, doc, loaded, onChange))
    .catch(error => console.warn('The modern visual editor is unavailable:', error));
}
