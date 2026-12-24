import test from 'node:test';
import assert from 'node:assert/strict';
import { minimalTextChange } from '../frontend/src/shared/domain/textChange.js';
import { findTextMatches, replaceAllMatches, isWholeWord } from '../frontend/src/shared/domain/textSearch.js';
import { allowsHighlighting, findOptionsFrom, normalizeEditorSettings, usesModernEditor, usesModernVisualEditor, EDITOR_SETTING_DEFAULTS } from '../frontend/src/shared/domain/editorSettings.js';

const apply = (text, change) => (change ? text.slice(0, change.from) + change.insert + text.slice(change.to) : text);

test('minimalTextChange replaces only the part that differs', () => {
  assert.equal(minimalTextChange('same', 'same'), null);
  assert.deepEqual(minimalTextChange('one two three', 'one 2 three'), { from: 4, to: 7, insert: '2' });
  assert.deepEqual(minimalTextChange('aaa', 'aaaa'), { from: 3, to: 3, insert: 'a' });
  assert.deepEqual(minimalTextChange(null, 'x'), { from: 0, to: 0, insert: 'x' });
});

test('minimalTextChange rebuilds the target and never splits an emoji', () => {
  // The two faces share a high surrogate; the two flags share a low one.
  const samples = ['a😀b', 'a😁b', 'a😀😀b', '', '😀', 'ab', 'a\u{1F600}', 'a\u{1FA00}', 'line\nline\n', 'line\n'];
  const whole = text => !/[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/.test(text);
  for (const before of samples) {
    for (const after of samples) {
      const change = minimalTextChange(before, after);
      assert.equal(apply(before, change), after);
      if (change) {
        assert.ok(whole(change.insert), JSON.stringify([before, after, change]));
        assert.ok(whole(before.slice(change.from, change.to)), JSON.stringify([before, after, change]));
      }
    }
  }
});

test('find options: match case, whole word and regular expression', () => {
  const text = 'Mark marks MARK remark';
  assert.equal(findTextMatches(text, 'mark').matches.length, 4);
  assert.deepEqual(findTextMatches(text, 'mark', { caseSensitive: true }).matches, [[5, 9], [18, 22]]);
  assert.deepEqual(findTextMatches(text, 'mark', { wholeWord: true }).matches, [[0, 4], [11, 15]]);
  assert.deepEqual(findTextMatches('a1 b22', '[a-z]\\d+', { regexp: true }).matches, [[0, 2], [3, 6]]);
  assert.deepEqual(findTextMatches('x\ny', '^', { regexp: true }).matches, []);
  const broken = findTextMatches(text, '(', { regexp: true });
  assert.deepEqual(broken.matches, []);
  assert.ok(broken.error);
});

test('case-insensitive offsets stay on the original text when folding changes its length', () => {
  const text = 'İstanbul x';
  const [[start, end]] = findTextMatches(text, 'x').matches;
  assert.equal(text.slice(start, end), 'x');
  assert.equal(isWholeWord('año', 0, 1), false);
});

test('replace all expands groups only in regular expression mode', () => {
  assert.deepEqual(replaceAllMatches('a-b c-d', '(\\w)-(\\w)', '$2/$1 $$', { regexp: true }), { text: 'b/a $ d/c $', count: 2, error: null });
  assert.equal(replaceAllMatches('price', 'price', '$1 $&').text, '$1 $&');
  assert.equal(replaceAllMatches('ab', '(?<first>a)', '$<first>$10', { regexp: true }).text, 'aa0b');
});

test('editor settings are normalized and their limits stay settings', () => {
  assert.deepEqual(normalizeEditorSettings(null), { ...EDITOR_SETTING_DEFAULTS });
  const settings = normalizeEditorSettings({ engine: 'nope', highlightMaxChars: '-5', modernMaxChars: '1200.4', lineNumbers: false, extra: 1 });
  assert.equal(settings.engine, 'codemirror');
  assert.equal(settings.highlightMaxChars, 0);
  assert.equal(settings.modernMaxChars, 1200);
  assert.equal(settings.lineNumbers, false);
  assert.equal('extra' in settings, false);
  assert.equal(usesModernEditor({ modernMaxChars: 10 }, 11), false);
  assert.equal(usesModernEditor({ modernMaxChars: 0 }, 1e9), true);
  assert.equal(usesModernEditor({ engine: 'classic' }, 1), false);
  assert.equal(allowsHighlighting({ highlightMaxChars: 10 }, 11), false);
  assert.deepEqual(findOptionsFrom({ findRegexp: true }), { caseSensitive: false, wholeWord: false, regexp: true });
});

test('the visual engine is its own setting and shares the size limit', () => {
  assert.equal(normalizeEditorSettings({ visualEngine: 'nope' }).visualEngine, 'prosemirror');
  assert.equal(usesModernVisualEditor({ engine: 'classic' }, 10), true);
  assert.equal(usesModernVisualEditor({ visualEngine: 'classic' }, 10), false);
  assert.equal(usesModernEditor({ visualEngine: 'classic' }, 10), true);
  assert.equal(usesModernVisualEditor({ modernMaxChars: 5 }, 6), false);
  assert.equal(usesModernVisualEditor({ modernMaxChars: 0 }, 6), true);
});
