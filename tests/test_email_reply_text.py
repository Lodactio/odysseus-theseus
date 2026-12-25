"""The new text of a formatted reply reaches the person and the agent.

Each file in ``tests/fixtures/mail_replies`` is a reply the way one mail
program writes it. Text the sender typed starts with NEW-, text they answered
starts with QUOTED- and text no reader would see starts with HIDDEN-. The mail
reader may fold the quoted text, and must show all of the new text, once and in
the order it was written. An agent gets the new and the quoted text.
"""
import email
import os
import re
from pathlib import Path

import pytest

from src.email_content_sanitizer import html_to_text, sanitize_text_for_model
from src.email_mime import extract_html, extract_text

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://mail.test"
REPLIES = sorted((ROOT / "tests/fixtures/mail_replies").glob("*.eml"))
MARK = re.compile(r"(?:NEW|QUOTED|HIDDEN)-[A-Z]+\b")

# What a person sees with every fold closed, and with every fold open.
RENDER = """async (data) => {
  const { _safeRenderEmailBody } = await import('/static/js/emailLibrary/bodyRender.js');
  const host = document.createElement('div');
  host.innerHTML = _safeRenderEmailBody(data);
  const read = (all) => {
    const walker = document.createTreeWalker(host, NodeFilter.SHOW_TEXT);
    let text = '';
    while (walker.nextNode()) {
      const fold = walker.currentNode.parentElement.closest('details, summary');
      if (!fold || (all && fold.tagName === 'DETAILS')) text += walker.currentNode.data + '\\n';
    }
    return text;
  };
  return {
    html: host.innerHTML,
    shown: read(false),
    all: read(true),
    folds: [...host.querySelectorAll('details')].map(fold => ({
      kind: fold.className, title: fold.querySelector('summary').textContent.trim(), text: fold.textContent,
    })),
  };
}"""


def _message(path):
    return email.message_from_bytes(path.read_bytes())


def _marks(text, *kinds):
    return [mark for mark in MARK.findall(text) if mark.startswith(kinds)]


@pytest.fixture(scope="module")
def page():
    if sync_playwright is None:
        pytest.fail("playwright is required for email reader browser tests. Install requirements-dev.txt")
    with sync_playwright() as playwright:
        launch_kwargs = {"headless": True, "args": ["--disable-dev-shm-usage", "--no-sandbox"]}
        if os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
            launch_kwargs["executable_path"] = os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"]
        browser = playwright.chromium.launch(**launch_kwargs)
        page = browser.new_page()

        def serve(route):
            relative = route.request.url[len(ORIGIN) + 1:].split("?", 1)[0]
            if not relative:
                route.fulfill(body="<html><body></body></html>", content_type="text/html")
            elif (ROOT / relative).is_file():
                route.fulfill(path=str(ROOT / relative))
            else:
                route.fulfill(status=404, body="Not found")

        page.route("**/*", serve)
        page.goto(ORIGIN + "/")
        yield page
        browser.close()


def test_there_are_sample_replies():
    assert len(REPLIES) >= 16


@pytest.mark.parametrize("with_text", [True, False], ids=["text and html", "html only"])
@pytest.mark.parametrize("path", REPLIES, ids=lambda path: path.stem)
def test_the_reader_shows_all_new_text(page, path, with_text):
    message = _message(path)
    html = extract_html(message)
    written = _marks(html, "NEW", "QUOTED")

    out = page.evaluate(RENDER, {"body": extract_text(message) if with_text else "", "body_html": html})

    assert _marks(out["shown"], "NEW") == [mark for mark in written if mark.startswith("NEW")]
    assert _marks(out["all"], "NEW", "QUOTED") == written


@pytest.mark.parametrize("path", REPLIES, ids=lambda path: path.stem)
def test_an_agent_gets_all_text_and_no_hidden_text(path):
    message = _message(path)
    html = extract_html(message)

    for text in (sanitize_text_for_model(extract_text(message)), html_to_text(html, for_model=True)):
        assert _marks(text, "NEW", "QUOTED", "HIDDEN") == _marks(html, "NEW", "QUOTED")


def test_a_cut_message_says_so():
    from mcp_servers import email_server

    limit = email_server.tool_output_share_chars(email_server._READ_BODY_MAX_CHARS)
    whole = "> quoted\n" * 10

    assert email_server._body_for_model(whole) == whole
    cut = email_server._body_for_model("x" * limit + "the answer")
    assert "the answer" not in cut
    assert f"first {limit:,} of {limit + 10:,} characters" in cut


def _render(page, html="", text=""):
    return page.evaluate(RENDER, {"body": text, "body_html": html})


def test_a_quote_is_folded_under_the_name_of_its_sender(page):
    out = _render(page, extract_html(_message(ROOT / "tests/fixtures/mail_replies/apple_mail.eml")))

    assert len(out["folds"]) == 2
    assert out["folds"][0]["title"].startswith("Sam Hill")
    assert out["folds"][1]["title"].startswith("Alex Reed")
    # The line that names the sender is kept with the quote.
    assert "On 14 Apr 2026, at 09:31" not in out["shown"]
    assert "On 14 Apr 2026, at 09:31" in out["all"]


