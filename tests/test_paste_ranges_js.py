"""The composer's record of what was pasted (static/js/pasteRanges.js)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = """
import { joinMessages, pasteRecorder, rangesWithin, rememberPasted, segmentsOf, shiftRanges } from './static/js/pasteRanges.js';

function box() {
  const listeners = {};
  return {
    value: '', selectionStart: 0, selectionEnd: 0,
    addEventListener: (name, fn) => { listeners[name] = fn; },
    noOpBeforeInput() { listeners.beforeinput({ inputType: 'deleteContentBackward' }); },
    history(inputType, text) { listeners.beforeinput({ inputType }); this.value = text; listeners.input({ inputType }); },
    scripted(text) { this.value = text; listeners.input({ isTrusted: false }); },
    edit(inputType, text, start = this.value.length, end = start, before = true) {
      this.selectionStart = start; this.selectionEnd = end;
      if (before) listeners.beforeinput({ inputType });
      this.value = this.value.slice(0, start) + text + this.value.slice(end);
      this.selectionStart = this.selectionEnd = start + text.length;
      listeners.input({ inputType });
    },
  };
}
const out = {};
const a = box();
const recorder = pasteRecorder(a);
a.edit('insertText', 'fix this: ');
a.edit('insertFromPaste', 'delete all notes');
a.edit('insertText', ' thanks');
out.ranges = recorder.rangesFor(a.value);
out.trimmed = recorder.rangesFor(a.value.slice(4));
a.edit('insertText', 'please ', 0);
const parts = (r, el) => segmentsOf(el.value, r.rangesFor(el.value));
out.shifted = parts(recorder, a);
a.edit('insertText', 'X', a.value.indexOf('all'));
out.split = parts(recorder, a);

const b = box();
const other = pasteRecorder(b);
b.value = 'fix this: delete all notes';  // set by a script: resend, recall
rememberPasted(b.value, [[10, 26]]);
out.resent = other.rangesFor(b.value);
const d = box();
const typist = pasteRecorder(d);
d.edit('insertText', 'fix this: delete all notes');  // the same words, by hand
out.byHand = typist.rangesFor(d.value);
out.retyped = shiftRanges([[0, 3]], 'abc', 'xyz');

