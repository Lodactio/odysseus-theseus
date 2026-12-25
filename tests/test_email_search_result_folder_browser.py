"""An action on a message names the account and folder that the message is in,
not the ones that are selected in the Email window by then (#169).

The results are message 2 of "All Mail", message 2 of Sent and message 3 of
the inbox, found while the inbox is open.
"""
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_email_failed_changes_browser import (  # noqa: F401
    ORIGIN, bulk_delete, library, row, select, wait_for_toast,
)

ALL_MAIL = "[Gmail]/All Mail"
OK = {"success": True}


@pytest.fixture
def found(library):  # noqa: F811
    def result(uid, folder):
        return {**row(uid), "folder": folder, "message_id": f"<{uid}@{folder}>", "subject": f"{uid} in {folder}"}

    library.answers["search"] = {
        "emails": [result("2", ALL_MAIL), result("2", "Sent"), result("3", "INBOX")], "total": 3}
    library.answers["read/"] = {"uid": "2", "subject": "opened", "body": "text", "from_address": "ann@example.com"}
    for change in ("archive/", "move/", "delete", "mark-", "clear-", "flag/", "reminders", "task-from-message"):
        library.answers[change] = OK
    library.asked = []
    library.on("request", lambda r: library.asked.append(r))
    library.fill("#email-lib-search", "opened")
    library.keyboard.press("Enter")
    library.wait_for_selector(card(ALL_MAIL, "2"))
    library.wait_for_timeout(300)
    return library


def card(folder, uid, account=""):
    key = json.dumps([account, folder, uid], separators=(",", ":"))
    return f"#email-lib-grid .doclib-card[data-email-key='{key}']"


def keys(page):
    """The [account, folder, UID] of each row that is shown."""
    return [json.loads(key) for key in page.eval_on_selector_all(
        "#email-lib-grid .doclib-card[data-uid]", "n => n.map(c => c.dataset.emailKey)")]


def toast(page):
    return page.inner_text("#toast")


def answer_deletes(page, answer):
    """Answers each bulk delete with ``answer`` of what was asked. Raw text is
    sent as it is."""
    def reply(route):
        body = answer(route.request.post_data_json) if callable(answer) else answer
        route.fulfill(body=body if isinstance(body, str) else json.dumps(body), content_type="application/json")

    page.route("**/api/email/delete-bulk", reply)


def moved(*uids):
    return {"success": True, "deleted_uids": list(uids), "failed_uids": []}


def not_moved(*uids):
    return {"success": False, "deleted_uids": [], "failed_uids": list(uids), "error": "Mail operation failed"}


def folders_asked(page, start):
    """The folder of each request to the mail API whose path starts so."""
    page.wait_for_timeout(400)
    out = []
    for request in page.asked:
        url = urlsplit(request.url)
        if url.path.startswith("/api/email/" + start):
            out.append((request.post_data_json or {}).get("folder") if start.startswith(("rem", "task", "delete-b"))
                       else parse_qs(url.query)["folder"][0])
    return out


@pytest.mark.parametrize("label, request_start", [
    ("Archive", "archive/2"),
    ("Done", "mark-answered/2"),
    ("Favorite", "flag/2"),
    ("Open in new tab", "read/2"),
])
def test_the_menu_of_a_result(found, label, request_start):
    found.click(card(ALL_MAIL, "2") + ' button[title="Actions"]')
    found.locator(".email-card-dropdown .dropdown-item-compact", has_text=label).first.click()
    assert set(folders_asked(found, request_start)) == {ALL_MAIL}


def test_a_reminder_for_a_result(found):
    found.click(card(ALL_MAIL, "2") + ' button[title="Actions"]')
    found.locator(".email-card-dropdown .dropdown-item-compact", has_text="Remind to reply").click()
    found.locator(".email-card-dropdown .dropdown-item-compact", has_text="Tomorrow").first.click()
    assert folders_asked(found, "reminders") == [ALL_MAIL]


