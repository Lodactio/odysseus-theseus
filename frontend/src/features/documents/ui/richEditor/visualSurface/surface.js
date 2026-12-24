// ui/richEditor/visualSurface/surface.js
/**
 * One ProseMirror editor mounted on the visual body (#doc-email-richbody).
 *
 * The body element itself is ProseMirror's editable root, so the modules that
 * read it (outline, find, menus, statistics, toolbar state) keep reading the
 * same blocks. Changes go through this object instead of execCommand, which is
 * what gives the editor a real undo history: AI updates replace only the
 * blocks that differ and can be undone like typing.
 *
 * Markdown is still written by markdownVisualCodec.js: `serialize()` hands it
 * one descriptor per top-level block, cached per (immutable) block node, and
 * `blockIds()` says which blocks are the ones that were rendered.
 */
import { blockNode } from '../../../domain/visualDocumentNodes.js';
import { serializeVisualNodesToBlocks } from '../../../domain/markdownVisualCodec.js';
import { _RICH_BLOCK_INPUT_RULES } from '../../../domain/richTextRules.js';
import { ancestor, createVisualCommands } from './commands.js';
import { chromePlugin, normalizerPlugin } from './normalize.js';
import { createVisualSchema } from './schema.js';

// A composition's last DOM change is read a moment after compositionend.
const COMPOSITION_SETTLE_MS = 50;

let shared = null;
let nextBlockId = 0;
const serializedBlocks = new WeakMap();

function sharedParts(pm) {
  if (shared?.pm !== pm) {
    const schema = createVisualSchema(pm);
    shared = { pm, schema, parser: pm.DOMParser.fromSchema(schema), commands: createVisualCommands(pm, schema) };
  }
  return shared;
}

/** Stable ids for top-level blocks, so a moved block is never mistaken for an edited one. */
function blockIdPlugin(pm) {
  const key = new pm.PluginKey('visualBlockIds');
  const fresh = count => Array.from({ length: count }, () => ++nextBlockId);
  const plugin = new pm.Plugin({
    key,
    state: {
      init: (config, state) => fresh(state.doc.childCount),
      apply(tr, ids, before) {
        if (!tr.docChanged) return ids;
        const kept = new Map();
        before.doc.forEach((block, pos, index) => {
          const mapped = tr.mapping.mapResult(pos, 1);
          if (!mapped.deletedAfter && !kept.has(mapped.pos)) kept.set(mapped.pos, ids[index]);
        });
        const next = [];
        tr.doc.forEach((block, pos) => next.push(kept.get(pos) ?? ++nextBlockId));
        return next;
      },
    },
  });
  return { plugin, read: state => key.getState(state) };
}

function serializeBlock(block) {
  let result = serializedBlocks.get(block);
  if (!result) {
    const context = { lossless: true, reasons: [] };
    result = { blocks: serializeVisualNodesToBlocks([blockNode(block)], context), ...context };
    serializedBlocks.set(block, result);
  }
  return result;
}

/** Markdown table cells hold one line; blocks pasted inside a cell become text in it. */
function flattenCells(root) {
  root.querySelectorAll('td, th').forEach(cell => {
    cell.querySelectorAll('p, div, ul, ol, li, h1, h2, h3, h4, h5, h6, blockquote, pre, br').forEach(block => {
      block.replaceWith(...(block.previousSibling ? [' '] : []), ...block.childNodes, ...(block.nextSibling ? [' '] : []));
    });
  });
}

// The app sets attributes of its own on these elements (the selected image, the
// compact style of one-line code blocks). ProseMirror would undo them, and the
// app set them again, forever.
const ignoreMutation = mutation => mutation.type === 'attributes';

function imageView(node) {
  const dom = document.createElement('img');
  dom.className = 'richtext-image';
  dom.src = node.attrs.src;
  dom.alt = node.attrs.alt;
  return { dom, ignoreMutation };
}

function codeBlockView({ attrs: { lang } }) {
  const dom = document.createElement('pre');
  const contentDOM = dom.appendChild(document.createElement('code'));
  if (lang) {
    contentDOM.className = `language-${lang}`;
    contentDOM.dataset.lang = lang;
  }
  return { dom, contentDOM, ignoreMutation };
}

/**
 * @param {HTMLElement} rich the editable body
 * @param {object} pm the API from loadProseMirror()
 * @param {object} options
 *   html: the document, from markdownToVisualHtml()
 *   state: an EditorState kept from an earlier surface of the same document
 *   onChange(): called after every change the user or a command made
 *   onDestroy(state): receives the state for the next surface of the document
 */