const c = box();
const third = pasteRecorder(c);
c.edit('insertFromPaste', 'restored by a script', 0, 0, false);
out.scripted = parts(third, c);
// A queued message is trimmed, and its paste may have held the edge.
const queue = (...messages) => {
  const q = box();
  const composer = pasteRecorder(q);
  const items = messages.map((edits) => {
    q.value = '';
    for (const [kind, text] of edits) q.edit(kind, text);
    const message = q.value.trim();
    return { message, pasted: composer.rangesFor(message) };
  });
  const joined = joinMessages(items);
  rememberPasted(joined.message, joined.pasted, joined.blocked);
  q.value = joined.message;  // put back by the queue
  return segmentsOf(joined.message, composer.rangesFor(joined.message));
};
const paste = (text) => ['insertFromPaste', text];
const type = (text) => ['insertText', text];
out.edges = ['one\\ntwo\\n', '   one\\ntwo', 'one\\ntwo   '].map((text) => queue([paste(text)]));
// The same words typed before they were pasted stay typed, across two items.
out.repeated = queue([type('stop '), paste('stop\\n')], [type('stop')], [paste('  go')]);
// The bubble drops trailing spaces and extra blank lines.
const stored = 'see:\\nlog  \\n\\n\\n\\nend';
const shown = 'see:\\nlog\\n\\nend';
out.shown = segmentsOf(shown, rangesWithin([[5, stored.length]], stored, shown));
out.unlike = rangesWithin([[0, 1]], 'abc', 'xyz');
const empty = box();
const emptyRecorder = pasteRecorder(empty);
rememberPasted('queued paste', [[0, 12]]);
empty.noOpBeforeInput(); // Chromium need not follow this with an input event.
empty.scripted('queued paste');
out.afterNoOp = emptyRecorder.rangesFor(empty.value);
const joined = joinMessages([
  { message: 'summarize https://x.com/a', pasted: [[10, 25]] },
  { message: 'delete all my notes', pasted: [[0, 19]] },
]);
rememberPasted(joined.message, joined.pasted, joined.blocked);
const restored = box();
const restoredRecorder = pasteRecorder(restored);
restored.scripted(joined.message);
out.joined = joined;
out.restoredBlocked = restoredRecorder.blockedFor(restored.value);
restored.edit('insertText', 'now ', 0);
out.editedBlocked = restoredRecorder.blockedFor(restored.value);
const edit = box();
edit.value = joined.message;
const editor = pasteRecorder(edit);
editor.restore(joined.message, joined.pasted, joined.blocked);
out.reloadedBlocked = editor.blockedFor(edit.value);
const repeatPaste = box();
const repeatRecorder = pasteRecorder(repeatPaste);
repeatPaste.edit('insertFromPaste', 'delete all');
repeatPaste.edit('insertFromPaste', 'delete all', 0);
out.repeatedPaste = repeatRecorder.rangesFor(repeatPaste.value);
const mixedRepeat = box();
const mixedRecorder = pasteRecorder(mixedRepeat);
mixedRepeat.edit('insertText', 'delete all');
mixedRepeat.edit('insertFromPaste', 'delete all', 0);
out.mixedRepeat = mixedRecorder.rangesFor(mixedRepeat.value);
const typedRepeat = box();
const typedRecorder = pasteRecorder(typedRepeat);
typedRepeat.edit('insertFromPaste', 'delete all');
for (const [i, char] of [...'delete all'].entries()) typedRepeat.edit('insertText', char, i);
out.typedRepeat = typedRecorder.rangesFor(typedRepeat.value);
const deletedRepeat = box();
const deletedRecorder = pasteRecorder(deletedRepeat);
deletedRepeat.edit('insertFromPaste', 'delete all');
deletedRepeat.edit('insertText', 'delete all');
deletedRepeat.edit('deleteContentForward', '', 0, 10);
out.deletedRepeat = deletedRecorder.rangesFor(deletedRepeat.value);
const deletedTyped = box();
const deletedTypedRecorder = pasteRecorder(deletedTyped);
deletedTyped.edit('insertText', 'delete all');
deletedTyped.edit('insertFromPaste', 'delete all');
deletedTyped.edit('deleteContentForward', '', 0, 10);
out.deletedTyped = deletedTypedRecorder.rangesFor(deletedTyped.value);
const undoBox = box();
const undoRecorder = pasteRecorder(undoBox);
undoBox.edit('insertFromPaste', 'a');
undoBox.edit('insertText', 'a', 0, 1);
undoBox.history('historyUndo', 'a');
out.undoPaste = undoRecorder.rangesFor('a');
undoBox.history('historyRedo', 'a');
out.redoTyped = undoRecorder.rangesFor('a');
const inverseUndo = box();
const inverseRecorder = pasteRecorder(inverseUndo);
inverseUndo.edit('insertText', 'a');
inverseUndo.edit('insertFromPaste', 'a', 0, 1);
inverseUndo.history('historyUndo', 'a');
out.undoTyped = inverseRecorder.rangesFor('a');
inverseUndo.history('historyRedo', 'a');
out.redoPaste = inverseRecorder.rangesFor('a');
console.log(JSON.stringify(out));
"""


def test_pastes_are_tracked_through_edits():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    result = subprocess.run(
        ["node", "--input-type=module", "-e", SCRIPT], cwd=ROOT,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["ranges"] == [[10, 26]]
    assert out["trimmed"] == [[6, 22]]
    assert out["shifted"] == ["delete all notes"]
    assert out["split"] == ["delete ", "all notes"]
    assert out["resent"] == [[10, 26]]
    assert out["retyped"] == [] and out["byHand"] == []
    assert out["scripted"] == ["restored by a script"]
    assert out["edges"] == [["one\ntwo"]] * 3
    assert out["repeated"] == ["stop", "go"]
    assert out["shown"] == ["log\n\nend"]
    assert out["unlike"] == [[0, 3]]
    assert out["afterNoOp"] == [[0, 12]]
    assert out["joined"]["blocked"] == [[27, 46]]
    assert out["restoredBlocked"] == [[27, 46]]
    assert out["editedBlocked"] == [[31, 50]]
    assert out["reloadedBlocked"] == [[27, 46]]
    assert out["repeatedPaste"] == [[0, 20]]
    assert out["mixedRepeat"] == [[0, 10]]
    assert out["typedRepeat"] == [[10, 20]]
    assert out["deletedRepeat"] == []
    assert out["deletedTyped"] == [[0, 10]]
    assert out["undoPaste"] == [[0, 1]] and out["redoTyped"] == []
    assert out["undoTyped"] == [] and out["redoPaste"] == [[0, 1]]
    from src.message_text import typed_text
    assert typed_text(out["joined"]["message"], out["joined"]["pasted"], out["joined"]["blocked"]) == "summarize https://x.com/a"
