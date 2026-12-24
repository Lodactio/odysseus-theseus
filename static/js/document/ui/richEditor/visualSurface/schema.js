// ui/richEditor/visualSurface/schema.js
/**
 * The ProseMirror schema of the visual Markdown editor. It holds exactly what
 * markdownVisualCodec.js can write back as Markdown, so content the source
 * cannot represent (a line break in a heading, a list inside a table cell)
 * cannot be created in the first place. The DOM it renders matches
 * markdownToVisualHtml(), which the stylesheet and the DOM readers (outline,
 * find, menus) are written for.
 */
import { _normalizeRichLinkUrl } from '../../../domain/richTextRules.js';

const ALERT_TYPES = new Set(['NOTE', 'TIP', 'IMPORTANT', 'WARNING', 'CAUTION']);
const ALIGNMENTS = new Set(['left', 'center', 'right']);

/** An empty block is rendered with a lone <br>; it is not a line break. */
function isPlaceholderBreak(br) {
  const next = br.nextSibling;
  return !br.previousSibling && (!next || /^(UL|OL)$/.test(next.nodeName));
}

function linkHref(dom) {
  return _normalizeRichLinkUrl(dom.getAttribute('href')) || '';
}

export function alertLabel(type) {
  const label = document.createElement('p');
  label.contentEditable = 'false';
  const text = document.createElement('span');
  text.className = 'markdown-alert-label';
  text.dataset.alertLabel = type;
  text.textContent = type[0] + type.slice(1).toLowerCase();
  label.appendChild(text);
  return label;
}