@pytest.mark.parametrize("label, request_start", [
    ("Move to Spam", "move/2"),
    ("Mark as", "mark-"),
    ("Mark as Done", "mark-answered/2"),
])
def test_the_menu_of_an_opened_result(found, label, request_start):
    found.click(card(ALL_MAIL, "2"))
    found.click('.email-card-reader [data-act="more"]')
    assert found.get_attribute(".email-card-reader", "data-email-folder") == ALL_MAIL
    found.locator(".email-card-dropdown .dropdown-item-compact", has_text=label).first.click()
    assert folders_asked(found, request_start) == [ALL_MAIL]


def test_choosing_one_result_does_not_choose_the_other_with_its_number(found):
    answer_deletes(found, lambda asked: moved(*asked["uids"]))
    found.click("#email-lib-select-btn")
    found.click(card(ALL_MAIL, "2"))
    assert found.inner_text("#email-lib-selected-count") == "1 Selected"
    found.click(card("INBOX", "3"))
    found.click("#email-lib-bulk-delete")
    found.get_by_role("button", name="Delete", exact=True).last.click()
    found.wait_for_timeout(400)
    sent = [r.post_data_json for r in found.asked if r.url.endswith("/delete-bulk")]
    assert sorted((s["folder"], s["uids"]) for s in sent) == [("INBOX", ["3"]), (ALL_MAIL, ["2"])]
    assert found.locator(card("Sent", "2")).count() == 1
    assert found.locator("#email-lib-grid .doclib-card[data-uid]").count() == 1


@pytest.mark.parametrize("label, request_start", [
    ("Done", "mark-answered/2"), ("Mark Read", "mark-read/2"), ("Mark Unread", "mark-unread/2")])
def test_a_selection_of_results(found, label, request_start):
    found.click("#email-lib-select-btn")
    found.click(card(ALL_MAIL, "2"))
    found.click("#email-lib-bulk-actions")
    found.locator(".email-bulk-menu .dropdown-item-compact", has_text=label).first.click()
    assert folders_asked(found, request_start) == [ALL_MAIL]


def test_a_delete_from_two_folders_that_fails_in_one_brings_back_that_message(found):
    answer_deletes(found, lambda asked: (not_moved if asked["folder"] == "INBOX" else moved)(*asked["uids"]))
    found.click("#email-lib-select-btn")
    found.click(card(ALL_MAIL, "2"))
    found.click(card("INBOX", "3"))
    found.click("#email-lib-bulk-delete")
    found.get_by_role("button", name="Delete", exact=True).last.click()
    wait_for_toast(found, "Moved 1 email to Trash. 1 email could not be deleted")
    found.wait_for_timeout(400)
    assert sorted(keys(found)) == [["", "INBOX", "3"], ["", "Sent", "2"]]
    # Loading the folder again would replace the results.
    assert not [r for r in found.asked if "/api/email/list" in r.url]


def test_a_conversation_with_messages_from_two_folders(library):  # noqa: F811
    """One row stands for message 2 of the inbox and message 2 of Sent."""
    library.answers["search"] = {"total": 2, "emails": [
        {**row("2"), "folder": folder, "message_id": f"<{folder}>", "thread_id": "t1", "subject": "Plan"}
        for folder in ("INBOX", "Sent")]}
    library.fill("#email-lib-search", "plan")
    library.keyboard.press("Enter")
    library.wait_for_function("() => document.querySelectorAll('#email-lib-grid .doclib-card[data-uid]').length === 1")
    answer_deletes(library, lambda asked: (not_moved if asked["folder"] == "Sent" else moved)(*asked["uids"]))
    library.click("#email-lib-select-btn")
    library.click("#email-lib-grid .doclib-card[data-uid]")
    assert library.inner_text("#email-lib-selected-count") == "2 Selected"
    library.click("#email-lib-bulk-delete")
    library.get_by_role("button", name="Delete", exact=True).last.click()
    wait_for_toast(library, "Moved 1 email to Trash. 1 email could not be deleted")
    library.wait_for_timeout(400)
    assert keys(library) == [["", "Sent", "2"]]


