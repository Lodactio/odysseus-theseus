"""The Email window keeps a message in the list until the server confirms that
it was archived, deleted or marked done (#167).

Runs the real email library in Chromium against a mail API whose answers each
test chooses.
"""
import json
import os
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://mail.test"
REFUSED = {"success": False, "error": "The mail server did not move the message"}


def row(uid):
    return {"uid": uid, "folder": "INBOX", "message_id": f"<{uid}@x>", "subject": f"Message {uid}",
            "from_name": "Ann", "from_address": "ann@example.com", "date": f"2026-12-24T0{uid}:00:00+00:00",
            "date_epoch": 1798070400 + int(uid) * 3600, "is_read": True, "is_answered": False,
            "is_flagged": False, "tags": []}


@pytest.fixture
def library():
    """The open Email window with messages 4 to 1. ``answers`` maps the start
    of an API path to its answer, or to a function of the path."""
    if sync_playwright is None:
        pytest.fail("playwright is required for email browser tests. Install requirements-dev.txt")
    with sync_playwright() as playwright:
        launch_kwargs = {"headless": True, "args": ["--disable-dev-shm-usage", "--no-sandbox"]}
        if os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
            launch_kwargs["executable_path"] = os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"]
        browser = playwright.chromium.launch(**launch_kwargs)
        page = browser.new_page()
        listing = {"emails": [row(uid) for uid in "4321"], "total": 4}
        page.answers = {"list": listing}

        def serve(route):
            url = route.request.url
            path = url[len(ORIGIN) + 1:].split("?", 1)[0]
            if not url.startswith(ORIGIN + "/"):
                route.abort()
            elif not path:
                route.fulfill(body="<html><body><div id=toast></div></body></html>", content_type="text/html")
            elif path.startswith("api/"):
                call = path.removeprefix("api/email/")
                answer = next((a for start, a in page.answers.items() if call.startswith(start)), {})
                answer = answer(call) if callable(answer) else answer
                route.fulfill(body=json.dumps(answer), content_type="application/json")
            elif path.endswith("emailLibrary/unsubscribe.js"):
                source = (ROOT / path).read_text(encoding="utf-8")
                route.fulfill(body=source + "\nexport { _runUnsubscribeCleanup };", content_type="text/javascript")
            elif (ROOT / path).is_file():
                route.fulfill(path=str(ROOT / path))
            else:
                route.fulfill(status=404, body="Not found")

        page.route("**/*", serve)
        page.goto(ORIGIN + "/")
        page.evaluate("import('/static/js/emailLibrary.js').then(m => { m.openEmailLibrary({}); })")
        page.wait_for_selector('.doclib-card[data-uid="1"]')
        yield page
        browser.close()


def shown(page):
    return page.eval_on_selector_all("#email-lib-grid .doclib-card[data-uid]", "n => n.map(c => c.dataset.uid)")


def wait_for_toast(page, words):
    page.wait_for_function("w => document.getElementById('toast').textContent.includes(w)", arg=words)


def select(page, *uids):
    page.click("#email-lib-select-btn")
    for uid in uids:
        page.click(f'.doclib-card[data-uid="{uid}"]')


def bulk_delete(page, *uids):
    select(page, *uids)
    page.click("#email-lib-bulk-delete")
    page.get_by_role("button", name="Delete", exact=True).last.click()


def test_a_refused_archive_from_the_list_menu_keeps_the_message(library):
    library.answers["archive/"] = REFUSED
    library.click('.doclib-card[data-uid="3"] .memory-item-btn')
    library.locator(".email-card-dropdown .dropdown-item-compact", has_text="Archive").click()
    wait_for_toast(library, REFUSED["error"])
    assert shown(library) == ["4", "3", "2", "1"]


def test_done_in_the_undone_view_hides_only_what_was_marked(library):
    library.answers["mark-answered/"] = lambda call: REFUSED if call.endswith("/3") else {"success": True}
    library.answers["mark-read/"] = {"success": True}
    library.evaluate("""() => { const f = document.getElementById('email-lib-filter');
        f.value = 'undone'; f.dispatchEvent(new Event('change')); }""")
    library.wait_for_selector('.doclib-card[data-uid="1"]')
    select(library, "3", "2")
    library.click("#email-lib-bulk-actions")
    library.locator(".email-bulk-menu .dropdown-item-compact", has_text="Done").first.click()
    wait_for_toast(library, "1 email could not be marked done")
    assert shown(library) == ["4", "3", "1"]


@pytest.mark.parametrize("unknown, words", [
    ([], "1 email could not be deleted"),
    (["3"], "Could not confirm that 1 email moved to Trash"),
])
def test_a_failed_bulk_delete_comes_back_even_when_the_reload_fails(library, unknown, words):
    library.answers["list"] = {"error": "Mail operation failed"}
    library.answers["delete-bulk"] = {
        "success": True, "deleted_uids": ["2"], "failed_uids": ["3"], "unknown_uids": unknown,
        "error": "Mail operation partially failed"}
    bulk_delete(library, "3", "2")
    wait_for_toast(library, words)
    assert shown(library) == ["4", "3", "1"]


def test_unsubscribe_cleanup_hides_only_what_moved_and_offers_the_rest_again(library):
    library.answers["unsubscribe/cleanup"] = {
        "success": True, "changed": 1, "failed": 1, "cleaned_uids": ["2"]}
    library.evaluate("""async () => {
        const { _runUnsubscribeCleanup } = await import('/static/js/emailLibrary/unsubscribe.js');
        const modal = document.createElement('div');
        modal.id = 'review';
        modal.innerHTML = '<div class="modal-body"></div>';
        document.body.appendChild(modal);
        await _runUnsubscribeCleanup(modal, [{ uid: '3', duplicate_uids: ['2'], from_address: 'ann@example.com' }],
            'delete', document.createElement('button'));
    }""")
    assert shown(library) == ["4", "3", "1"]
    assert "1 email could not be moved. Try again?" in library.inner_text("#review .email-unsub-followup")
    assert library.evaluate("localStorage.getItem('odysseus.email.unsubscribeHandled.default')") in (
        None, json.dumps({"uids": [], "senders": [], "ignoredUids": [], "ignoredSenders": []}, separators=(",", ":")))