export function createVisualSurface(rich, pm, { html, state: keptState = null, onChange = () => {}, onDestroy = () => {} }) {
  const { schema, parser, commands } = sharedParts(pm);
  const { nodes, marks } = schema;
  const blockIds = keptState?.visualBlockIds || blockIdPlugin(pm);
  let silent = false;
  let settleTimer = 0;

  const parse = (markup) => {
    const body = new DOMParser().parseFromString(`<body>${markup}</body>`, 'text/html').body;
    return parser.parse(body, { preserveWhitespace: 'full' });
  };

  /** "# ", "- ", "[x] "... at the start of a paragraph or list item. */
  function handleTextInput(view, from, to, text) {
    if (text !== ' ' || from !== to) return false;
    const { $from } = view.state.selection;
    if ($from.parent.type !== nodes.paragraph) return false;
    const marker = $from.parent.textBetween(0, $from.parentOffset, '\n', '\ufffc');
    const start = $from.start();
    const container = $from.node(-1);
    if (container.type === nodes.list_item) {
      const box = /^\[( ?|[xX])\]$/.exec(marker);
      if (!box || $from.node(-2).type !== nodes.bullet_list) return false;
      view.dispatch(view.state.tr.delete(start, from));
      if (container.attrs.checked === null) run('check', { adopt: false });
      setItemChecked(ancestor(view.state.selection.$from, node => node.type === nodes.list_item), /x/i.test(box[1]));
      return true;
    }
    const rule = $from.depth === 1 && _RICH_BLOCK_INPUT_RULES.get(marker);
    if (!rule) return false;
    view.dispatch(view.state.tr.delete(start, from));
    run(rule.action, { adopt: false });
    if (rule.checked) setItemChecked(ancestor(view.state.selection.$from, node => node.type === nodes.list_item), true);
    return true;
  }

  const editorState = keptState?.editorState || pm.EditorState.create({
    doc: parse(html),
    plugins: [
      pm.keymap(commands.keys),
      pm.keymap(pm.baseKeymap),
      pm.history(),
      pm.tableEditing(),
      pm.gapCursor(),
      pm.dropCursor({ color: 'var(--red)', width: 2 }),
      normalizerPlugin(pm, schema),
      blockIds.plugin,
      chromePlugin(pm, schema),
    ],
  });

  const announce = () => {
    clearTimeout(settleTimer);
    if (view.composing) settleTimer = setTimeout(announce, COMPOSITION_SETTLE_MS);
    else onChange();
  };

  rich.replaceChildren();
  const view = new pm.EditorView({ mount: rich }, {
    state: editorState,
    nodeViews: { image: imageView, code_block: codeBlockView },
    handleTextInput,
    dispatchTransaction(tr) {
      view.updateState(view.state.apply(tr));
      if (tr.docChanged && !silent) announce();
    },
  });

  /**
   * Follow the DOM selection now. ProseMirror reads it a moment later, which is
   * too late for a menu or dialog that restores a selection just to act on it.
   */
  function adoptDomSelection() {
    const current = view.state.selection;
    // Cell, gap and whole-document selections are ProseMirror's own; the DOM only approximates them.
    if (!(current instanceof pm.TextSelection || current instanceof pm.NodeSelection)) return;
    const selection = window.getSelection?.();
    if (!selection?.rangeCount) return;
    const range = selection.getRangeAt(0);
    if (!rich.contains(range.startContainer) || !rich.contains(range.endContainer)) return;
    const at = positions(range);
    if (!at || (at.from === current.from && at.to === current.to)) return;
    const next = selectionBetween(at);
    if (next.from !== current.from || next.to !== current.to) view.dispatch(view.state.tr.setSelection(next));
  }

  function positions(range) {
    try {
      const from = view.posAtDOM(range.startContainer, range.startOffset, 1);
      const to = range.collapsed ? from : view.posAtDOM(range.endContainer, range.endOffset, -1);
      return { from: Math.min(from, to), to: Math.max(from, to) };
    } catch {
      return null;
    }
  }

  function selectionBetween({ from, to }) {
    const { doc } = view.state;
    const $from = doc.resolve(from);
    if (to === from + 1 && $from.nodeAfter?.type === nodes.image) return pm.NodeSelection.create(doc, from);
    return pm.TextSelection.between($from, doc.resolve(to));
  }

  function run(action, { adopt = true } = {}) {
    const command = commands.actionCommand(action);
    if (!command) return false;
    if (adopt) adoptDomSelection();
    return command(view.state, view.dispatch, view);
  }

  function setItemChecked(item, checked) {
    if (!item || item.node.attrs.checked === null) return false;
    view.dispatch(view.state.tr.setNodeMarkup(item.pos, null, { checked }));
    return true;
  }

  /** The document node a DOM node was drawn for, as { node, pos }. */
  function nodeAtDom(dom, name) {
    if (!dom?.isConnected || !rich.contains(dom)) return null;
    const pos = view.posAtDOM(dom, 0);
    const leaf = view.state.doc.nodeAt(pos);
    if (leaf?.type.name === name) return { node: leaf, pos };
    return ancestor(view.state.doc.resolve(pos), node => node.type.name === name);
  }

  /** The link around or at a position, widened over every run that shares its address. */
  function linkAt(pos) {
    const $pos = view.state.doc.resolve(pos);
    const mark = marks.link.isInSet($pos.nodeAfter?.marks || []) || marks.link.isInSet($pos.nodeBefore?.marks || []);
    if (!mark) return null;
    let from = null;
    let to = null;
    $pos.parent.forEach((node, offset) => {
      const start = $pos.start() + offset;
      const end = start + node.nodeSize;
      if (!mark.isInSet(node.marks)) return;
      if (to === start) to = end;
      else if (from === null || to < pos) { from = start; to = end; }
    });
    return { from, to, href: mark.attrs.href, text: view.state.doc.textBetween(from, to) };
  }

  function insertInline(content, range) {
    if (range) view.dispatch(view.state.tr.setSelection(selectionBetween(range)));
    view.dispatch(view.state.tr.replaceSelection(new pm.Slice(pm.Fragment.from(content), 0, 0)).scrollIntoView());
  }

  return {
    engine: 'prosemirror',
    view,
    run,
    adoptDomSelection,
    focus: () => view.focus(),

    serialize() {
      const result = { blocks: [], lossless: true, reasons: [] };
      view.state.doc.forEach(block => {
        const { blocks, lossless, reasons } = serializeBlock(block);
        result.blocks.push(...blocks);
        result.lossless &&= lossless;
        result.reasons.push(...reasons);
      });
      return { ...result, markdown: result.blocks.join('\n\n').trim() };
    },
    blockIds: () => blockIds.read(view.state),
    /** Plain HTML of the document, for the recovery draft. */
    html() {
      const holder = document.createElement('div');
      holder.appendChild(pm.DOMSerializer.fromSchema(schema).serializeFragment(view.state.doc.content));
      return holder.innerHTML;
    },

    /**
     * Show another version of the document (an AI update, a restored version).
     * Only the part that differs is replaced, so the caret and the undo
     * history survive. Does not call onChange: the caller has the content.
     */
    setHtml(markup) {
      const next = parse(markup);
      const { doc } = view.state;
      const start = doc.content.findDiffStart(next.content);
      if (start === null) return;
      let { a, b } = doc.content.findDiffEnd(next.content);
      const overlap = start - Math.min(a, b);
      if (overlap > 0) { a += overlap; b += overlap; }
      const tr = view.state.tr.replace(start, a, next.slice(start, b));
      silent = true;
      try {
        // Its own undo step: neither joined to earlier typing nor to what follows.
        view.dispatch(pm.closeHistory(tr));
        view.dispatch(pm.closeHistory(view.state.tr));
      } finally {
        silent = false;
      }
    },

    commandState(command) {
      const { state } = view;
      const { $from, empty, from, to } = state.selection;
      const mark = { bold: marks.strong, italic: marks.em, strikeThrough: marks.strike }[command];
      if (mark) return empty ? !!mark.isInSet(state.storedMarks || $from.marks()) : state.doc.rangeHasMark(from, to, mark);
      const list = ancestor($from, node => node.type.spec.group?.split(' ').includes('list'));
      if (command === 'insertOrderedList') return list?.node.type === nodes.ordered_list;
      if (command === 'insertUnorderedList') return list?.node.type === nodes.bullet_list;
      return false;
    },
    inCode: () => !!marks.code.isInSet(view.state.storedMarks || view.state.selection.$from.marks()),

    canUndo: () => pm.undoDepth(view.state) > 0,
    canRedo: () => pm.redoDepth(view.state) > 0,
    undo: () => pm.undo(view.state, view.dispatch),
    redo: () => pm.redo(view.state, view.dispatch),

    pasteHtml(markup) {
      const { body } = new DOMParser().parseFromString(markup, 'text/html');
      flattenCells(body);
      adoptDomSelection();
      view.pasteHTML(body.innerHTML);
    },
    pasteText(text) {
      adoptDomSelection();
      view.pasteText(text);
    },
    /** Replace DOM ranges with text in one undo step. */
    replaceRanges(items) {
      const tr = view.state.tr;
      items.map(({ range, text }) => ({ ...positions(range), text }))
        .filter(item => Number.isInteger(item.from))
        .sort((a, b) => b.from - a.from)
        .forEach(({ from, to, text }) => {
          if (text) tr.insertText(text, from, to);
          else tr.delete(from, to);
        });
      if (tr.docChanged) view.dispatch(tr);
      return tr.docChanged;
    },

    /** Insert images as paragraphs of their own, at a DOM range or the end. Returns the last <img>. */
    insertImages(images, range = null) {
      const at = range && positions(range);
      const $at = view.state.doc.resolve(at ? at.from : view.state.doc.content.size);
      const block = $at.depth ? $at.node(1) : null;
      const empty = block?.type === nodes.paragraph && !block.content.size;
      const start = $at.depth ? (empty ? $at.before(1) : $at.after(1)) : $at.pos;
      const content = images.map(attrs => nodes.paragraph.create(null, nodes.image.create(attrs)));
      const tr = view.state.tr.replaceWith(start, empty ? $at.after(1) : start, content);
      const end = start + content.reduce((size, node) => size + node.nodeSize, 0);
      if (tr.doc.resolve(end).nodeAfter?.type !== nodes.paragraph) tr.insert(end, nodes.paragraph.create());
      view.dispatch(tr.setSelection(pm.TextSelection.create(tr.doc, end + 1)).scrollIntoView());
      const dom = view.nodeDOM(end - 2);
      return dom?.nodeName === 'IMG' ? dom : null;
    },
    deleteImage(dom) {
      const image = nodeAtDom(dom, 'image');
      if (!image) return false;
      view.dispatch(view.state.tr.delete(image.pos, image.pos + image.node.nodeSize));
      return true;
    },

    /** What the link dialog edits: the link at the selection, or the selected text. */
    linkTarget() {
      adoptDomSelection();
      const { from, to } = view.state.selection;
      return linkAt(from) || { from, to, href: '', text: view.state.doc.textBetween(from, to, ' ') };
    },
    setLink({ from, to, text: before = '' }, { href, text }) {
      const mark = marks.link.create({ href });
      if (to > from && text === before) {
        const tr = view.state.tr.removeMark(from, to, marks.link).addMark(from, to, mark);
        view.dispatch(tr.setSelection(pm.TextSelection.create(tr.doc, to)).removeStoredMark(marks.link).scrollIntoView());
      } else {
        const kept = view.state.doc.resolve(from).marks().filter(item => item.type !== marks.link);
        insertInline(schema.text(text || href, mark.addToSet(kept)), { from, to });
      }
    },
    /** Links the selection (or inserts the address); false where links are not allowed. */
    pasteLink(href, text) {
      adoptDomSelection();
      const { $from, $to, empty, from, to } = view.state.selection;
      if (!$from.sameParent($to) || !$from.parent.type.allowsMarkType(marks.link)) return false;
      const selected = view.state.doc.textBetween(from, to);
      this.setLink({ from, to, text: selected }, { href, text: empty ? text : selected });
      return true;
    },
    unlink(dom) {
      adoptDomSelection();
      const link = linkAt(dom?.isConnected ? view.posAtDOM(dom, 0) : view.state.selection.from);
      if (!link) return false;
      view.dispatch(view.state.tr.removeMark(link.from, link.to, marks.link));
      return true;
    },

    setChecked: (dom, checked) => setItemChecked(nodeAtDom(dom, 'list_item'), checked),
    setAlert(type) {
      adoptDomSelection();
      const quote = ancestor(view.state.selection.$from, node => node.type === nodes.blockquote);
      if (!quote) return false;
      view.dispatch(view.state.tr.setNodeMarkup(quote.pos, null, { alert: type }));
      return true;
    },
    setCodeLanguage(lang) {
      adoptDomSelection();
      const block = ancestor(view.state.selection.$from, node => node.type === nodes.code_block);
      if (!block) return false;
      view.dispatch(view.state.tr.setNodeMarkup(block.pos, null, { lang }));
      return true;
    },

    destroy() {
      clearTimeout(settleTimer);
      onDestroy({ editorState: view.state, visualBlockIds: blockIds });
      view.destroy();
      rich.classList.remove('ProseMirror', 'ProseMirror-focused', 'ProseMirror-hideselection', 'is-visual-empty', 'has-visual-content');
      // ProseMirror takes its attributes with it; the body stays an editor for the next document.
      rich.contentEditable = 'true';
    },
  };
}