export function createVisualSchema(pm) {
  const headings = [1, 2, 3, 4, 5, 6];
  const tables = pm.tableNodes({
    tableGroup: 'block',
    cellContent: 'cell_text',
    cellAttributes: {
      align: {
        default: null,
        getFromDOM: dom => (ALIGNMENTS.has(dom.style.textAlign) ? dom.style.textAlign : null),
        setDOMAttr: (value, attrs) => { if (value) attrs.style = `text-align: ${value};`; },
      },
    },
  });
  return new pm.Schema({
    nodes: {
      doc: { content: 'block+' },
      paragraph: {
        group: 'block',
        content: 'inline*',
        parseDOM: [
          // The alert heading ("Note") is drawn by the editor, never part of the text.
          { tag: 'p', priority: 70, ignore: true, getAttrs: dom => (dom.querySelector(':scope > [data-alert-label]') ? null : false) },
          { tag: 'p' },
        ],
        toDOM: () => ['p', 0],
      },
      heading: {
        group: 'block',
        content: '(text | image)*',
        defining: true,
        attrs: { level: { default: 1 } },
        parseDOM: headings.map(level => ({ tag: `h${level}`, attrs: { level } })),
        toDOM: node => [`h${node.attrs.level}`, 0],
      },
      blockquote: {
        group: 'block',
        content: 'paragraph+',
        defining: true,
        attrs: { alert: { default: null } },
        parseDOM: [{
          tag: 'blockquote',
          getAttrs: (dom) => {
            const alert = String(dom.dataset.alert || '').toUpperCase();
            return { alert: ALERT_TYPES.has(alert) ? alert : null };
          },
        }],
        toDOM: ({ attrs: { alert } }) => ['blockquote', alert
          ? { class: `markdown-alert markdown-alert-${alert.toLowerCase()}`, 'data-alert': alert } : {}, 0],
      },
      code_block: {
        group: 'block',
        content: 'text*',
        marks: '',
        code: true,
        defining: true,
        attrs: { lang: { default: '' } },
        parseDOM: [{
          tag: 'pre',
          preserveWhitespace: 'full',
          getAttrs: (dom) => {
            const code = dom.querySelector('code') || dom;
            const named = [...code.classList].find(name => name.startsWith('language-')) || '';
            return { lang: code.dataset.lang || named.slice('language-'.length) };
          },
        }],
        toDOM: ({ attrs: { lang } }) => ['pre', ['code', lang ? { class: `language-${lang}`, 'data-lang': lang } : {}, 0]],
      },
      horizontal_rule: { group: 'block', parseDOM: [{ tag: 'hr' }], toDOM: () => ['hr'] },
      // A checklist is a bullet list whose items carry a checked state; keeping one
      // item type lets every list command work across nested lists of any kind.
      bullet_list: {
        group: 'block list',
        content: 'list_item+',
        attrs: { check: { default: false } },
        parseDOM: [{ tag: 'ul', getAttrs: dom => ({ check: dom.classList.contains('rich-checklist') }) }],
        toDOM: node => ['ul', node.attrs.check ? { class: 'rich-checklist' } : {}, 0],
      },
      ordered_list: {
        group: 'block list',
        content: 'list_item+',
        attrs: { start: { default: 1 } },
        parseDOM: [{ tag: 'ol', getAttrs: dom => ({ start: Number.isInteger(dom.start) ? dom.start : 1 }) }],
        toDOM: node => ['ol', node.attrs.start === 1 ? {} : { start: node.attrs.start }, 0],
      },
      list_item: {
        content: 'paragraph list*',
        defining: true,
        attrs: { checked: { default: null } },
        parseDOM: [{
          tag: 'li',
          getAttrs: dom => ({
            checked: dom.parentElement?.classList.contains('rich-checklist') ? dom.dataset.checked === 'true' : null,
          }),
        }],
        toDOM: ({ attrs: { checked } }) => ['li', checked === null ? {}
          : { 'data-checked': String(checked), 'aria-checked': String(checked) }, 0],
      },
      cell_text: {
        content: '(text | image)*',
        parseDOM: [{ tag: 'p', context: 'table_cell/|table_header/' }],
        toDOM: () => ['p', 0],
      },
      ...tables,
      text: { group: 'inline' },
      image: {
        group: 'inline',
        inline: true,
        draggable: true,
        attrs: { src: {}, alt: { default: '' } },
        parseDOM: [{ tag: 'img[src]', getAttrs: dom => ({ src: dom.getAttribute('src'), alt: dom.getAttribute('alt') || '' }) }],
        toDOM: node => ['img', { class: 'richtext-image', src: node.attrs.src, alt: node.attrs.alt }],
      },
      hard_break: {
        group: 'inline',
        inline: true,
        selectable: false,
        linebreakReplacement: true,
        parseDOM: [
          { tag: 'br', priority: 60, ignore: true, getAttrs: dom => (isPlaceholderBreak(dom) ? null : false) },
          { tag: 'br' },
        ],
        toDOM: () => ['br'],
      },
    },
    marks: {
      link: {
        attrs: { href: {} },
        inclusive: false,
        parseDOM: [{ tag: 'a[href]', getAttrs: dom => { const href = linkHref(dom); return href ? { href } : false; } }],
        toDOM: mark => ['a', { href: mark.attrs.href, rel: 'noopener noreferrer' }, 0],
      },
      strong: {
        parseDOM: [
          { tag: 'strong' },
          { tag: 'b', getAttrs: dom => (dom.style.fontWeight === 'normal' ? false : null) },
          { style: 'font-weight', getAttrs: value => (/^(bold(er)?|[6-9]\d{2})$/.test(value) ? null : false) },
        ],
        toDOM: () => ['strong', 0],
      },
      em: { parseDOM: [{ tag: 'em' }, { tag: 'i' }, { style: 'font-style=italic' }], toDOM: () => ['em', 0] },
      strike: {
        parseDOM: [{ tag: 'del' }, { tag: 's' }, { tag: 'strike' }, { style: 'text-decoration-line=line-through' }],
        toDOM: () => ['del', 0],
      },
      code: { code: true, parseDOM: [{ tag: 'code' }], toDOM: () => ['code', 0] },
    },
  });
}
