// Commands, normalization and Markdown output of the ProseMirror visual editor,
// run on the published bundle without a browser.
import test from 'node:test';
import assert from 'node:assert/strict';
import pm from '../static/lib/prosemirror/prosemirror.min.js';
import { blockNode } from '../frontend/src/features/documents/domain/visualDocumentNodes.js';
import { serializeVisualNodesToBlocks } from '../frontend/src/features/documents/domain/markdownVisualCodec.js';
import { createVisualCommands } from '../frontend/src/features/documents/ui/richEditor/visualSurface/commands.js';
import { normalizerPlugin } from '../frontend/src/features/documents/ui/richEditor/visualSurface/normalize.js';
import { createVisualSchema } from '../frontend/src/features/documents/ui/richEditor/visualSurface/schema.js';

const schema = createVisualSchema(pm);
const commands = createVisualCommands(pm, schema);
const { nodes, marks } = schema;

const inline = parts => [parts].flat().map(part => (typeof part === 'string' ? schema.text(part) : part));
const p = (...parts) => nodes.paragraph.create(null, inline(parts.flat()));
const li = (text, checked = null, ...rest) => nodes.list_item.create({ checked }, [p(text), ...rest]);
const ul = (...items) => nodes.bullet_list.create({ check: items[0].attrs.checked !== null }, items);
const ol = (...items) => nodes.ordered_list.create(null, items);
const cell = (type, text) => type.create(null, nodes.cell_text.create(null, text ? schema.text(text) : null));
const row = (type, ...texts) => nodes.table_row.create(null, texts.map(text => cell(type, text)));
const table = (head, ...rows) => nodes.table.create(null, [row(nodes.table_header, ...head), ...rows.map(texts => row(nodes.table_cell, ...texts))]);

/** An editor over `blocks` with the text `selected` selected (or the caret before it). */
function editor(blocks, selected, { caret = false } = {}) {
  let state = pm.EditorState.create({ doc: nodes.doc.create(null, blocks), plugins: [pm.history(), normalizerPlugin(pm, schema)] });
  const select = (first, last = first) => {
    let from; let to;
    state.doc.descendants((node, pos) => {
      if (!node.isText) return;
      if (from === undefined && node.text.includes(first)) from = pos + node.text.indexOf(first);
      if (node.text.includes(last)) to = pos + node.text.indexOf(last) + last.length;
    });
    state = state.apply(state.tr.setSelection(pm.TextSelection.create(state.doc, from, caret ? from : to)));
  };
  if (selected) select(...[selected].flat());
  const view = { get state() { return state; } };
  const dispatch = tr => { state = state.apply(tr); };
  return {
    act: action => commands.actionCommand(action)(state, dispatch, view),
    key: name => commands.keys[name](state, dispatch, view),
    undo: () => pm.undo(state, dispatch),
    select,
    markdown() {
      const context = { lossless: true, reasons: [] };
      const descriptors = [];
      state.doc.forEach(block => descriptors.push(blockNode(block)));
      const markdown = serializeVisualNodesToBlocks(descriptors, context).join('\n\n').trim();
      assert.deepEqual(context.reasons, []);
      return markdown;
    },
  };
}

test('marks nest with the longest run outermost', () => {
  const strong = marks.strong.create();
  const em = marks.em.create();
  const link = marks.link.create({ href: 'https://example.com' });
  const doc = editor([p([
    schema.text('a ', [strong]), schema.text('b', [strong, em]), schema.text(' c', [strong]),
    schema.text(' then '), schema.text('l ', [link]), schema.text('k', [link, strong]),
  ])]);
  assert.equal(doc.markdown(), '**a *b* c** then [l **k**](https://example.com)');
});

test('formatted text may end a line', () => {
  const doc = editor([p([schema.text('Name', [marks.strong.create()]), nodes.hard_break.create(), 'more'])]);
  assert.equal(doc.markdown(), '**Name**\nmore');
});

