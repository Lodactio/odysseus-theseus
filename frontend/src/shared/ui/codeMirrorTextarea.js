/**
 * Mount a CodeMirror 6 editor over an existing <textarea> and keep the two in
 * lockstep, so the textarea stays the integration contract.
 *
 * Dozens of modules read and write the document through the textarea
 * (`value`, `selectionStart`, `setSelectionRange`, `focus()`, `input`
 * events, `execCommand('insertText')`). Rather than rewriting them, the
 * bridge keeps the textarea in the DOM (transparent, out of the tab order)
 * and mirrors in both directions:
 *
 *   CodeMirror -> textarea: every document change is written to the
 *   textarea's value and announced with a bubbling `input` event; the main
 *   selection is mirrored with setSelectionRange.
 *
 *   textarea -> CodeMirror: writes to `value` / selection properties on the
 *   textarea instance, and `input` events the bridge did not send, become
 *   CodeMirror transactions. They are applied as the smallest replacement
 *   (minimalTextChange), so they join the real undo history and keep the
 *   cursor. A `focus()` on the textarea moves focus to the editor once the
 *   caller's synchronous work (often execCommand on the textarea) is done.
 *
 * Key, mouse, clipboard and drag events from the editor are re-dispatched on
 * the textarea (non-bubbling) so its existing listeners keep working; a
 * listener that calls preventDefault() stops CodeMirror's own handling.
 *
 * The caller decides when the bridge is suspended (for example while a
 * legacy diff view needs the raw textarea); a suspended bridge shows the
 * textarea and hides the editor, then re-reads the textarea on resume.
 */
import { minimalTextChange } from '../domain/textChange.js';
import { editorThemeSpec, highlightSpec } from './codeMirrorTheme.js';

const bridges = new WeakMap();

const TEXTAREA = typeof HTMLTextAreaElement === 'undefined' ? null : HTMLTextAreaElement.prototype;
const ELEMENT = typeof Element === 'undefined' ? null : Element.prototype;
const nativeDescriptor = (proto, name) => {
  for (let p = proto; p; p = Object.getPrototypeOf(p)) {
    const d = Object.getOwnPropertyDescriptor(p, name);
    if (d) return d;
  }
  return null;
};

const FORWARDED_EVENTS = ['keydown', 'keyup', 'mouseup', 'paste', 'dragover', 'drop'];
const COPIED_EVENT_PROPS = [
  'key', 'code', 'keyCode', 'which', 'charCode', 'repeat', 'isComposing', 'location',
  'ctrlKey', 'metaKey', 'shiftKey', 'altKey', 'button', 'buttons', 'clientX', 'clientY',
  'clipboardData', 'dataTransfer', 'detail',
];

/** The bridge controlling a textarea, or null. */
export function codeMirrorFor(textarea) {
  return (textarea && bridges.get(textarea)) || null;
}

/** True when the textarea, or the editor standing in for it, has focus. */
export function isEditorFocused(textarea) {
  if (!textarea) return false;
  if (document.activeElement === textarea) return true;
  return !!codeMirrorFor(textarea)?.hasFocus();
}

/** True for an element that takes typed text: a form field, or the editor standing in for one. */
export function isTypingField(element) {
  return !!element && (element.tagName === 'INPUT' || element.tagName === 'TEXTAREA' || !!element.closest?.('.cmx-host'));
}

function forwardedEvent(original) {
  const clone = new Event(original.type, { bubbles: false, cancelable: true });
  for (const prop of COPIED_EVENT_PROPS) {
    if (prop in original) Object.defineProperty(clone, prop, { value: original[prop], enumerable: true });
  }
  if (typeof original.getModifierState === 'function') {
    Object.defineProperty(clone, 'getModifierState', { value: key => original.getModifierState(key) });
  }
  Object.defineProperty(clone, 'originalEvent', { value: original });
  return clone;
}

