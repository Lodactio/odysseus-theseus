"""The approval card shows why it asks and the whole request, as text."""
import json
import os
from pathlib import Path

import pytest

from src.privileged_execution import ClientMachine, privileged_request
from src.tool_approvals import ToolApprovalStore
from src.tool_capabilities import capabilities_for_action

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://chat.test"


def _card():
    content = json.dumps({"command": "make test", "purpose": "Check <b>the</b> change"})
    pending = ToolApprovalStore().create(
        owner="alice", session_id="s", origin_run_id="r", tool_name="host_shell", content=content, workspace="",
        external_untrusted_context_seen=False, capabilities=capabilities_for_action("host_shell", content))
    return pending.public_payload(reason=privileged_request("host_shell", content, ClientMachine("/home/me/project")))


def test_the_card_shows_where_a_command_runs_and_with_which_rights():
    if sync_playwright is None:
        pytest.fail("playwright is required for browser tests. Install requirements-dev.txt")
    with sync_playwright() as playwright:
        options = {"headless": True, "args": ["--disable-dev-shm-usage", "--no-sandbox"]}
        if os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
            options["executable_path"] = os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"]
        browser = playwright.chromium.launch(**options)
        page = browser.new_page()

        def serve(route):
            path = route.request.url.removeprefix(ORIGIN + "/").split("?", 1)[0]
            if not path:
                route.fulfill(body="<html><body><div id=chat-history></div></body></html>", content_type="text/html")
            elif path.startswith("api/"):
                route.fulfill(body="{}", content_type="application/json")
            elif (ROOT / path).is_file():
                route.fulfill(path=str(ROOT / path))
            else:
                route.fulfill(status=404, body="Not found")

        page.route("**/*", serve)
        page.goto(ORIGIN + "/")
        page.evaluate("""async (card) => {
            const { renderAskUserCard } = await import('/static/js/chatRenderer.js');
            renderAskUserCard(card);
        }""", _card())
        shown = page.locator(".ask-user-card").inner_text()
        for text in ("make test", "Runs on: the computer of your terminal client", "Working folder: /home/me/project",
                     "Permissions: everything", "Purpose: Check <b>the</b> change", "Allow this action only", "Deny"):
            assert text in shown
        assert "Allow for this chat session" not in shown
        if os.environ.get("APPROVAL_CARD_SHOT"):
            page.add_style_tag(url="/static/css/17-research.css")
            page.screenshot(path=os.environ["APPROVAL_CARD_SHOT"])
        browser.close()
