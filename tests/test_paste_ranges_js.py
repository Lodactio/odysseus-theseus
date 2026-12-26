"""The composer's record of what was pasted (static/js/pasteRanges.js)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = """
import { pasteRecorder, rememberPasted, shiftRanges } from './static/js/pasteRanges.js';

function box() {
  const listeners = {};
  return {
    value: '', selectionStart: 0, selectionEnd: 0,
    addEventListener: (name, fn) => { listeners[name] = fn; },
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
out.shifted = recorder.segments();
a.edit('insertText', 'X', a.value.indexOf('all'));
out.split = recorder.segments();

const b = box();
const other = pasteRecorder(b);
b.value = 'fix this: delete all notes';  // set by a script: resend, recall
rememberPasted(b.value, ['delete all notes']);
out.resent = other.rangesFor(b.value);
const d = box();
const typist = pasteRecorder(d);
d.edit('insertText', 'fix this: delete all notes');  // the same words, by hand
out.byHand = typist.rangesFor(d.value);
out.retyped = shiftRanges([[0, 3]], 'abc', 'xyz');

const c = box();
const third = pasteRecorder(c);
c.edit('insertFromPaste', 'restored by a script', 0, 0, false);
out.scripted = third.segments();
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
