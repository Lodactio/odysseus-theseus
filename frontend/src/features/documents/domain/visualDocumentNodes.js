// frontend/src/features/documents/domain/visualDocumentNodes.js
/**
 * Turns the ProseMirror document of the visual Markdown editor into the
 * descriptor nodes that markdownVisualCodec.js serializes, so both visual
 * engines write Markdown through the same codec and the same fidelity checks.
 * Pure: it only reads the `type.name`, `attrs`, `marks`, `text` and children
 * of the nodes it is given.
 */

const element = (tag, children = [], extra = {}) => ({
  type: 'element', tag, attrs: {}, classes: [], style: {}, children, ...extra,
});

const MARK_TAGS = { strong: 'strong', em: 'em', strike: 'del', code: 'code', link: 'a' };
// Outermost first when several marks span the same text.
const MARK_ORDER = ['link', 'strong', 'em', 'strike', 'code'];

function wrapMark(mark, children) {
  const attrs = mark.type.name === 'link' ? { href: mark.attrs.href } : {};
  return element(MARK_TAGS[mark.type.name], children, { attrs });
}

function inlineLeaf(node) {
  if (node.isText) return { type: 'text', text: node.text };
  if (node.type.name === 'hard_break') return element('br');
  return element('img', [], { attrs: { src: node.attrs.src, alt: node.attrs.alt || '' }, classes: ['richtext-image'] });
}

/**
 * Nest flat marked runs so that the mark covering the longest stretch is
 * outermost: `**a *b* c**` stays one strong run instead of three.
 */
function nestMarks(items) {
  const out = [];
  let index = 0;
  while (index < items.length) {
    const { leaf, marks } = items[index];
    if (!marks.length) {
      out.push(leaf);
      index += 1;
      continue;
    }
    let best = null;
    for (const mark of marks) {
      let end = index + 1;
      while (end < items.length && items[end].marks.some(other => other.eq(mark))) end += 1;
      if (!best || end > best.end) best = { mark, end };
    }
    const inner = items.slice(index, best.end)
      .map(item => ({ leaf: item.leaf, marks: item.marks.filter(mark => !mark.eq(best.mark)) }));
    out.push(wrapMark(best.mark, nestMarks(inner)));
    index = best.end;
  }
  return out;
}

function childrenOf(node) {
  const out = [];
  node.forEach(child => out.push(child));
  return out;
}

// An empty line is a lone <br>, as in the browser's own editing; headings and list
// items are just empty, because the codec reads a <br> there as a line break.
function inlineNodes(block, empty = [element('br')]) {
  const items = childrenOf(block).map(child => ({
    leaf: inlineLeaf(child),
    marks: [...child.marks].sort((a, b) => MARK_ORDER.indexOf(a.type.name) - MARK_ORDER.indexOf(b.type.name)),
  }));
  return items.length ? nestMarks(items) : empty;
}

function listItem(node) {
  const children = childrenOf(node).flatMap(child => (
    child.type.name === 'paragraph' ? inlineNodes(child, []) : [blockNode(child)]
  ));
  const attrs = node.attrs.checked === null ? {} : { 'data-checked': String(node.attrs.checked) };
  return element('li', children, { attrs });
}

/** The codec descriptor of one block node. */
export function blockNode(node) {
  switch (node.type.name) {
    case 'heading':
      return element(`h${node.attrs.level}`, inlineNodes(node, []));
    case 'blockquote':
      return element('blockquote', childrenOf(node).map(blockNode), {
        attrs: node.attrs.alert ? { 'data-alert': node.attrs.alert } : {},
      });
    case 'code_block': {
      const attrs = node.attrs.lang ? { 'data-lang': node.attrs.lang } : {};
      const body = node.textContent ? [{ type: 'text', text: node.textContent }] : [element('br')];
      return element('pre', [element('code', body, { attrs })]);
    }
    case 'horizontal_rule':
      return element('hr');
    case 'bullet_list':
      return element('ul', childrenOf(node).map(listItem), { classes: node.attrs.check ? ['rich-checklist'] : [] });
    case 'ordered_list':
      return element('ol', childrenOf(node).map(listItem), {
        attrs: node.attrs.start === 1 ? {} : { start: String(node.attrs.start) },
      });
    case 'table':
      return element('table', childrenOf(node).map(row => element('tr', childrenOf(row).map(cell => element(
        cell.type.name === 'table_header' ? 'th' : 'td',
        cell.firstChild ? inlineNodes(cell.firstChild) : [element('br')],
        { style: cell.attrs.align ? { textAlign: cell.attrs.align } : {} },
      )))));
    default:
      return element('p', inlineNodes(node));
  }
}
