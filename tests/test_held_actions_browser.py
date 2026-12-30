"""Calls to external tools that wait for approval, in the Tasks window: all
that the tool would be given is shown, and the page says what became of it only
when the server does."""
import json
import os
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://tasks.test"
CARD = ".held-card[data-held-id='{}']"
FIRST = CARD.format("a1")


def held(action_id="a1", **fields):
    return {"id": action_id, "status": "held", "tool": "mcp__ext__send_message", "server": "Outside",
            "title": "Daily report", "arguments": {
                "subject": "[Task] Daily report", "body": "First line\n<b>second</b>", "to": "me@x.test",
                "email": "me@x.test", "headers": {"X-Origin": "task"}},
            "written_by": "task", "error": "", "created_at": "2026-12-24T10:00:00Z", **fields}


@pytest.fixture
def tasks():
    """The list of held calls as the Tasks window draws it."""
    if sync_playwright is None:
        pytest.fail("playwright is required for browser tests. Install requirements-dev.txt")
    with sync_playwright() as playwright:
        options = {"headless": True, "args": ["--disable-dev-shm-usage", "--no-sandbox"]}
        if os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
            options["executable_path"] = os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"]
        browser = playwright.chromium.launch(**options)
        page = browser.new_page()
        page.items = [held()]
        page.answer = {"success": True, "status": "done"}
        page.changes = []

        def serve(route):
            path = route.request.url.removeprefix(ORIGIN + "/").split("?", 1)[0]
            if not path:
                route.fulfill(body="<html><body><div id=toast></div></body></html>", content_type="text/html")
            elif path == "api/held-actions":
                route.fulfill(body=json.dumps({"actions": page.items}), content_type="application/json")
            elif path.startswith("api/held-actions/"):
                page.changes.append((route.request.method, path.removeprefix("api/held-actions/")))
                route.fulfill(body=json.dumps(page.answer), content_type="application/json")
            elif path.startswith("api/"):
                route.fulfill(body='{"tasks": [], "runs": []}', content_type="application/json")
            elif (ROOT / path).is_file():
                route.fulfill(path=str(ROOT / path))
            else:
                route.fulfill(status=404, body="Not found")

        page.route("**/*", serve)
        page.goto(ORIGIN + "/")

        def show():
            page.evaluate("import('/static/js/tasks.js').then(m => m.openTasks())")
            # With nothing completed the window goes on to this tab by itself.
            page.wait_for_selector('.tasks-tab.active[data-tab="tasks"]')
            page.click('.tasks-tab[data-tab="activity"]')

        page.show = show
        yield page
        browser.close()


def toast(page, words):
    page.wait_for_function("w => document.getElementById('toast').textContent.includes(w)", arg=words)


def open_card(page):
    page.show()
    page.click(f"{FIRST} .held-head")


def test_everything_is_shown_before_it_can_be_approved(tasks):
    tasks.show()
    tasks.wait_for_selector(FIRST)
    assert "send_message on Outside" in tasks.inner_text(FIRST)
    assert not tasks.is_visible(f"{FIRST} .held-actions")
    tasks.click(f"{FIRST} .held-head")
    text = tasks.text_content(FIRST)
    for shown in ("Outside", "[Task] Daily report", "First line\n<b>second</b>", "to, email", "X-Origin"):
        assert shown in text


def test_approving_says_what_the_server_said_and_shows_the_list_again(tasks):
    open_card(tasks)
    tasks.items = []
    tasks.click(f"{FIRST} >> text=Approve and run")
    toast(tasks, 'Outside confirmed "Daily report"')
    tasks.wait_for_selector("#tasks-held", state="hidden")
    assert tasks.changes == [("POST", "a1/approve")]


@pytest.mark.parametrize("answer, words", [
    ({"success": True, "status": "running"}, "still running"),
    ({"success": None, "status": "unconfirmed"}, "Could not confirm"),
    ({"success": False, "error": "It was already handled"}, "was not run: It was already handled"),
])
def test_only_a_confirmed_call_is_called_done(tasks, answer, words):
    open_card(tasks)
    tasks.answer = answer
    tasks.click(f"{FIRST} >> text=Approve and run")
    toast(tasks, words)
    tasks.wait_for_selector(FIRST)


def test_running_it_again_or_discarding_it_is_asked_about(tasks):
    tasks.items = [held(status="unconfirmed", error="connection lost"), held("a2", status="running")]
    open_card(tasks)
    assert "MAY HAVE RUN" in tasks.inner_text(FIRST) and "connection lost" in tasks.inner_text(FIRST)
    assert tasks.locator(f"{CARD.format('a2')} .held-actions button").count() == 0
    tasks.click(f"{FIRST} >> text=Run again")
    tasks.get_by_role("button", name="Cancel", exact=True).last.click()
    assert tasks.changes == []
    tasks.click(f"{FIRST} .held-actions >> text=Remove")
    tasks.get_by_role("button", name="Remove", exact=True).last.click()
    toast(tasks, "is discarded")
    assert tasks.changes == [("DELETE", "a1")]


def test_a_call_to_a_tool_that_is_not_allowed_leads_to_the_decision(tasks):
    tasks.items = [held(denied="Nobody has decided about this tool yet.")]
    open_card(tasks)
    assert "Nobody has decided" in tasks.inner_text(FIRST) and tasks.locator("text=Approve and run").count() == 0
    tasks.evaluate("window.settingsModule = { open: (tab) => { window.opened = tab; } }")
    tasks.click(f"{FIRST} >> text=Decide about this tool")
    assert tasks.evaluate("window.opened") == "integrations"