/**
 * @param {HTMLTextAreaElement} textarea
 * @param {object} cm the API from loadCodeMirror()
 * @param {object} options
 *   layout: 'overlay' (textarea is absolutely positioned; the editor covers it)
 *           or 'replace' (the editor takes the textarea's place in the flow)
 *   hostClass: extra class names for the editor host
 *   getKey(): identity of the document the textarea currently shows; a change
 *           of key swaps to that document's own editor state and undo history
 *   language: initial document language id ('markdown', 'python', ...)
 *   wrap, lineNumbers, activeLine: booleans
 *   highlightMaxChars: drop highlighting above this length
 *   isSuspended(): consulted on every refresh()
 *   observe: extra elements whose class changes trigger refresh()
 *   stateCacheSize: documents whose undo history is kept while switching (default 12)
 */
export function attachCodeMirrorToTextarea(textarea, cm, options = {}) {
  if (!textarea || !cm || !TEXTAREA) return null;
  const existing = bridges.get(textarea);
  if (existing) return existing;

  const {
    EditorView, EditorState, EditorSelection, Compartment, StateEffect, StateField, Transaction, Prec,
    Annotation, Decoration, keymap, placeholder, lineNumbers, highlightActiveLine, highlightActiveLineGutter,
    drawSelection, highlightSpecialChars, dropCursor, rectangularSelection, history, historyKeymap,
    defaultKeymap, insertTab, indentLess, highlightSelectionMatches, selectNextOccurrence, syntaxHighlighting,
    HighlightStyle, bracketMatching, indentOnInput, indentUnit, tags, undoDepth, redoDepth, undo, redo,
  } = cm;

  const layout = options.layout === 'replace' ? 'replace' : 'overlay';
  const getKey = typeof options.getKey === 'function' ? options.getKey : () => null;
  const stateCacheSize = Math.max(1, options.stateCacheSize || 12);
  let config = {
    language: options.language || null,
    wrap: options.wrap !== false,
    lineNumbers: !!options.lineNumbers,
    activeLine: options.activeLine !== false,
    highlightMaxChars: Number.isFinite(options.highlightMaxChars) ? options.highlightMaxChars : 1000000,
  };

  const valueDesc = nativeDescriptor(TEXTAREA, 'value');
  const startDesc = nativeDescriptor(TEXTAREA, 'selectionStart');
  const endDesc = nativeDescriptor(TEXTAREA, 'selectionEnd');
  const dirDesc = nativeDescriptor(TEXTAREA, 'selectionDirection');
  const scrollTopDesc = nativeDescriptor(ELEMENT, 'scrollTop');
  const scrollLeftDesc = nativeDescriptor(ELEMENT, 'scrollLeft');
  const scrollHeightDesc = nativeDescriptor(ELEMENT, 'scrollHeight');
  const clientHeightDesc = nativeDescriptor(ELEMENT, 'clientHeight');
  const nativeSetSelectionRange = TEXTAREA.setSelectionRange;
  const nativeSelect = TEXTAREA.select;
  const nativeSetRangeText = TEXTAREA.setRangeText;
  const nativeBlur = TEXTAREA.blur;
  const readText = () => valueDesc.get.call(textarea);
  const writeText = text => valueDesc.set.call(textarea, text);

  const fromTextarea = Annotation.define();
  const highlightConf = new Compartment();
  const wrapConf = new Compartment();
  const readOnlyConf = new Compartment();
  const placeholderConf = new Compartment();
  const gutterConf = new Compartment();
  const attrsConf = new Compartment();

  // Find-bar matches and pinned AI selections, drawn as mark decorations.
  const setMarks = StateEffect.define();
  const marksField = StateField.define({
    create: () => Decoration.none,
    update(value, tr) {
      let next = value.map(tr.changes);
      for (const effect of tr.effects) if (effect.is(setMarks)) next = effect.value;
      return next;
    },
    provide: field => EditorView.decorations.from(field),
  });
  // name -> { ranges: [[from, to]], className, currentClass, current }
  const markLayers = new Map();

  const host = document.createElement('div');
  host.className = `cmx-host cmx-host-${layout}${options.hostClass ? ` ${options.hostClass}` : ''}`;
  host.dataset.editorEngine = 'codemirror';

  let languageSupport = null;
  let languageToken = 0;
  let destroyed = false;
  let suspended = false;
  let pushing = false;      // writing CodeMirror's state into the textarea
  let focusing = false;     // moving focus between textarea and editor
  let updating = false;     // inside a CodeMirror update listener
  let pendingSelection = false;
  let lastSynced = readText();
  let currentKey = getKey();
  const stateCache = new Map();
  const listeners = new AbortController();

  const highlightStyle = HighlightStyle.define(highlightSpec(tags));
  const theme = EditorView.theme(editorThemeSpec());

  function highlightExtensions(length) {
    if (length > config.highlightMaxChars) return [];
    return [
      syntaxHighlighting(highlightStyle),
      bracketMatching(),
      highlightSelectionMatches({ minSelectionLength: 2, maxMatches: 200 }),
      languageSupport ? [languageSupport, indentOnInput()] : [],
    ];
  }

  function gutterExtensions() {
    return [
      config.lineNumbers ? [lineNumbers(), config.activeLine ? highlightActiveLineGutter() : []] : [],
      config.activeLine ? highlightActiveLine() : [],
    ];
  }

  function contentAttrs() {
    const attrs = {
      spellcheck: textarea.spellcheck ? 'true' : 'false',
      autocapitalize: textarea.getAttribute('autocapitalize') || 'off',
      autocorrect: textarea.getAttribute('autocorrect') || 'off',
    };
    const label = textarea.getAttribute('aria-label') || textarea.getAttribute('placeholder');
    if (label) attrs['aria-label'] = label;
    return EditorView.contentAttributes.of(attrs);
  }

  function readOnlyExtensions() {
    const locked = textarea.readOnly || textarea.disabled;
    return [EditorState.readOnly.of(locked), EditorView.editable.of(!textarea.disabled)];
  }

  // Key, pointer, clipboard and drag events reach the textarea's listeners first.
  const forwarders = {};
  for (const type of FORWARDED_EVENTS) {
    forwarders[type] = (event) => {
      if (suspended) return false;
      // Tab is CodeMirror's (insertTab / indentLess below), not the textarea's execCommand.
      if (type === 'keydown' && event.key === 'Tab') return false;
      const clone = forwardedEvent(event);
      textarea.dispatchEvent(clone);
      if (clone.cancelBubble) event.stopPropagation();
      if (clone.defaultPrevented) {
        event.preventDefault();
        return true;
      }
      return false;
    };
  }

  function baseExtensions(doc) {
    return [
      history(),
      drawSelection(),
      dropCursor(),
      highlightSpecialChars(),
      rectangularSelection(),
      EditorState.allowMultipleSelections.of(true),
      indentUnit.of('\t'),
      EditorState.tabSize.of(4),
      Prec.highest(EditorView.domEventHandlers(forwarders)),
      keymap.of([
        { key: 'Tab', run: insertTab, shift: indentLess },
        { key: 'Mod-d', run: selectNextOccurrence, preventDefault: true },
        ...historyKeymap,
        ...defaultKeymap,
      ]),
      marksField,
      theme,
      highlightConf.of(highlightExtensions(doc.length)),
      wrapConf.of(config.wrap ? EditorView.lineWrapping : []),
      readOnlyConf.of(readOnlyExtensions()),
      placeholderConf.of(textarea.placeholder ? placeholder(textarea.placeholder) : []),
      gutterConf.of(gutterExtensions()),
      attrsConf.of(contentAttrs()),
      EditorView.updateListener.of(onUpdate),
      EditorView.focusChangeEffect.of((state, focused) => {
        queueMicrotask(() => onFocusChange(focused));
        return null;
      }),
    ];
  }

  function freshState(doc) {
    return EditorState.create({ doc, extensions: baseExtensions(doc) });
  }

  const view = new EditorView({ state: freshState(lastSynced), parent: host });

  function insertHost() {
    textarea.insertAdjacentElement('afterend', host);
  }
  insertHost();
  textarea.classList.add('cmx-bridged');
  const previousTabIndex = textarea.getAttribute('tabindex');
  const previousAriaHidden = textarea.getAttribute('aria-hidden');
  textarea.setAttribute('tabindex', '-1');
  textarea.setAttribute('aria-hidden', 'true');

  // ── CodeMirror -> textarea ──
  function pushSelection(state = view.state) {
    const main = state.selection.main;
    pushing = true;
    try {
      nativeSetSelectionRange.call(textarea, main.from, main.to, main.head < main.anchor ? 'backward' : 'forward');
    } catch { /* detached */ }
    pushing = false;
  }

  function onUpdate(update) {
    updating = true;
    try {
      if (update.docChanged) {
        const fromTa = update.transactions.some(tr => tr.annotation(fromTextarea));
        const text = update.state.doc.toString();
        lastSynced = text;
        pushing = true;
        writeText(text);
        pushing = false;
        pushSelection(update.state);
        refreshHighlightBudget(update.state.doc.length, update.startState.doc.length);
        if (!fromTa) {
          // Listeners may write the textarea again; let this update finish first.
          const inputType = update.transactions.some(tr => tr.isUserEvent('delete')) ? 'deleteContentBackward' : 'insertText';
          queueMicrotask(() => {
            if (destroyed) return;
            pushing = true;
            try {
              textarea.dispatchEvent(new InputEvent('input', { bubbles: true, inputType }));
            } finally {
              pushing = false;
            }
          });
        }
      } else if (update.selectionSet) {
        pushSelection(update.state);
      }
    } finally {
      updating = false;
    }
  }

  function refreshHighlightBudget(length, previous) {
    const over = length > config.highlightMaxChars;
    const wasOver = previous > config.highlightMaxChars;
    if (over === wasOver) return;
    queueMicrotask(() => {
      if (!destroyed) view.dispatch({ effects: highlightConf.reconfigure(highlightExtensions(view.state.doc.length)) });
    });
  }

  function onFocusChange(focused) {
    if (destroyed || focusing) return;
    // Let focus/blur listeners on the textarea (history controls, flush on blur) keep working.
    const type = focused ? 'focus' : 'blur';
    if (!focused && document.activeElement === textarea) return;
    textarea.dispatchEvent(new FocusEvent(type, { bubbles: false }));
  }

  // ── textarea -> CodeMirror ──
  function dispatchSafely(spec) {
    if (destroyed) return;
    if (updating) { queueMicrotask(() => dispatchSafely(spec)); return; }
    view.dispatch(spec);
  }

  function rememberState(key, state) {
    if (key == null) return;
    stateCache.delete(key);
    stateCache.set(key, state);
    while (stateCache.size > stateCacheSize) stateCache.delete(stateCache.keys().next().value);
  }

  function swapToKey(key, text) {
    rememberState(currentKey, view.state);
    currentKey = key;
    const cached = key != null ? stateCache.get(key) : null;
    view.setState(cached || freshState(text));
    // Re-apply the current configuration: the cached state may predate it.
    view.dispatch({ effects: reconfigureAll() });
    const docText = view.state.doc.toString();
    const change = minimalTextChange(docText, text);
    if (change) {
      // The document changed while it was not shown (saved elsewhere, reloaded):
      // adopt it without an undo step, so undo never brings back another version.
      view.dispatch({ changes: change, annotations: [fromTextarea.of(true), Transaction.addToHistory.of(false)] });
    }
    lastSynced = text;
    pushSelection();
    if (markLayers.size) paintMarks();
  }

  function pull({ keepHistory = true } = {}) {
    if (destroyed || pushing) return;
    const text = readText();
    const key = getKey();
    if (key !== currentKey) {
      swapToKey(key, text);
      return;
    }
    if (text === lastSynced) return;
    const change = minimalTextChange(lastSynced, text);
    lastSynced = text;
    if (!change) return;
    const annotations = [fromTextarea.of(true), Transaction.userEvent.of('input.bridge')];
    if (!keepHistory || textarea.readOnly) annotations.push(Transaction.addToHistory.of(false));
    dispatchSafely({ changes: change, annotations });
  }

  function pullSelection() {
    pendingSelection = false;
    if (destroyed || suspended) return;
    pull();
    const length = view.state.doc.length;
    const start = Math.min(length, startDesc.get.call(textarea));
    const end = Math.min(length, endDesc.get.call(textarea));
    const backward = dirDesc?.get.call(textarea) === 'backward';
    const main = view.state.selection.main;
    if (main.from === start && main.to === end) return;
    dispatchSafely({
      selection: backward ? EditorSelection.range(end, start) : EditorSelection.range(start, end),
      scrollIntoView: true,
      annotations: fromTextarea.of(true),
    });
  }

  function scheduleSelectionPull() {
    if (pushing || pendingSelection) return;
    pendingSelection = true;
    queueMicrotask(pullSelection);
  }

  const own = (name, descriptor) => Object.defineProperty(textarea, name, { configurable: true, ...descriptor });
  own('value', {
    get: readText,
    set(text) { writeText(text); if (!pushing) pull(); },
  });
  own('selectionStart', {
    get: () => startDesc.get.call(textarea),
    set(v) { startDesc.set.call(textarea, v); scheduleSelectionPull(); },
  });
  own('selectionEnd', {
    get: () => endDesc.get.call(textarea),
    set(v) { endDesc.set.call(textarea, v); scheduleSelectionPull(); },
  });
  own('setSelectionRange', {
    value(...args) { nativeSetSelectionRange.apply(textarea, args); scheduleSelectionPull(); },
    writable: true,
  });
  own('select', {
    value() { nativeSelect.call(textarea); scheduleSelectionPull(); },
    writable: true,
  });
  own('setRangeText', {
    value(...args) { nativeSetRangeText.apply(textarea, args); if (!pushing) pull(); scheduleSelectionPull(); },
    writable: true,
  });
  // Callers drop the phone keyboard with textarea.blur(): the editor holds the focus.
  own('blur', {
    value() { nativeBlur.call(textarea); if (view.hasFocus) view.contentDOM.blur(); },
    writable: true,
  });
  // Scroll geometry belongs to the editor's scroller while the bridge is live.
  own('scrollTop', {
    get: () => (suspended ? scrollTopDesc.get.call(textarea) : view.scrollDOM.scrollTop),
    set(v) { if (suspended) scrollTopDesc.set.call(textarea, v); else view.scrollDOM.scrollTop = v; },
  });
  own('scrollLeft', {
    get: () => (suspended ? scrollLeftDesc.get.call(textarea) : view.scrollDOM.scrollLeft),
    set(v) { if (suspended) scrollLeftDesc.set.call(textarea, v); else view.scrollDOM.scrollLeft = v; },
  });
  own('scrollHeight', { get: () => (suspended ? scrollHeightDesc.get.call(textarea) : view.scrollDOM.scrollHeight) });
  own('clientHeight', { get: () => (suspended ? clientHeightDesc.get.call(textarea) : view.scrollDOM.clientHeight) });

  textarea.addEventListener('input', () => { if (!pushing) pull(); }, { signal: listeners.signal });
  textarea.addEventListener('focus', () => {
    if (suspended || focusing) return;
    // Callers focus the textarea and then edit it synchronously (execCommand);
    // hand focus to the editor once they are done.
    queueMicrotask(() => {
      if (destroyed || suspended || document.activeElement !== textarea) return;
      pullSelection();
      focusing = true;
      try { view.focus(); } finally { focusing = false; }
    });
  }, { signal: listeners.signal });
  view.scrollDOM.addEventListener('scroll', () => {
    textarea.dispatchEvent(new Event('scroll'));
  }, { passive: true, signal: listeners.signal });

  // ── attributes, visibility, metrics ──
  function reconfigureAll() {
    return [
      highlightConf.reconfigure(highlightExtensions(view.state.doc.length)),
      wrapConf.reconfigure(config.wrap ? EditorView.lineWrapping : []),
      readOnlyConf.reconfigure(readOnlyExtensions()),
      placeholderConf.reconfigure(textarea.placeholder ? placeholder(textarea.placeholder) : []),
      gutterConf.reconfigure(gutterExtensions()),
      attrsConf.reconfigure(contentAttrs()),
    ];
  }

  function syncMetrics() {
    const style = getComputedStyle(textarea);
    host.style.fontSize = style.fontSize;
    host.style.lineHeight = style.lineHeight;
    host.style.setProperty('--cmx-pad-y', style.paddingTop);
  }

  function textareaShown() {
    if (textarea.hidden || textarea.classList.contains('hidden')) return false;
    return textarea.style.display !== 'none';
  }

  function refresh() {
    if (destroyed) return;
    const shouldSuspend = typeof options.isSuspended === 'function' && !!options.isSuspended();
    if (shouldSuspend !== suspended) {
      suspended = shouldSuspend;
      textarea.classList.toggle('cmx-bridged', !suspended);
      if (suspended) {
        textarea.removeAttribute('aria-hidden');
        if (previousTabIndex == null) textarea.removeAttribute('tabindex'); else textarea.setAttribute('tabindex', previousTabIndex);
      } else {
        textarea.setAttribute('tabindex', '-1');
        textarea.setAttribute('aria-hidden', 'true');
        pull({ keepHistory: true });
      }
    }
    host.hidden = suspended || !textareaShown();
    if (!host.hidden) {
      syncMetrics();
      view.requestMeasure();
    }
  }

  const attrObserver = new MutationObserver(() => {
    if (destroyed) return;
    dispatchSafely({ effects: [readOnlyConf.reconfigure(readOnlyExtensions()), placeholderConf.reconfigure(textarea.placeholder ? placeholder(textarea.placeholder) : []), attrsConf.reconfigure(contentAttrs())] });
    refresh();
  });
  attrObserver.observe(textarea, { attributes: true, attributeFilter: ['readonly', 'disabled', 'placeholder', 'style', 'class', 'hidden', 'aria-label', 'spellcheck'] });
  const classObserver = new MutationObserver(refresh);
  for (const el of options.observe || []) if (el) classObserver.observe(el, { attributes: true, attributeFilter: ['class', 'style'] });

  refresh();
  pushSelection();

  function paintMarks() {
    const length = view.state.doc.length;
    const items = [];
    for (const layer of markLayers.values()) {
      layer.ranges.forEach((range, index) => {
        const from = Math.max(0, Math.min(length, range[0]));
        const to = Math.max(0, Math.min(length, range[1]));
        const cls = index === layer.current && layer.currentClass ? layer.currentClass : layer.className;
        if (to > from) items.push(Decoration.mark({ class: cls }).range(from, to));
      });
    }
    dispatchSafely({ effects: setMarks.of(Decoration.set(items, true)) });
  }

  function setMarkLayer(name, ranges, className, { current = -1, currentClass = '' } = {}) {
    if (!Array.isArray(ranges) || !ranges.length) markLayers.delete(name);
    else markLayers.set(name, { ranges, className, current, currentClass });
    paintMarks();
  }

  const bridge = {
    view,
    host,
    textarea,
    get suspended() { return suspended; },
    get language() { return config.language; },
    hasFocus: () => view.hasFocus,
    focus() {
      if (suspended) { textarea.focus(); return; }
      focusing = true;
      try { view.focus(); } finally { focusing = false; }
    },
    /** Re-read the textarea now (normally automatic). */
    pull: () => pull(),
    refresh,
    /** Update language/wrap/gutter/limits; languages load asynchronously. */
    configure(next = {}) {
      const previousLanguage = config.language;
      config = { ...config, ...Object.fromEntries(Object.entries(next).filter(([, v]) => v !== undefined)) };
      if (next.language !== undefined && next.language !== previousLanguage) loadLanguage(config.language);
      dispatchSafely({ effects: reconfigureAll() });
    },
    /** Named decoration layer of [start, end) offsets (find matches, pinned context, suggestions). */
    setMarkLayer,
    /** Find-bar matches; `current` is drawn stronger and scrolled into view. */
    setFindMatches(ranges, current = -1, { scroll = true } = {}) {
      setMarkLayer('find', ranges, 'cmx-find-match', { current, currentClass: 'cmx-find-current' });
      const target = Array.isArray(ranges) ? ranges[current] : null;
      if (scroll && target) {
        dispatchSafely({ effects: EditorView.scrollIntoView(Math.min(target[0], view.state.doc.length), { y: 'center' }) });
      }
    },
    /** Pinned AI-context selections. */
    setPinnedRanges(ranges) { setMarkLayer('pinned', ranges, 'cmx-pinned'); },
    /** Select [from, to) and scroll it into view without taking focus. */
    revealRange(from, to = from) {
      const length = view.state.doc.length;
      dispatchSafely({
        selection: EditorSelection.range(Math.min(length, from), Math.min(length, to)),
        effects: EditorView.scrollIntoView(Math.min(length, from), { y: 'center' }),
      });
    },
    canUndo: () => undoDepth(view.state) > 0,
    canRedo: () => redoDepth(view.state) > 0,
    undo: () => undo(view),
    redo: () => redo(view),
    /** Forget the undo history kept for a document key (e.g. after it was deleted). */
    forget(key) { stateCache.delete(key); },
    destroy() {
      if (destroyed) return;
      destroyed = true;
      listeners.abort();
      attrObserver.disconnect();
      classObserver.disconnect();
      for (const name of ['value', 'selectionStart', 'selectionEnd', 'setSelectionRange', 'select', 'setRangeText', 'blur', 'scrollTop', 'scrollLeft', 'scrollHeight', 'clientHeight']) {
        delete textarea[name];
      }
      const text = view.state.doc.toString();
      if (readText() !== text) writeText(text);
      textarea.classList.remove('cmx-bridged');
      if (previousTabIndex == null) textarea.removeAttribute('tabindex'); else textarea.setAttribute('tabindex', previousTabIndex);
      if (previousAriaHidden == null) textarea.removeAttribute('aria-hidden'); else textarea.setAttribute('aria-hidden', previousAriaHidden);
      const hadFocus = view.hasFocus;
      view.destroy();
      host.remove();
      bridges.delete(textarea);
      if (hadFocus) textarea.focus();
    },
  };

  function loadLanguage(id) {
    const token = ++languageToken;
    const apply = support => {
      if (destroyed || token !== languageToken) return;
      languageSupport = support || null;
      dispatchSafely({ effects: highlightConf.reconfigure(highlightExtensions(view.state.doc.length)) });
    };
    if (!id) { apply(null); return; }
    Promise.resolve(cm.loadLanguage(id)).then(apply, error => {
      console.warn('[editor] language grammar could not be loaded:', id, error);
      apply(null);
    });
  }
  loadLanguage(config.language);

  bridges.set(textarea, bridge);
  // Mounted while the user was already typing in the textarea: carry on in the editor.
  if (document.activeElement === textarea && !suspended) {
    const length = view.state.doc.length;
    dispatchSafely({ selection: EditorSelection.range(Math.min(length, startDesc.get.call(textarea)), Math.min(length, endDesc.get.call(textarea))) });
    bridge.focus();
  }
  return bridge;
}
