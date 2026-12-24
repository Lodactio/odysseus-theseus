// ui/richEditor/visualSurface/commands.js
/**
 * Editing commands of the ProseMirror visual editor: the toolbar and menu
 * actions of formatting.js (`actionCommand`), and the keys. Every command
 * follows the ProseMirror convention (state, dispatch) => handled.
 */

const LISTS = new Set(['bullet_list', 'ordered_list']);

/** The innermost ancestor of the selection start that `test` accepts, as { node, pos, depth }. */
export function ancestor($pos, test) {
  for (let depth = $pos.depth; depth > 0; depth--) {
    const node = $pos.node(depth);
    if (test(node)) return { node, pos: $pos.before(depth), depth };
  }
  return null;
}

const listAround = $pos => ancestor($pos, node => LISTS.has(node.type.name));
const itemAround = $pos => ancestor($pos, node => node.type.name === 'list_item');

function listKind(list) {
  if (list.type.name === 'ordered_list') return 'ol';
  return list.attrs.check ? 'check' : 'ul';
}

export function createVisualCommands(pm, schema) {
  const { nodes, marks } = schema;
  const { TextSelection } = pm;

  /** Replace whole blocks, keeping the selection at the same text (nth textblock, offset). */
  function replaceKeepingText(state, dispatch, from, to, content) {
    if (!dispatch) return true;
    const place = pos => {
      const $pos = state.doc.resolve(pos);
      let index = -1;
      state.doc.nodesBetween(0, pos, (node, at) => { if (node.isTextblock && at < pos) index += 1; });
      return { index, offset: $pos.parentOffset };
    };
    const [anchor, head] = [place(state.selection.anchor), place(state.selection.head)];
    const tr = state.tr.replaceWith(from, to, content);
    const starts = [];
    tr.doc.descendants((node, pos) => { if (node.isTextblock) starts.push(pos + 1); });
    dispatch(tr.setSelection(TextSelection.create(
      tr.doc, starts[anchor.index] + anchor.offset, starts[head.index] + head.offset,
    )).scrollIntoView());
    return true;
  }

  const createList = (kind, items) => (kind === 'ol' ? nodes.ordered_list : nodes.bullet_list)
    .create(kind === 'check' ? { check: true } : null, items);

  function itemsFrom(list, kind) {
    const items = [];
    list.forEach(item => items.push(item.type.create({ checked: kind === 'check' ? item.attrs.checked === true : null }, item.content)));
    return items;
  }

  /** The selected blocks as one list: an item per paragraph or heading, and the items of lists among them. */
  function wrapInList(kind) {
    return (state, dispatch) => {
      const { $from, $to } = state.selection;
      const range = $from.blockRange($to, node => node.type === nodes.doc);
      if (!range) return false;
      const items = [];
      for (let index = range.startIndex; index < range.endIndex; index++) {
        const block = range.parent.child(index);
        if (LISTS.has(block.type.name)) items.push(...itemsFrom(block, kind));
        else if (block.type === nodes.paragraph || block.type === nodes.heading) {
          items.push(nodes.list_item.create({ checked: kind === 'check' ? false : null }, nodes.paragraph.create(null, block.content)));
        } else return false;
      }
      return replaceKeepingText(state, dispatch, range.start, range.end, createList(kind, items));
    };
  }

  const joinLists = command => pm.autoJoin(command, (before, after) => (
    before.type === after.type && LISTS.has(before.type.name) && listKind(before) === listKind(after)
  ));

  function toggleList(kind) {
    return (state, dispatch) => {
      const { $from, $to } = state.selection;
      const list = listAround($from);
      if (!list || $to.pos > list.pos + list.node.nodeSize) return joinLists(wrapInList(kind))(state, dispatch);
      // A checklist goes back to bullets first; other lists back to paragraphs.
      const target = listKind(list.node) === kind && kind === 'check' ? 'ul' : kind;
      if (listKind(list.node) === target) return pm.liftListItem(nodes.list_item)(state, dispatch);
      return replaceKeepingText(state, dispatch, list.pos, list.pos + list.node.nodeSize, createList(target, itemsFrom(list.node, target)));
    };
  }

  function toggleBlock(type, attrs = null) {
    return (state, dispatch) => {
      const { parent } = state.selection.$from;
      const active = parent.hasMarkup(type, attrs) || (type === nodes.code_block && parent.type === type);
      return pm.setBlockType(active ? nodes.paragraph : type, active ? null : attrs)(state, dispatch);
    };
  }

  /** Several selected blocks become one code block, a line each. */
  function toggleCodeBlock(state, dispatch) {
    const { $from, $to } = state.selection;
    if ($from.sameParent($to) || $from.parent.type === nodes.code_block || $from.depth !== 1 || $to.depth !== 1) {
      return toggleBlock(nodes.code_block)(state, dispatch);
    }
    const lines = [];
    state.doc.nodesBetween($from.before(), $to.after(), node => {
      if (node.isTextblock) lines.push(node.textBetween(0, node.content.size, '\n', '\n'));
      return !node.isTextblock;
    });
    if (dispatch) {
      const text = lines.join('\n');
      const tr = state.tr.replaceWith($from.before(), $to.after(), nodes.code_block.create(null, text ? schema.text(text) : null));
      dispatch(tr.setSelection(TextSelection.create(tr.doc, $from.before() + 1 + text.length)).scrollIntoView());
    }
    return true;
  }

  function toggleQuote(state, dispatch) {
    return ancestor(state.selection.$from, node => node.type === nodes.blockquote)
      ? pm.lift(state, dispatch)
      : pm.wrapIn(nodes.blockquote)(state, dispatch);
  }

  /** Put a block after the caret's top-level block (or in place of an empty one). */
  function insertBlock(node, caretInside) {
    return (state, dispatch) => {
      if (!dispatch) return true;
      const { $from } = state.selection;
      const block = $from.node(1);
      const empty = block?.type === nodes.paragraph && !block.content.size;
      const at = $from.depth ? (empty ? $from.before(1) : $from.after(1)) : state.selection.to;
      const tr = state.tr.replaceWith(at, empty ? $from.after(1) : at, node);
      const end = at + node.nodeSize;
      if (tr.doc.resolve(end).nodeAfter?.type !== nodes.paragraph) tr.insert(end, nodes.paragraph.create());
      const caret = TextSelection.near(tr.doc.resolve(caretInside ? at + 1 : end + 1), 1);
      dispatch(tr.setSelection(caret).scrollIntoView());
      return true;
    };
  }

  function insertTable(rows, columns) {
    const row = type => nodes.table_row.create(null, Array.from({ length: columns }, () => type.createAndFill()));
    return insertBlock(nodes.table.create(null, Array.from({ length: rows }, (_, index) => (
      row(index ? nodes.table_cell : nodes.table_header)
    ))), true);
  }

  /** The column's alignment lives on its header cell; the table normalizer copies it down. */
  function alignColumn(align) {
    return (state, dispatch) => {
      if (!pm.isInTable(state)) return false;
      if (dispatch) {
        const rect = pm.selectedRect(state);
        const tr = state.tr;
        for (let column = rect.left; column < rect.right; column++) {
          const pos = rect.tableStart + rect.map.map[column];
          tr.setNodeMarkup(pos, null, { ...tr.doc.nodeAt(pos).attrs, align });
        }
        dispatch(tr);
      }
      return true;
    };
  }

  /** A row added above the header becomes the header; it takes over the column alignments. */
  function rowAbove(state, dispatch) {
    return pm.addRowBefore(state, dispatch && (tr => {
      const { top, map, table, tableStart } = pm.selectedRect(state);
      if (top === 0) {
        const added = tr.doc.nodeAt(tableStart);
        added.forEach((cell, offset, column) => {
          tr.setNodeMarkup(tableStart + 1 + offset, null, { ...cell.attrs, align: table.nodeAt(map.map[column]).attrs.align });
        });
      }
      dispatch(tr);
    }));
  }

  function clearFormatting(state, dispatch) {
    const { from, to, empty } = state.selection;
    if (dispatch) {
      const tr = state.tr;
      if (empty) tr.setStoredMarks([]);
      else tr.removeMark(from, to);
      tr.setBlockType(from, to, nodes.paragraph);
      dispatch(tr.scrollIntoView());
    }
    return true;
  }

  const TABLE_ACTIONS = {
    'table:row-above': rowAbove,
    'table:row-below': pm.addRowAfter,
    'table:column-left': pm.addColumnBefore,
    'table:column-right': pm.addColumnAfter,
    'table:delete-row': pm.chainCommands(pm.deleteRow, pm.deleteTable),
    'table:delete-column': pm.chainCommands(pm.deleteColumn, pm.deleteTable),
    'table:delete': pm.deleteTable,
  };
  const ACTIONS = {
    bold: pm.toggleMark(marks.strong),
    italic: pm.toggleMark(marks.em),
    strike: pm.toggleMark(marks.strike),
    code: pm.toggleMark(marks.code),
    ul: toggleList('ul'),
    ol: toggleList('ol'),
    check: toggleList('check'),
    indent: pm.sinkListItem(nodes.list_item),
    outdent: pm.liftListItem(nodes.list_item),
    paragraph: pm.setBlockType(nodes.paragraph),
    codeblock: toggleCodeBlock,
    quote: toggleQuote,
    hr: insertBlock(nodes.horizontal_rule.create(), false),
    removeformat: clearFormatting,
    ...TABLE_ACTIONS,
  };

  /** The command for a toolbar, menu, slash or shortcut action; null when it has none. */
  function actionCommand(action) {
    if (Object.hasOwn(ACTIONS, action)) return ACTIONS[action];
    if (/^h[1-6]$/.test(action)) return toggleBlock(nodes.heading, { level: Number(action[1]) });
    if (action.startsWith('separator:')) return ACTIONS.hr;
    const table = /^table:insert:(\d+):(\d+)$/.exec(action);
    if (table) return insertTable(Number(table[1]), Number(table[2]));
    const align = /^table:column-align:(left|center|right|reset)$/.exec(action);
    return align ? alignColumn(align[1] === 'reset' ? null : align[1]) : null;
  }

  const atBlockStart = state => state.selection.empty && state.selection.$from.parent.isTextblock && state.selection.$from.parentOffset === 0;

  /** Enter on an empty heading makes it a paragraph. */
  function emptyHeadingToParagraph(state, dispatch) {
    const { $from } = state.selection;
    if ($from.parent.type !== nodes.heading || $from.parent.content.size) return false;
    return pm.setBlockType(nodes.paragraph)(state, dispatch);
  }

  function emptyItemOut(state, dispatch) {
    const { $from, empty } = state.selection;
    if (!empty || $from.parent.content.size || $from.node(-1)?.type !== nodes.list_item) return false;
    return pm.liftListItem(nodes.list_item)(state, dispatch);
  }

  function splitItem(state, dispatch) {
    const item = itemAround(state.selection.$from);
    if (!item) return false;
    return pm.splitListItem(nodes.list_item, item.node.attrs.checked === null ? undefined : { checked: false })(state, dispatch);
  }

  /** Markdown table cells hold one line: Enter goes to the cell below, or out after the last row. */
  function cellBelow(state, dispatch) {
    if (!pm.isInTable(state)) return false;
    if (!dispatch) return true;
    const { map, tableStart, left, bottom, table } = pm.selectedRect(state);
    const tr = state.tr;
    if (bottom < map.height) {
      tr.setSelection(TextSelection.near(tr.doc.resolve(tableStart + map.map[bottom * map.width + left] + 1), 1));
    } else {
      const after = tableStart - 1 + table.nodeSize;
      if (tr.doc.resolve(after).nodeAfter?.type !== nodes.paragraph) tr.insert(after, nodes.paragraph.create());
      tr.setSelection(TextSelection.create(tr.doc, after + 1));
    }
    dispatch(tr.scrollIntoView());
    return true;
  }

  function tabInTable(state, dispatch, view) {
    if (!pm.isInTable(state)) return false;
    if (pm.goToNextCell(1)(state, dispatch)) return true;
    if (!dispatch) return true;
    pm.addRowAfter(state, dispatch);
    pm.goToNextCell(1)(view.state, dispatch);
    return true;
  }

  function lineBreak(state, dispatch) {
    const { $from } = state.selection;
    if ($from.parent.type === nodes.code_block) return pm.exitCode(state, dispatch);
    if (!$from.parent.type.contentMatch.matchType(nodes.hard_break)) return true;
    dispatch?.(state.tr.replaceSelectionWith(nodes.hard_break.create(), true).scrollIntoView());
    return true;
  }

  function toggleChecked(state, dispatch) {
    const item = itemAround(state.selection.$from);
    if (!item || item.node.attrs.checked === null) return false;
    dispatch?.(state.tr.setNodeMarkup(item.pos, null, { checked: !item.node.attrs.checked }));
    return true;
  }

  /** Backspace at the start of a heading, or in an empty code block or quote, makes a paragraph. */
  function blockStartToParagraph(state, dispatch) {
    if (!atBlockStart(state)) return false;
    const { $from } = state.selection;
    const { parent } = $from;
    if (parent.type === nodes.heading || (parent.type === nodes.code_block && !parent.content.size)) {
      return pm.setBlockType(nodes.paragraph)(state, dispatch);
    }
    if ($from.node(-1)?.type === nodes.blockquote && $from.node(-1).childCount === 1 && !parent.content.size) {
      return pm.lift(state, dispatch);
    }
    return false;
  }

  function itemStartOut(state, dispatch) {
    if (!atBlockStart(state) || state.selection.$from.node(-1)?.type !== nodes.list_item) return false;
    return pm.liftListItem(nodes.list_item)(state, dispatch);
  }

  const inList = state => !!itemAround(state.selection.$from);
  const keepTabInList = command => (state, dispatch, view) => command(state, dispatch, view) || inList(state);

  const keys = {
    Enter: pm.chainCommands(
      pm.newlineInCode, cellBelow, emptyHeadingToParagraph, splitItem, emptyItemOut,
      pm.createParagraphNear, pm.liftEmptyBlock, pm.splitBlock,
    ),
    'Shift-Enter': lineBreak,
    'Mod-Enter': pm.chainCommands(toggleChecked, pm.exitCode),
    Backspace: pm.chainCommands(blockStartToParagraph, itemStartOut),
    Tab: pm.chainCommands(tabInTable, keepTabInList(pm.sinkListItem(nodes.list_item))),
    'Shift-Tab': pm.chainCommands(pm.goToNextCell(-1), keepTabInList(pm.liftListItem(nodes.list_item))),
    'Mod-z': pm.undo,
    'Shift-Mod-z': pm.redo,
    'Mod-y': pm.redo,
  };

  return { actionCommand, keys };
}
