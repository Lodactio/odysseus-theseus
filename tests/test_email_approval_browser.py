"""Mail that waits for approval in the Scheduled folder: all that would be sent
is shown before it can be approved, and the page calls it approved or discarded
only when the server says so."""
import json

import pytest

from tests.test_email_failed_changes_browser import library, wait_for_toast  # noqa: F401


def held(sid="h1", **fields):
    return {"id": sid, "to_addr": "bob@example.com", "cc": "ann@example.com", "bcc": "eve@example.com",
            "subject": "Offer", "body": "Dear Bob,\n<b>two</b>", "body_html": None,
            "attachments": ["price_list.pdf", "terms.txt"], "created_at": "2026-12-24T10:00:00",
            "account_id": "work", **fields}


def scheduled(sid="s1", subject="Later"):
    return {"id": sid, "to": "bob@example.com", "subject": subject, "status": "pending",
            "send_at": "2999-01-01T00:00:00"}


CARD = ".email-held-card[data-held-id='{}']"
FIRST = CARD.format("h1")


def open_folder(page, folder):
    page.evaluate("""folder => { const s = document.getElementById('email-lib-folder');
        if (![...s.options].some(o => o.value === folder)) s.add(new Option(folder, folder));
        s.value = folder; s.dispatchEvent(new Event('change', { bubbles: true })); }""", folder)


@pytest.fixture
def waiting(library):  # noqa: F811
    """The Scheduled folder with one message of each of two accounts."""
    library.answers.update({
        "accounts": {"accounts": [
            {"id": "home", "name": "Home", "from_address": "me@home.example", "is_default": True, "enabled": True},
            {"id": "work", "name": "Work", "from_address": "me@work.example", "enabled": True}]},
        "pending": {"pending": [held(), held("h2", account_id="home", subject="Other")]},
        "scheduled": {"scheduled": [scheduled()]},
    })
    library.evaluate("""async accounts => {
        const { state } = await import('/static/js/emailLibrary/state.js'); state._libAccounts = accounts; }""",
                     library.answers["accounts"]["accounts"])
    library.changes = []
    library.on("request", lambda r: r.method != "GET" and "/pending/" in r.url and library.changes.append(
        (r.method, r.url.split("/api/email/")[1])))
    open_folder(library, "__scheduled__")
    library.wait_for_selector(FIRST)
    return library


def answer_changes(page, status, body):
    """Answers approving and discarding with this. No status: no answer."""
    def reply(route):
        if status is None:
            route.abort()
        else:
            route.fulfill(status=status, body=body if isinstance(body, str) else json.dumps(body),
                          content_type="application/json")

    page.route("**/api/email/pending/**", reply)


def approve(page, card=FIRST):
    page.click(f"{card} .email-held-head")
    page.click(f"{card} >> text=Approve and send")


def discard(page):
    page.click(f"{FIRST} .email-held-head")
    page.click(f"{FIRST} >> text=Discard")
    page.locator("#styled-confirm-ok").click()


def test_everything_is_shown_before_it_can_be_approved(waiting):
    assert not waiting.is_visible(f"{FIRST} >> text=Approve and send")
    waiting.click(f"{FIRST} .email-held-head")
    names = waiting.locator(f"{FIRST} dt").all_inner_texts()
    values = waiting.locator(f"{FIRST} dd").all_text_contents()
    assert dict(zip(names, values, strict=True)) == {
        "From": "me@work.example", "To": "bob@example.com", "Cc": "ann@example.com", "Bcc": "eve@example.com",
        "Attachments": "price_list.pdf\nterms.txt"}
    assert waiting.text_content(f"{FIRST} .email-held-body") == "Dear Bob,\n<b>two</b>"
    assert waiting.is_visible(f"{FIRST} >> text=Approve and send")
    assert waiting.inner_text("#email-lib-stats") == "2 to approve, 1 scheduled"
    assert waiting.locator("text=Later").count() == 1


def test_a_formatted_message_is_shown_whole(waiting):
    quoted = "<p>Hello</p><p>On Monday Ann wrote:</p><blockquote>an older secret</blockquote><script>window.ran=1</script>"
    waiting.answers["pending"] = {"pending": [held(body="other text", body_html=quoted)]}
    waiting.click("#email-lib-refresh-btn")
    waiting.wait_for_selector(f"{CARD.format('h2')}", state="detached")
    waiting.click(f"{FIRST} .email-held-head")
    assert waiting.is_visible(f"{FIRST} >> text=an older secret")
    assert waiting.is_visible(f"{FIRST} >> text=Hello") and waiting.is_visible(f"{FIRST} >> text=On Monday Ann wrote")
    assert "other text" not in waiting.inner_text(FIRST)
    assert waiting.evaluate("window.ran") is None