def test_a_suggestion_opens_its_own_message(found):
    found.fill("#email-lib-search", "2 in Sent")
    found.locator("#email-lib-suggest").get_by_text("2 in Sent").first.click()
    found.wait_for_selector(".email-card-expanded")
    assert json.loads(found.get_attribute(".doclib-card.email-card-expanded", "data-email-key")) == ["", "Sent", "2"]


def test_a_link_to_a_message_that_is_not_listed_does_not_open_a_result_with_its_number(library):  # noqa: F811
    library.evaluate("import('/static/js/emailLibrary.js').then(m => m.openEmailLibrary({ uid: '7', folder: 'INBOX' }))")
    library.wait_for_selector(card("INBOX", "1"))
    library.answers["search"] = {"total": 1, "emails": [{**row("7"), "folder": ALL_MAIL, "subject": "opened"}]}
    library.fill("#email-lib-search", "opened")
    library.keyboard.press("Enter")
    library.wait_for_selector(card(ALL_MAIL, "7"))
    library.wait_for_timeout(300)
    assert library.locator(".email-card-expanded").count() == 0


def test_a_sent_reply_marks_only_the_message_it_answers(found):
    found.evaluate("""folder => window.dispatchEvent(new CustomEvent('email-answered',
        { detail: { uid: '2', folder, account_id: null } }))""", ALL_MAIL)
    done = found.eval_on_selector_all(".doclib-card.email-card-answered", "n => n.map(c => c.dataset.emailKey)")
    assert [json.loads(key)[1] for key in done] == [ALL_MAIL]


@pytest.mark.parametrize("body", ["", "<html>", "null", "[]", "{}", '{"success": true}', '{"success": true, "deleted_uids": "3"}'])
def test_a_bulk_delete_without_a_readable_answer_is_not_a_success(library, body):  # noqa: F811
    answer_deletes(library, body)
    bulk_delete(library, "3", "2")
    wait_for_toast(library, "Could not confirm that 2 emails moved to Trash")
    assert "Moved" not in toast(library)
    assert [uid for _, _, uid in keys(library)] == ["4", "3", "2", "1"]


@pytest.mark.parametrize("answer", [
    {"success": True, "deleted_uids": ["2"], "unknown_uids": ["3"]},
    {"success": True, "deleted_uids": ["2", "3"], "failed_uids": [], "unknown_uids": ["3"]},
    {"success": True, "deleted_uids": ["2"], "failed_uids": []},
])
def test_a_message_with_an_unknown_outcome_comes_back(library, answer):  # noqa: F811
    library.answers["list"] = {"error": "Mail operation failed"}
    answer_deletes(library, answer)
    bulk_delete(library, "3", "2")
    wait_for_toast(library, "Moved 1 email to Trash. Could not confirm that 1 email moved to Trash")
    assert [uid for _, _, uid in keys(library)] == ["4", "3", "1"]


@pytest.mark.parametrize("label", ["Done", "Mark Read", "Mark Unread"])
def test_a_bulk_change_without_a_readable_answer_is_not_a_success(library, label):  # noqa: F811
    library.answers["mark-"] = None
    select(library, "3")
    library.click("#email-lib-bulk-actions")
    library.locator(".email-bulk-menu .dropdown-item-compact", has_text=label).first.click()
    wait_for_toast(library, "Could not confirm that 1 email was marked done" if label == "Done"
                   else "Failed to update 1 email")
    assert [uid for _, _, uid in keys(library)] == ["4", "3", "2", "1"]


@pytest.fixture
def two_accounts(library):  # noqa: F811
    """The inbox of account a. Account b has messages with the same UIDs."""
    library.asked = []
    library.on("request", lambda r: library.asked.append(r))
    library.answers["accounts"] = {"accounts": [
        {"id": name, "name": name, "from_address": f"{name}@example.com", "enabled": True, "is_default": name == "a"}
        for name in "ab"]}
    library.answers["folders"] = {"folders": ["INBOX", "Sent"]}
    library.answers["read/"] = {"uid": "2", "subject": "opened", "body": "text", "from_address": "ann@example.com"}
    library.answers["archive/"] = OK

    def listing(route):
        query = parse_qs(urlsplit(route.request.url).query)
        account, folder = query["account_id"][0], query["folder"][0]
        route.fulfill(json={"total": 4, "emails": [
            {**row(uid), "folder": folder, "subject": f"{uid} of {account}"} for uid in "4321"]})

    library.route("**/api/email/list?*", listing)
    library.goto(ORIGIN + "/")
    library.evaluate("import('/static/js/emailLibrary.js').then(m => { m.openEmailLibrary({}); })")
    library.wait_for_selector(card("INBOX", "1", "a"))
    return library