test('block toggles turn on and off', () => {
  const doc = editor([p('hello')], 'hello');
  for (const [action, on] of [['h2', '## hello'], ['quote', '> hello'], ['ul', '- hello'], ['ol', '1. hello'], ['codeblock', '```\nhello\n```']]) {
    doc.act(action);
    assert.equal(doc.markdown(), on, action);
    doc.act(action);
    assert.equal(doc.markdown(), 'hello', `${action} off`);
  }
});

test('several blocks become one list, taking in the lists between them', () => {
  const doc = editor([p('a'), ul(li('b'), li('c')), nodes.heading.create({ level: 2 }, schema.text('d')), p('e')], ['a', 'd']);
  doc.act('ol');
  assert.equal(doc.markdown(), '1. a\n2. b\n3. c\n4. d\n\ne');
  doc.act('check');
  assert.equal(doc.markdown(), '- [ ] a\n- [ ] b\n- [ ] c\n- [ ] d\n\ne');
  doc.act('check');
  assert.equal(doc.markdown(), '- a\n- b\n- c\n- d\n\ne');
});

test('Enter continues a checklist unchecked and leaves an empty item', () => {
  const doc = editor([ul(li('done', true))], 'done', { caret: true });
  doc.key('Mod-Enter');
  assert.equal(doc.markdown(), '- [ ] done');
  doc.key('Mod-Enter');
  doc.key('Enter');
  assert.equal(doc.markdown(), '- [x]\n- [ ] done');
});

test('Tab nests an item and Shift-Tab brings it back', () => {
  const doc = editor([ol(li('a'), li('b'))], 'b');
  assert.ok(doc.key('Tab'));
  assert.equal(doc.markdown(), '1. a\n   1. b');
  assert.ok(doc.key('Shift-Tab'));
  assert.equal(doc.markdown(), '1. a\n2. b');
});

test('Backspace at the start of a heading or list item makes a paragraph', () => {
  const heading = editor([nodes.heading.create({ level: 1 }, schema.text('title'))], 'title', { caret: true });
  heading.key('Backspace');
  assert.equal(heading.markdown(), 'title');
  const list = editor([ul(li('a'), li('b'))], 'b', { caret: true });
  list.key('Backspace');
  assert.equal(list.markdown(), '- a\n\nb');
});

test('table commands keep one header row and one alignment per column', () => {
  const doc = editor([table(['a', 'b'], ['1', '2'])], 'b');
  doc.act('table:column-align:right');
  assert.equal(doc.markdown(), '| a | b |\n| --- | ---: |\n| 1 | 2 |');
  doc.act('table:row-above');
  assert.equal(doc.markdown(), '|  |  |\n| --- | ---: |\n| a | b |\n| 1 | 2 |');
  doc.undo();
  doc.select('1');
  doc.act('table:row-below');
  doc.act('table:column-left');
  assert.equal(doc.markdown(), '|  | a | b |\n| --- | --- | ---: |\n|  | 1 | 2 |\n|  |  |  |');
  doc.act('table:delete');
  assert.equal(doc.markdown(), '');
});

test('Tab in the last cell adds a row, and Enter there leaves the table', () => {
  const doc = editor([table(['a'], ['z'])], 'z');
  doc.key('Tab');
  assert.equal(doc.markdown(), '| a |\n| --- |\n| z |\n|  |');
  doc.key('Enter');
  doc.act('h1');
  assert.match(doc.markdown(), /^\| a \|\n\| --- \|\n\| z \|\n\| {2}\|/);
});

test('inserting a table or divider puts the caret in a sensible place', () => {
  const doc = editor([p('x')], 'x');
  doc.act('table:insert:2:2');
  assert.equal(doc.markdown(), 'x\n\n|  |  |\n| --- | --- |\n|  |  |');
  doc.undo();
  doc.act('hr');
  doc.act('h1');
  assert.equal(doc.markdown(), 'x\n\n---');
});

test('selected paragraphs become one code block', () => {
  const doc = editor([p('a'), p('b')], ['a', 'b']);
  doc.act('codeblock');
  assert.equal(doc.markdown(), '```\na\nb\n```');
});

test('an unknown action has no command', () => {
  assert.equal(commands.actionCommand('underline'), null);
  assert.equal(commands.actionCommand('constructor'), null);
});
