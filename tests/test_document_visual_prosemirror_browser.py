"""The ProseMirror visual editor in the real Documents pane.

Commands and Markdown output are covered without a browser in
tests/visualSurface.test.mjs; this covers what needs one: mounting, typing, the
undo history, pasting, dialogs, and falling back to the classic editor.
"""

import pytest

from tests.test_document_visual_editor import _run_browser

_HELPERS = r"""
  const live = () => page.evaluate(async () => {
    const { visualSurfaceFor } = await import('/static/js/document/ui/richEditor/visualSurface/registry.js');
    return Boolean(visualSurfaceFor(document.getElementById('doc-email-richbody')));
  });
  const waitLive = () => page.waitForFunction(() => document.getElementById('doc-email-richbody')?.classList.contains('ProseMirror'));
  const content = () => page.evaluate(() => window.__state.docs.get(window.__state.activeDocId).content);
  const show = async (id, markdown, language = 'markdown') => {
    await open({ id, title: id, language, current_content: markdown });
    await page.waitForFunction(docId => window.__state.activeDocId === docId, id);
    if (language === 'markdown') await waitLive();
  };
  const paste = data => page.evaluate(items => {
    const clipboardData = new DataTransfer();
    for (const [type, value] of Object.entries(items)) clipboardData.setData(type, value);
    document.getElementById('doc-email-richbody').dispatchEvent(
      new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
  }, data);
  const keys = page.keyboard;
"""


def _run(body: str) -> dict:
    data = _run_browser(_HELPERS + body)
    assert data["pageErrors"] == []
    return data


_CORPUS = (
    "# Title *em*\n\nSee [the **docs**](https://example.com), `code` and **a *b* c**\nsecond line\n\n"
    "> [!NOTE]\n> hi\n\n* * *\n\n- [x] done\n- [ ] open\n\n3. three\n   - nested\n4. four\n\n"
    "```js\na\n\n  b\n```\n\n| a | b |\n|:-:|--:|\n| 1 | 2 |\n\n![pic](/static/icon.png)\n"
)


def test_opening_changes_nothing_and_an_edit_touches_one_block():
    source = _CORPUS.replace("* * *", "---")
    data = _run(r"""
      await boot('pm-open');
      await show('open', __SOURCE__);
      const opened = await content();
      await page.locator('#doc-email-richbody td').last().click();
      await keys.press('End');
      await keys.type('0');
      const edited = await content();
      await keys.press('Control+z');
      await finish({ opened, edited, undone: await content(), live: await live(), buttons: await page.evaluate(() => (
        ['doc-undo-btn', 'doc-redo-btn'].map(id => document.getElementById(id).disabled))) });
    """.replace("__SOURCE__", repr(source)))
    assert data["live"] is True
    assert data["opened"] == source == data["undone"]
    # Only the edited table changes; every other block keeps its exact source.
    before, _, after = source.partition("| a | b |\n|:-:|--:|\n| 1 | 2 |")
    assert data["edited"].startswith(before) and data["edited"].endswith(after)
    assert "| 1 | 20 |" in data["edited"]
    assert data["buttons"] == [True, False]


def test_typing_shortcuts_build_blocks():
    data = _run(r"""
      await boot('pm-typing');
      await show('typing', '');
      await page.locator('#doc-email-richbody').click();
      const placeholder = await page.evaluate(() => getComputedStyle(document.getElementById('doc-email-richbody'), '::before').content);
      await keys.type('## Plan'); await keys.press('Enter');
      await keys.type('Some '); await keys.press('Control+b'); await keys.type('bold'); await keys.press('Control+b'); await keys.press('Enter');
      await keys.type('- one'); await keys.press('Enter'); await keys.press('Tab'); await keys.type('two');
      await keys.press('Enter'); await keys.press('Enter'); await keys.press('Enter');
      await keys.type('``` x'); await keys.press('Enter'); await keys.type('  y'); await keys.press('Shift+Enter');
      await keys.type('/table'); await page.locator('.doc-rich-slash-item').first().waitFor(); await keys.press('Enter');
      await keys.type('A');
      await finish({ placeholder, markdown: await content() });
    """)
    assert "Start writing" in data["placeholder"]
    assert data["markdown"].startswith("## Plan\n\nSome **bold**\n\n- one\n  - two\n\n```\nx\n  y\n```\n\n| A |")