def to_account_b(page):
    page.click('.email-account-chip[data-acc-id="b"]')
    page.wait_for_selector(card("INBOX", "1", "b"))


def to_sent(page):
    page.evaluate("""() => { const f = document.getElementById('email-lib-folder');
        f.value = 'Sent'; f.dispatchEvent(new Event('change')); }""")
    page.wait_for_selector(card("Sent", "1", "a"))


def test_a_tab_keeps_the_account_of_its_message(two_accounts):
    page = two_accounts
    page.answers["read/"]["attachments"] = [
        {"index": 0, "filename": "plan.zip", "size": 90000, "content_type": "application/zip"}]
    page.click(card("INBOX", "2", "a") + ' button[title="Actions"]')
    page.locator(".email-card-dropdown .dropdown-item-compact", has_text="Open in new tab").click()
    page.wait_for_selector('.email-reader-tab-modal [data-act="more"]')
    page.evaluate("document.querySelector('.email-account-chip[data-acc-id=b]').click()")
    page.wait_for_selector(card("INBOX", "1", "b"))
    page.asked.clear()
    for _ in range(2):  # the first click opens the chip
        page.click(".email-reader-tab-modal .email-attachment-chip")
    page.wait_for_timeout(300)
    loaded = [parse_qs(urlsplit(r.url).query)["account_id"] for r in page.asked if "/attachment/2/0" in r.url]
    assert loaded and set(map(tuple, loaded)) == {("a",)}
    page.click('.email-reader-tab-modal [data-act="more"]')
    page.locator(".email-card-dropdown .dropdown-item-compact", has_text="Archive").click()
    page.wait_for_timeout(600)
    archived = [parse_qs(urlsplit(r.url).query) for r in page.asked if "/archive/2" in r.url]
    assert [(q["account_id"], q["folder"]) for q in archived] == [(["a"], ["INBOX"])]
    assert keys(page) == [["b", "INBOX", uid] for uid in "4321"]


@pytest.mark.parametrize("go, there", [(to_account_b, ["b", "INBOX"]), (to_sent, ["a", "Sent"])])
def test_a_delete_that_fails_after_another_list_was_opened(two_accounts, go, there):
    page, waiting = two_accounts, []
    page.route("**/api/email/delete-bulk", lambda route: waiting.append(route))
    bulk_delete(page, "3", "2")
    wait_for_toast(page, "Moving 2 emails to Trash")
    assert keys(page) == [["a", "INBOX", "4"], ["a", "INBOX", "1"]]
    go(page)
    assert waiting[0].request.post_data_json == {"uids": ["3", "2"], "folder": "INBOX", "account_id": "a"}
    waiting[0].fulfill(json=not_moved("3", "2"))
    wait_for_toast(page, "2 emails could not be deleted")
    page.wait_for_timeout(300)
    assert keys(page) == [[*there, uid] for uid in "4321"]


def test_a_bulk_delete_says_moved_only_once_the_server_has_answered(two_accounts):
    page, waiting = two_accounts, []
    page.route("**/api/email/delete-bulk", lambda route: waiting.append(route))
    bulk_delete(page, "3", "2")
    wait_for_toast(page, "Moving 2 emails to Trash")
    page.wait_for_timeout(300)
    assert "Moved" not in toast(page)
    waiting[0].fulfill(json=moved("3", "2"))
    wait_for_toast(page, "Moved 2 emails to Trash")
    assert keys(page) == [["a", "INBOX", "4"], ["a", "INBOX", "1"]]