@pytest.mark.parametrize("act, change, words", [
    (approve, ("POST", "pending/h1/approve"), '"Offer" is approved and will be sent shortly'),
    (discard, ("DELETE", "pending/h1"), '"Offer" is discarded'),
])
def test_a_confirmed_change_shows_the_list_as_it_is_now(waiting, act, change, words):
    answer_changes(waiting, 200, {"success": True})
    waiting.answers["pending"] = {"pending": [held("h2", subject="Other")]}
    act(waiting)
    wait_for_toast(waiting, words)
    waiting.wait_for_selector(FIRST, state="detached")
    assert waiting.changes == [change]
    assert waiting.locator(CARD.format("h2")).count() == 1


@pytest.mark.parametrize("act, verb", [(approve, "approved"), (discard, "discarded")])
@pytest.mark.parametrize("status, body, words", [
    (200, {"success": False, "error": "Draft not found or already handled"},
     '"Offer" was not {}: Draft not found or already handled'),
    (403, {"detail": "Not allowed"}, '"Offer" was not {}: Not allowed'),
    (200, "<html>", 'Could not confirm that "Offer" was {}'),
    (200, {}, 'Could not confirm that "Offer" was {}'),
    (502, {"detail": "Bad gateway"}, 'Could not confirm that "Offer" was {}'),
    (None, None, 'Could not confirm that "Offer" was {}'),
])
def test_only_a_confirmed_change_is_called_done(waiting, act, verb, status, body, words):
    answer_changes(waiting, status, body)
    act(waiting)
    wait_for_toast(waiting, words.format(verb))
    # Still there and open, and it can be tried again.
    waiting.wait_for_selector(f"{FIRST} button:not([disabled]) >> text=Approve and send")


def test_keeping_a_message_changes_nothing(waiting):
    waiting.click(f"{FIRST} .email-held-head")
    waiting.click(f"{FIRST} >> text=Discard")
    waiting.locator("#styled-confirm-cancel").click()
    waiting.wait_for_timeout(200)
    assert waiting.changes == []


def test_a_message_is_approved_once_while_the_answer_is_on_its_way(waiting):
    routes = []
    waiting.route("**/api/email/pending/**", lambda route: routes.append(route))
    approve(waiting)
    assert waiting.is_disabled(f"{FIRST} >> text=Approve and send")
    # Drawn anew by a refresh, it is still the same message.
    waiting.click("#email-lib-refresh-btn")
    waiting.wait_for_timeout(300)
    assert waiting.is_disabled(f"{FIRST} >> text=Approve and send")
    routes[0].fulfill(body='{"success": true}', content_type="application/json")
    wait_for_toast(waiting, "is approved")
    assert len(waiting.changes) == 1


@pytest.mark.parametrize("broken, words, left", [
    ("pending", "Mail that waits for approval could not be loaded", "Later"),
    ("scheduled", "Scheduled mail could not be loaded", "Offer"),
])
def test_a_list_that_cannot_be_read_is_not_shown_as_empty(waiting, broken, words, left):
    waiting.answers[broken] = {broken: [], "error": "Mail operation failed"}
    waiting.click("#email-lib-refresh-btn")
    waiting.wait_for_selector(f"#email-lib-grid [role=alert] >> text={words}")
    assert waiting.locator(f"#email-lib-grid >> text={left}").count() == 1


def test_a_late_answer_does_not_replace_the_folder_opened_since(waiting):
    routes = []
    waiting.route("**/api/email/scheduled", lambda route: routes.append(route))
    waiting.click("#email-lib-refresh-btn")
    waiting.wait_for_timeout(200)
    open_folder(waiting, "INBOX")
    waiting.wait_for_selector('.doclib-card[data-uid="1"]')
    routes[0].fulfill(body='{"scheduled": []}', content_type="application/json")
    waiting.wait_for_timeout(300)
    assert waiting.locator('.doclib-card[data-uid="1"]').count() == 1
    assert waiting.locator(".email-held-card").count() == 0