def test_ai_update_and_tab_switch_keep_the_undo_history():
    data = _run(r"""
      await boot('pm-history');
      await show('one', 'First\n\nSecond');
      await caretAtEnd();
      await keys.type(' typed');
      await page.waitForTimeout(100);
      const typed = await content();
      await page.evaluate(async () => {
        const { _showMarkdownVisualEditor } = await import('/static/js/document/ui/richEditor/richBodyWiring.js');
        const doc = window.__state.docs.get('one');
        doc.content = doc.content.replace('First', 'Rewritten');
        _showMarkdownVisualEditor(doc);
      });
      const updated = await page.locator('#doc-email-richbody').innerText();
      await show('two', 'Other');
      await page.evaluate(() => window.__doc.loadDocument('one'));
      await page.waitForFunction(() => window.__state.activeDocId === 'one');
      await waitLive();
      await page.locator('#doc-undo-btn').click();
      const undoneUpdate = await content();
      await page.locator('#doc-undo-btn').click();
      const undoneTyping = await content();
      await page.locator('#doc-redo-btn').click();
      await finish({ typed, updated, undoneUpdate, undoneTyping, redone: await content() });
    """)
    assert data["typed"] == "First\n\nSecond typed"
    assert "Rewritten" in data["updated"]
    assert data["undoneUpdate"] == "First\n\nSecond typed"
    assert data["undoneTyping"] == "First\n\nSecond"
    assert data["redone"] == "First\n\nSecond typed"


def test_paste_becomes_markdown_blocks_and_links():
    html = (
        "<h2>T</h2><p>a <b>b</b> <u>c</u></p><ul><li><p>i</p><ul><li>j</li></ul></li></ul>"
        "<table><tr><td><p>1</p><p>2</p></td><td>3</td></tr></table><script>alert(1)</script>"
    )
    data = _run(r"""
      await boot('pm-paste');
      await show('html', '');
      await page.locator('#doc-email-richbody').click();
      await paste({ 'text/html': __HTML__ });
      const html = await content();
      await show('text', 'x');
      await caretAtEnd();
      await paste({ 'text/plain': ' one\ntwo' });
      const text = await content();
      await show('link', 'read this');
      await page.locator('#doc-email-richbody p').dblclick({ position: { x: 45, y: 8 } });
      await paste({ 'text/plain': 'https://example.com/a' });
      await finish({ html, text, link: await content() });
    """.replace("__HTML__", repr(html)))
    assert data["html"] == "## T\n\na **b** c\n\n- i\n  - j\n\n| 1 2 | 3 |\n| --- | --- |"
    assert data["text"].rstrip() == "x one\n\ntwo"
    assert data["link"] == "read [this](https://example.com/a)"


def test_link_dialog_checkbox_alert_and_replace():
    data = _run(r"""
      await boot('pm-dialogs');
      await show('link', 'go here');
      await page.locator('#doc-email-richbody p').dblclick({ position: { x: 32, y: 8 } });
      await keys.press('Control+k');
      await page.locator('#doc-link-url').fill('https://example.com');
      await page.locator('#doc-link-ok').click();
      await page.waitForFunction(() => document.querySelector('#doc-email-richbody a'));
      const linked = await content();
      await show('box', '- [ ] a\n- [ ] b');
      const item = await page.locator('#doc-email-richbody li').last().boundingBox();
      await page.mouse.click(item.x - 14, item.y + 10);
      const checked = await content();
      await show('find', '# Beta\n\nbeta **be**ta');
      await page.locator('#doc-email-richbody').click();
      await keys.press('Control+h');
      await page.locator('#doc-find-input').fill('beta');
      await page.locator('#doc-replace-input').fill('gamma');
      await page.locator('#doc-replace-all').click();
      const replaced = await content();
      await page.locator('#doc-undo-btn').click();
      await finish({ linked, checked, replaced, undone: await content() });
    """)
    assert data["linked"] == "go [here](https://example.com)"
    assert data["checked"] == "- [ ] a\n- [x] b"
    assert data["replaced"] == "# gamma\n\ngamma **gamma**"
    assert data["undone"] == "# Beta\n\nbeta **be**ta"