@pytest.mark.parametrize("name", ["outlook_web", "outlook_desktop"])
def test_what_stands_below_an_outlook_header_is_folded(page, name):
    out = _render(page, extract_html(_message(ROOT / f"tests/fixtures/mail_replies/{name}.eml")))

    assert out["folds"][0]["title"].startswith("Sam Hill")
    assert _marks(out["folds"][0]["text"], "QUOTED") == ["QUOTED-ONE", "QUOTED-TWO"]
    assert "From:" not in out["shown"]


CONTACT = ("Event Manager, Harbour Rooms Ltd<br>12 Quay Street, Bristol BS1 4XX, United Kingdom<br>"
           "Phone: +44 20 7946 0000<br>https://rooms.example.com<br>"
           "Registered in England and Wales, company number 00000000<br>VAT number GB 000 0000 00")
PROSE = ("The caterer needs the final number of guests by Friday, and I would like to know whether the projector "
         "is still needed. If it is, please tell me which connector the laptop has, so that the cable is there. ") * 2


@pytest.mark.parametrize("html", [
    f"<div>Hello Sam</div><div>Best regards,<br>Alex Reed<br>{CONTACT}</div>",
    f"<div>Hello Sam</div><div>-- <br>Alex Reed<br>{CONTACT}</div>",
    f'<div>Hello Sam</div><div class="gmail_signature">Alex Reed<br>{CONTACT}</div><div>Below it</div>',
])
def test_a_signature_is_still_folded(page, html):
    out = _render(page, html)

    assert [fold["kind"] for fold in out["folds"]] == ["email-sig-fold"]
    assert "Hello Sam" in out["shown"] and "Phone:" not in out["shown"]
    assert ("Below it" in out["shown"]) == ("Below it" in html)


@pytest.mark.parametrize("opening", [
    "Thanks!<br>", "Thanks Sam,<br>", "Best,<br>Alex<br>", "Sent from my iPhone<br><br>", "Agenda<br>--<br>",
])
def test_text_below_a_closing_line_is_not_a_signature(page, opening):
    out = _render(page, f"<div>Hello Sam<br>{opening}{PROSE}</div>")

    assert out["folds"] == []
    assert out["shown"].count("The caterer needs") == 2


@pytest.mark.parametrize("text, shown", [
    ("On Tue, Apr 14, 2026 at 9:31 AM Sam <sam@example.org> wrote:\n\n> QUOTED-ONE\n\nNEW-ONE", ["NEW-ONE"]),
    ("NEW-ONE\nOn 14 April 2026 I wrote:\nNEW-TWO\n> QUOTED-ONE", ["NEW-ONE", "NEW-TWO"]),
    ("NEW-ONE\n> QUOTED-ONE\nOn reflection this is NEW-TWO that I wrote:", ["NEW-ONE", "NEW-TWO"]),
])
def test_plain_text_replies_lose_no_line(page, text, shown):
    out = _render(page, text=text)

    assert _marks(out["shown"], "NEW") == shown
    assert "".join(out["all"].split()) == "".join(text.replace("> QUOTED", "QUOTED").split())


def test_a_fold_is_never_cut_into_an_attribute(page):
    hostile = "&lt;br&gt;-- &lt;br&gt;" + "x" * 250 + "&lt;img src=x onerror=alert(1)&gt;"
    raw = '<p>Hello</p><a title="<br>-- <br>' + "x" * 250 + '<img src=x onerror=alert(1)>">link</a>'

    assert "<img" not in _render(page, f'<p>Hello</p><a title="{hostile}">link</a>')["html"].replace("&lt;img", "")
    folded = page.evaluate("""async (html) => {
      const { _foldSignature } = await import('/static/js/emailLibrary/signatureFold.js');
      const host = document.createElement('template');
      host.innerHTML = _foldSignature(html, null);
      return [...host.content.querySelectorAll('*')].map(el => el.nodeName);
    }""", raw)
    assert folded == ["P", "A"]


def test_the_cached_signature_folds_a_signature_and_not_a_sentence(page):
    hint = f"Alex Reed of Harbour\n{CONTACT.replace('<br>', chr(10))}"
    signed = _render_hint(page, f"<p>Hello</p><div>Alex Reed of Harbour<br>{CONTACT}</div>", hint)
    named = _render_hint(page, f"<p>Hello</p><p>I spoke with Alex Reed of Harbour today. {PROSE}</p>", hint)

    assert "email-sig-fold" in signed
    assert "email-sig-fold" not in named


def _render_hint(page, html, hint):
    return page.evaluate(RENDER, {"body": "", "body_html": html, "sender_signature": hint})["html"]
