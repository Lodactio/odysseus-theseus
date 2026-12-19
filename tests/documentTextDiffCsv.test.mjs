// tests/documentTextDiffCsv.test.mjs
/**
 * Behaviour of the jsdiff-backed document diff (domain/textDiff.js, diff
 * review word highlights) and the Papa Parse-backed CSV document model
 * (domain/csvDocument.js), run against the vendored library builds.
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import './helpers/vendoredBrowserLibs.mjs';
import { diffTextLines, diffLineWords } from '../frontend/src/features/documents/domain/textDiff.js';
import { applyCsvRowEdits, csvTableRecords, parseCsvDocument } from '../frontend/src/features/documents/domain/csvDocument.js';
import { _computeLineDiff, _wordPiecesForChanges } from '../frontend/src/features/documents/ui/diffViewer.js';

const jsdiff = globalThis.Diff;
const papa = globalThis.Papa;

function counts(entries) {
  const out = { equal: 0, insert: 0, delete: 0 };
  for (const entry of entries) out[entry.type] += 1;
  return out;
}

function edit(text, change) {
  const model = parseCsvDocument(text, { papa });
  const rows = csvTableRecords(model).map(record => record.fields.slice());
  change(rows);
  return applyCsvRowEdits(model, rows, { papa });
}

test('a line inserted near the top is one insertion, not a shift of every later line', () => {
  const before = Array.from({ length: 50 }, (_, i) => `line ${i}`).join('\n');
  const after = `new first line\n${before}`;
  assert.deepEqual(counts(diffTextLines(before, after, { jsdiff })), { equal: 50, insert: 1, delete: 0 });
});

test('a diff over its budget returns null instead of blocking', () => {
  assert.equal(diffTextLines('a\nb\nc', 'x\ny\nz', { jsdiff, maxEditLength: 1 }), null);
  assert.equal(diffTextLines('a\nb', 'a\nb', { jsdiff, timeout: 0 })?.length, 2);
});

test('the diff refuses to run without the library rather than guessing', () => {
  assert.throws(() => diffTextLines('a', 'b'), /jsdiff/);
});

test('word pieces reproduce each side of a changed line exactly', () => {
  const oldLine = 'The quick brown fox  jumps';
  const newLine = 'The quick red fox  leaps';
  const pieces = diffLineWords(oldLine, newLine, { jsdiff });
  assert.equal(pieces.filter(p => p.type !== 'insert').map(p => p.text).join(''), oldLine);
  assert.equal(pieces.filter(p => p.type !== 'delete').map(p => p.text).join(''), newLine);
  assert.deepEqual(pieces.filter(p => p.type === 'delete').map(p => p.text), ['brown', 'jumps']);
  assert.deepEqual(pieces.filter(p => p.type === 'insert').map(p => p.text), ['red', 'leaps']);
});

test('diff review marks only the changed words of a replaced line', () => {
  const entries = _computeLineDiff('keep\nprice is 10 dollars\nend', 'keep\nprice is 12 dollars\nend');
  const pieces = _wordPiecesForChanges(entries);
  const delIndex = entries.findIndex(e => e.type === 'delete');
  const insIndex = entries.findIndex(e => e.type === 'insert');
  assert.deepEqual(pieces.get(delIndex).filter(p => p.type === 'delete').map(p => p.text), ['10']);
  assert.deepEqual(pieces.get(insIndex).filter(p => p.type === 'insert').map(p => p.text), ['12']);
});

test('diff review keeps whole-line highlighting for unrelated lines and over-budget diffs', () => {
  const unrelated = _computeLineDiff('alpha beta', 'gamma delta');
  assert.equal(_wordPiecesForChanges(unrelated).size, 0);
  const overBudget = _computeLineDiff('a b c\nd', 'a b x\ne', { maxEditLength: 1 });
  assert.equal(overBudget.overBudget, true);
  assert.equal(_wordPiecesForChanges(overBudget).size, 0);
});

test('editing one CSV cell leaves CRLF newlines, blank lines and other quoting untouched', () => {
  const text = 'name,"note"\r\n\r\n"Ada","said ""hi"""\r\nBob,plain\r\n';
  const out = edit(text, rows => { rows[2][1] = 'changed'; });
  assert.equal(out, 'name,"note"\r\n\r\n"Ada","said ""hi"""\r\nBob,changed\r\n');
});

test('an edited field that was quoted stays quoted; a new value that needs quotes gets them', () => {
  const text = 'a,"b"\n1,2\n';
  assert.equal(edit(text, rows => { rows[0][1] = 'c'; }), 'a,"c"\n1,2\n');
  assert.equal(edit(text, rows => { rows[1][0] = 'x, y'; }), 'a,"b"\n"x, y",2\n');
});

test('semicolon and tab delimiters are detected and kept when writing back', () => {
  const semi = parseCsvDocument('a;b;c\n1;2;3\n\n4;5;6', { papa });
  assert.equal(semi.delimiter, ';');
  assert.deepEqual(csvTableRecords(semi).map(r => r.fields), [['a', 'b', 'c'], ['1', '2', '3'], ['4', '5', '6']]);
  assert.equal(edit('a\tb\n1\t2', rows => { rows[1][1] = 'x;y'; }), 'a\tb\n1\tx;y');
});

test('table padding on short rows is not written back, and appended rows follow the newline style', () => {
  const text = 'a,b,c\r\n1\r\n';
  const model = parseCsvDocument(text, { papa });
  const rows = [['a', 'b', 'c'], ['1', '', ''], ['n1', 'n2', 'n3']];
  assert.equal(applyCsvRowEdits(model, rows, { papa }), 'a,b,c\r\n1\r\nn1,n2,n3\r\n');
  assert.equal(applyCsvRowEdits(model, rows.slice(0, 2), { papa }), text);
});

test('clearing the only cell of a row keeps it a row instead of turning it into a blank line', () => {
  const out = edit('h\nv\n', rows => { rows[1][0] = ''; });
  assert.equal(out, 'h\n""\n');
  assert.equal(csvTableRecords(parseCsvDocument(out, { papa })).length, 2);
});

test('source the spans cannot be mapped onto still round-trips its delimiter and blank lines', () => {
  // A space after the closing quote is not plain CSV encoding.
  const text = '"a" ;b\n\n1;2';
  const model = parseCsvDocument(text, { papa });
  assert.equal(model.exact, false);
  const rows = csvTableRecords(model).map(r => r.fields.slice());
  rows[1][1] = '3';
  const out = applyCsvRowEdits(model, rows, { papa });
  assert.equal(out, 'a;b\n\n1;3');
});