@pytest.mark.parametrize("settings", ['{"visualEngine":"classic"}', '{"modernMaxChars":3}'])
def test_classic_engine_by_setting_or_size(settings):
    data = _run(r"""
      await boot('pm-classic');
      await page.evaluate(async raw => {
        const { writeEditorSettings } = await import('/static/js/shared/platform/editorSettingsStore.js');
        writeEditorSettings(JSON.parse(raw));
      }, '__SETTINGS__');
      await open({ id: 'classic', title: 'Classic', language: 'markdown', current_content: 'Plain text' });
      await page.waitForSelector('#doc-email-richbody.markdown-visual-mode p');
      await page.waitForTimeout(150);
      const classic = await live();
      await caretAtEnd();
      await keys.type('!');
      const typed = await content();
      await page.evaluate(async () => {
        const { resetEditorSettings } = await import('/static/js/shared/platform/editorSettingsStore.js');
        resetEditorSettings();
      });
      await waitLive();
      await caretAtEnd();
      await keys.type('?');
      await finish({ classic, typed, switched: await content() });
    """.replace("__SETTINGS__", settings))
    assert data["classic"] is False
    assert data["typed"] == "Plain text!"
    assert data["switched"] == "Plain text!?"


def test_a_rich_text_document_after_a_markdown_one_stays_editable():
    data = _run(r"""
      await boot('pm-release');
      await show('md', 'Markdown');
      await show('rt', '<p>Rich</p>', 'richtext');
      const editable = await page.evaluate(() => document.getElementById('doc-email-richbody').isContentEditable);
      await caretAtEnd();
      await keys.type(' text');
      await finish({ editable, live: await live(), rich: await content() });
    """)
    assert data["editable"] is True
    assert data["live"] is False
    assert data["rich"] == "<p>Rich text</p>"


def test_typing_while_the_editor_loads_loses_nothing():
    data = _run(r"""
      await boot('pm-late');
      let release;
      const held = new Promise(resolve => { release = resolve; });
      await page.route('**/static/lib/prosemirror/**', async route => { await held; await route.fallback(); });
      await open({ id: 'late', title: 'late', language: 'markdown', current_content: 'Original' });
      await caretAtEnd();
      await keys.type(' ');
      release();
      await page.waitForTimeout(400);
      const whileSpace = await live();
      await keys.type('A');
      await waitLive();
      await keys.type(' B');
      await finish({ whileSpace, text: await content(), live: await live() });
    """)
    assert data["whileSpace"] is False
    assert data["text"] == "Original A B"
    assert data["live"] is True


def test_leaving_the_document_body_finishes_a_postponed_editor():
    data = _run(r"""
      await boot('pm-late-blur');
      let release;
      const held = new Promise(resolve => { release = resolve; });
      await page.route('**/static/lib/prosemirror/**', async route => { await held; await route.fallback(); });
      await open({ id: 'late', title: 'late', language: 'markdown', current_content: 'Original' });
      await caretAtEnd();
      await keys.press('Enter');
      release();
      await page.waitForTimeout(400);
      const whileEmpty = await live();
      await page.evaluate(() => document.getElementById('doc-email-richbody').blur());
      await waitLive();
      await finish({ whileEmpty, text: await content() });
    """)
    assert data["whileEmpty"] is False
    assert data["text"] == "Original"
