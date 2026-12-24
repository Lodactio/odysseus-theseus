import test from 'node:test';
import assert from 'node:assert/strict';
import {
  DEFAULT_PASTE_TO_DOCUMENT_CHARS,
  normalizePastedText,
  pastedTextName,
  pasteLimit,
  shouldAttachPastedText,
} from '../frontend/src/features/composer/index.js';

test('only text longer than the limit is attached, and 0 turns it off', () => {
  assert.equal(shouldAttachPastedText({ text: 'x'.repeat(10), limit: 10 }), false);
  assert.equal(shouldAttachPastedText({ text: 'x'.repeat(11), limit: 10 }), true);
  assert.equal(shouldAttachPastedText({ text: 'x'.repeat(11), limit: 0 }), false);
  assert.equal(shouldAttachPastedText({ text: ' '.repeat(11), limit: 10 }), false);
});

test('a paste into a slash command stays in the message', () => {
  const text = 'x'.repeat(11);
  assert.equal(shouldAttachPastedText({ text, limit: 10, draft: ' /note ' }), false);
  assert.equal(shouldAttachPastedText({ text, limit: 10, draft: 'and/or ' }), true);
});

test('an unread or unusable setting falls back to the default', () => {
  for (const value of [undefined, null, '', 'soon', -1]) {
    assert.equal(pasteLimit(value), DEFAULT_PASTE_TO_DOCUMENT_CHARS);
  }
  assert.equal(pasteLimit(0), 0);
  assert.equal(pasteLimit(800), 800);
});

test('names stay unique among the files already attached', () => {
  assert.equal(pastedTextName([]), 'pasted-text.txt');
  assert.equal(pastedTextName(['pasted-text.txt', 'a.png']), 'pasted-text-2.txt');
  assert.equal(pastedTextName(['pasted-text.txt', 'pasted-text-2.txt']), 'pasted-text-3.txt');
});

test('line endings match what a textarea would hold', () => {
  assert.equal(normalizePastedText('a\r\nb\rc\n'), 'a\nb\nc\n');
});
