"""The CodeMirror bridge keeps a textarea and the shipped editor bundle in lockstep."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_codemirror_bridge_mirrors_the_textarea_both_ways():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    script = r"""
const assert=require('node:assert/strict');
let chromium;try{({chromium}=require('playwright'));}catch(e){if(e.code==='MODULE_NOT_FOUND')process.exit(77);throw e;}
(async()=>{
 const browser=await chromium.launch({headless:true});
 try{
  const page=await browser.newPage();
  await page.goto(process.env.ODYSSEUS_TEST_STATIC_ORIGIN+'/static/js/storage.js');
  await page.setContent('<div style="position:relative;height:300px"><textarea id="ta"></textarea></div>');
  await page.evaluate(async()=>{
   const {loadCodeMirror}=await import('/static/js/shared/platform/editorBundles.js');
   const {attachCodeMirrorToTextarea}=await import('/static/js/shared/ui/codeMirrorTextarea.js');
   window.ta=document.getElementById('ta');
   ta.value='first document';
   window.key='a';window.suspend=false;window.inputs=0;window.keys=[];
   ta.addEventListener('input',()=>window.inputs++);
   ta.addEventListener('keydown',event=>{window.keys.push(event.key);if(event.key==='F9')event.preventDefault();});
   window.bridge=attachCodeMirrorToTextarea(ta,await loadCodeMirror(),{getKey:()=>window.key,isSuspended:()=>window.suspend});
  });
  const settle=()=>page.evaluate(()=>new Promise(done=>setTimeout(done,0)));
  const read=()=>page.evaluate(()=>({ta:ta.value,cm:bridge.view.state.doc.toString(),sel:[ta.selectionStart,ta.selectionEnd],undo:bridge.canUndo(),focused:bridge.hasFocus()}));

  // Focusing the textarea types into the editor, and typing reaches the textarea.
  await page.evaluate(()=>{ta.focus();ta.setSelectionRange(5,5);});
  await settle();
  await page.keyboard.type('X');
  let state=await read();
  assert.equal(state.ta,'firstX document');assert.equal(state.cm,state.ta);
  assert.deepEqual(state.sel,[6,6]);assert(state.focused);
  assert.equal(await page.evaluate(()=>window.inputs),1);
  assert.deepEqual(await page.evaluate(()=>window.keys),['X']);

  // A programmatic rewrite is one undo step and keeps the caret in place.
  await page.evaluate(()=>{ta.value=ta.value.replace('document','text');});
  state=await read();
  assert.equal(state.cm,'firstX text');assert.deepEqual(state.sel,[6,6]);
  await page.keyboard.press('Control+z');
  assert.equal((await read()).ta,'firstX document');

  // Another document has its own history; coming back finds the first one's.
  await page.evaluate(()=>{window.key='b';ta.value='second';});
  state=await read();
  assert.equal(state.cm,'second');assert.equal(state.undo,false);
  await page.evaluate(()=>{window.key='a';ta.value='firstX document';});
  assert.equal((await read()).undo,true);

  // Suspended, the plain textarea is back; edits made there survive the resume.
  await page.evaluate(()=>{window.suspend=true;bridge.refresh();ta.value='plain edit';});
  assert.equal(await page.evaluate(()=>bridge.host.hidden&&!ta.classList.contains('cmx-bridged')),true);
  await page.evaluate(()=>{window.suspend=false;bridge.refresh();});
  assert.equal((await read()).cm,'plain edit');

  // blur() on the textarea drops focus from the editor (phone keyboards).
  await page.evaluate(()=>{ta.focus();});await settle();
  assert((await read()).focused);
  await page.evaluate(()=>ta.blur());
  assert.equal((await read()).focused,false);

  // Destroying the bridge hands back an ordinary textarea with the text.
  assert.deepEqual(await page.evaluate(()=>{bridge.destroy();return [ta.value,Object.hasOwn(ta,'value'),document.querySelectorAll('.cmx-host').length];}),['plain edit',false,0]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    result = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
    if result.returncode == 77:
        pytest.skip("playwright not installed")
    assert result.returncode == 0, result.stdout + result.stderr
