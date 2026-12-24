// ui/richEditor/visualSurface/normalize.js
/**
 * Keeps the document in shapes Markdown has: a list is a checklist or it is
 * not (its first item decides), a table's first row is its header, and a
 * column has one alignment. Runs after every change, in the same undo step.
 */
import { alertLabel } from './schema.js';

function normalizeList(list, pos, tr, nodes) {
  const check = list.type === nodes.bullet_list && list.firstChild.attrs.checked !== null;
  if (list.type === nodes.bullet_list && list.attrs.check !== check) tr.setNodeMarkup(pos, null, { check });
  list.forEach((item, offset) => {
    const checked = check ? item.attrs.checked === true : null;
    if (item.attrs.checked !== checked) tr.setNodeMarkup(pos + 1 + offset, null, { checked });
  });
}

function normalizeTable(table, pos, tr, nodes) {
  const aligns = [];
  table.firstChild.forEach(cell => aligns.push(cell.attrs.align));
  table.forEach((row, rowOffset, rowIndex) => {
    row.forEach((cell, cellOffset, column) => {
      const type = rowIndex ? nodes.table_cell : nodes.table_header;
      const align = aligns[column] ?? null;
      if (cell.type !== type || cell.attrs.align !== align) {
        tr.setNodeMarkup(pos + 2 + rowOffset + cellOffset, type, { ...cell.attrs, align });
      }
    });
  });
}

export function normalizerPlugin(pm, schema) {
  const { nodes } = schema;
  return new pm.Plugin({
    appendTransaction(transactions, before, state) {
      if (!transactions.some(tr => tr.docChanged)) return null;
      const tr = state.tr;
      state.doc.forEach((block, pos, index) => {
        // Unchanged top-level blocks are the same objects as before.
        if (index < before.doc.childCount && before.doc.child(index) === block) return;
        if (block.type === nodes.table) normalizeTable(block, pos, tr, nodes);
        if (block.type !== nodes.bullet_list && block.type !== nodes.ordered_list) return;
        normalizeList(block, pos, tr, nodes);
        block.descendants((node, offset) => {
          if (node.type === nodes.bullet_list || node.type === nodes.ordered_list) normalizeList(node, pos + 1 + offset, tr, nodes);
          return !node.isTextblock;
        });
      });
      return tr.docChanged ? tr : null;
    },
  });
}

/** Alert headings, and the placeholder state of an empty document. */
export function chromePlugin(pm, schema) {
  return new pm.Plugin({
    props: {
      attributes: ({ doc }) => (doc.childCount === 1 && doc.firstChild.type === schema.nodes.paragraph && !doc.firstChild.content.size
        ? { class: 'is-visual-empty' } : { class: 'has-visual-content' }),
      decorations({ doc }) {
        const labels = [];
        doc.forEach((block, pos) => {
          const { alert } = block.attrs;
          if (alert) labels.push(pm.Decoration.widget(pos + 1, () => alertLabel(alert), { side: -1, key: `alert-${alert}` }));
        });
        return pm.DecorationSet.create(doc, labels);
      },
    },
  });
}
