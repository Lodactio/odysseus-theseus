"""The page in Settings > Integrations where a person decides about the tools of
an external server: what it shows, and what it sends."""
import json
import os
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://settings.test"
MOUNT = """async (server) => {
    const { mountToolPermissions } = await import('/static/js/features/toolPermissions/index.js');
    window.said = [];
    await mountToolPermissions(document.getElementById('host'), {
        serverId: 'ext', serverName: 'Outside', waitingCalls: async () => new Map(), server,
        confirm: async (question) => { said.push(question); return true; }, notify: (text) => said.push(text),
    });
}"""


def tool(name, state="undecided", **fields):
    return {"tool": f"mcp__ext__{name}", "name": name, "state": state, "reason": "", "available": True, "calls": [],
            "description": f"{name} <b>now</b>", "hints": {}, "seen": f"mark-{name}", "least_effect": "read",
            "input_schema": {"properties": {"repo": {"type": "string"}, "count": {"type": "integer"}},
                             "required": ["repo"]}, **fields}


@pytest.fixture
def page():
    if sync_playwright is None:
        pytest.fail("playwright is required for browser tests. Install requirements-dev.txt")
    with sync_playwright() as playwright:
        options = {"headless": True, "args": ["--disable-dev-shm-usage", "--no-sandbox"]}
        if os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
            options["executable_path"] = os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"]
        browser = playwright.chromium.launch(**options)
        page = browser.new_page()
        page.servers = []
        page.tools, page.sent, page.answer = [], [], (200, {"success": True})

        def serve(route):
            path = route.request.url.removeprefix(ORIGIN + "/").split("?", 1)[0]
            if not path:
                route.fulfill(body="<html><body><div id=host></div></body></html>", content_type="text/html")
            elif path == "api/tool-permissions/ext":
                route.fulfill(body=json.dumps({"tools": page.tools}), content_type="application/json")
            elif path == "api/mcp/servers":
                route.fulfill(body=json.dumps(page.servers), content_type="application/json")
            elif path == "api/held-actions":
                route.fulfill(body=json.dumps({"actions": []}), content_type="application/json")
            elif path.startswith("api/tool-permissions"):
                page.sent.append(json.loads(route.request.post_data))
                status, body = page.answer
                route.fulfill(status=status, body=json.dumps(body), content_type="application/json")
            elif (ROOT / path).is_file():
                route.fulfill(path=str(ROOT / path))
            else:
                route.fulfill(status=404, body="Not found")

        page.route("**/*", serve)
        page.goto(ORIGIN + "/")

        def show(*tools, server=None):
            page.tools = list(tools)
            page.evaluate(MOUNT, server or {"enabled": True, "connected": True})

        def card(name):
            found = page.locator(f".tperm-tool[data-tool='{name}']")
            if found.locator("> .tperm-head").get_attribute("aria-expanded") == "false":
                found.locator("> .tperm-head").click()
            return found

        def save(found):
            before = len(page.sent)
            found.get_by_role("button", name="Save").click()
            page.wait_for_function("said.length > 0")
            assert len(page.sent) == before + 1
            return page.sent[-1]

        page.show, page.card, page.save = show, card, save
        yield page
        browser.close()


def test_tools_to_decide_about_come_first_and_the_server_is_quoted_as_text(page):
    page.show(tool("a", "allowed", places=["chats"], limits={}, until=None, effect="read"), tool("b"))
    assert page.locator(".tperm-group h3").all_inner_texts() == ["Not decided yet (1)", "Allowed (1)"]
    text = page.card("b").inner_text()
    assert "The server says" in text and "b <b>now</b>" in text


OFF = {"enabled": False, "connected": False}
AWAY = {"enabled": True, "connected": False}


@pytest.mark.parametrize("server, says", [
    (OFF, "Outside is switched off."), (AWAY, "Reconnect it to decide"), ({**AWAY, "needsSignIn": True}, "Authorize it to decide")])
def test_a_server_that_is_off_says_why_tools_are_missing(page, server, says):
    page.show(server=server)
    assert says in page.locator("#host").inner_text() and "lists no tools" not in page.locator("#host").inner_text()
    # What was decided before stays visible, and can be undone.
    page.show(tool("a", "ask", available=False, reason="The server Outside is switched off."), server=server)
    assert says in page.locator("#host").inner_text() and page.locator(".tperm-tool[data-tool='a']").count() == 1


def test_a_server_whose_sign_in_ended_still_lists_its_tools_without_a_note(page):
    page.show(tool("a"), server=AWAY)
    assert "not connected" not in page.locator("#host").inner_text() and page.card("a").is_visible()


@pytest.mark.parametrize("server, says", [
    ({"is_enabled": False, "status": "disconnected"}, "Outside is switched off."),
    ({"is_enabled": True, "status": "error", "error": "gone"}, "Reconnect it to decide"),
    ({"is_enabled": True, "status": "disconnected", "needs_oauth": True}, "Authorize it to decide"),
    ({"is_enabled": True, "status": "connected", "tool_count": 1}, "Not decided yet (1)")])
def test_the_form_of_a_server_shows_what_agents_may_do_in_every_state(page, server, says):
    page.tools = [tool("a")] if server["status"] == "connected" else []
    page.servers = [{"id": "ext", "name": "Outside", **server}]
    page.evaluate("""async () => {
        const { showMcpForm } = await import('/static/js/settings/integrations/forms/mcp.js');
        await showMcpForm({ formEl: document.getElementById('host'), renderList: async () => {}, closeForm() {} }, 'ext');
    }""")
    assert says in page.locator("#uf-mcp-tools-panel").inner_text()


def test_a_tool_that_asks_says_that_no_setting_answers_for_it(page):
    page.show(tool("a", "ask", places=[], limits={}, until=None, effect=None))
    assert "You approve every call, also when tool approval is off" in page.locator("#host").inner_text()


def test_allowing_needs_what_the_tool_does_and_sends_the_limits(page):
    page.show(tool("add"))
    card = page.card("add")
    allow = card.get_by_role("radio", name="Allow")
    assert allow.is_disabled() and card.get_by_role("button", name="Save").is_disabled()
    card.locator("select").select_option("change")
    allow.check()
    card.get_by_role("button", name="Only with these values").click()
    card.get_by_label("repo", exact=True).fill("me/app\nme/web")
    card.get_by_label("count", exact=True).fill("2")
    assert page.save(card) == {
        "tool": "mcp__ext__add", "seen": "mark-add", "answer": "allowed", "effect": "change", "places": ["chats"],
        "limits": {"repo": ["me/app", "me/web"], "count": [2]}}


def test_a_value_of_the_wrong_kind_is_not_sent(page):
    page.show(tool("add"))
    card = page.card("add")
    card.locator("select").select_option("read")
    card.get_by_role("radio", name="Allow").check()
    card.get_by_role("button", name="Only with these values").click()
    card.get_by_label("count", exact=True).fill("many")
    card.get_by_role("button", name="Save").click()
    page.wait_for_function("said.length > 0")
    assert page.sent == [] and "count" in page.evaluate("said[0]")


def test_a_high_impact_tool_offers_no_allowing(page):
    page.show(tool("merge", least_effect="high_impact"))
    card = page.card("merge")
    assert card.get_by_role("radio", name="Allow").is_disabled() and "only ask each time" in card.inner_text()
    card.get_by_role("radio", name="Ask each time").check()
    assert page.save(card)["answer"] == "ask"


def test_many_tools_can_be_denied_at_once_but_not_allowed(page):
    page.show(tool("a"), tool("b"))
    assert page.locator(".tperm-group-head button").all_inner_texts() == ["Ask for all", "Deny all"]
    page.click("text=Deny all")
    page.wait_for_function("said.length > 1")
    assert page.evaluate("said[0]").startswith("Deny 2 tools of Outside?")
    assert page.sent == [{"answer": "denied", "tools": [
        {"tool": "mcp__ext__a", "seen": "mark-a"}, {"tool": "mcp__ext__b", "seen": "mark-b"}]}]


def test_a_refused_decision_is_said_and_the_tool_shown_as_it_is(page):
    page.show(tool("a"))
    page.answer = (400, {"detail": "The tool changed since you opened it."})
    card = page.card("a")
    card.get_by_role("radio", name="Deny").check()
    page.save(card)
    assert page.evaluate("said") == ["Not changed: The tool changed since you opened it."]
    assert page.card("a").get_attribute("data-state") == "undecided"


def test_undoing_a_decision(page):
    page.show(tool("a", "ask", effect="", places=[], limits={}, until=None))
    page.card("a").get_by_role("button", name="Undo my decision").click()
    page.wait_for_function("said.length > 0")
    assert page.sent == [{"tool": "mcp__ext__a", "answer": None}]


def test_running_a_tool_oneself(page):
    page.show(tool("a"))
    card = page.card("a")
    card.get_by_role("button", name="Run it yourself once").click()
    inputs = card.get_by_label("Inputs", exact=True)
    assert json.loads(inputs.input_value()) == {"repo": ""}
    inputs.fill("[1]")
    card.get_by_role("button", name="Run once").click()
    assert "must be a JSON object" in card.locator(".tperm-output").inner_text() and page.sent == []
    page.answer = (200, {"success": True, "error": "", "output": "<i>3 rows</i>"})
    inputs.fill('{"repo": "me/app"}')
    card.get_by_role("button", name="Run once").click()
    page.wait_for_function("document.querySelector('.tperm-output').textContent === '<i>3 rows</i>'")
    assert page.sent == [{"tool": "mcp__ext__a", "seen": "mark-a", "arguments": {"repo": "me/app"}}]


OPTIONAL = {"properties": {"repo": {"anyOf": [{"type": "string"}, {"type": "null"}]}, "where": {"type": "object"}}}


def test_an_optional_input_can_be_limited_and_what_cannot_be_shown_is_kept(page):
    page.show(tool("a", "allowed", effect="read", places=["chats"], until=None, input_schema=OPTIONAL,
                   limits={"repo": ["mine"], "where": [{"x": 1}], "gone": [None]}))
    card = page.card("a")
    assert card.get_by_label("repo", exact=True).input_value() == "mine"
    assert "cannot be changed here" in card.inner_text() and '{"where":[{"x":1}],"gone":[null]}' in card.inner_text()
    assert page.save(card)["limits"] == {"repo": ["mine"], "where": [{"x": 1}], "gone": [None]}


def test_after_saving_the_keyboard_is_still_at_the_tool(page):
    page.show(tool("a"), tool("b"))
    card = page.card("b")
    card.get_by_role("radio", name="Deny").check()
    page.save(card)
    page.wait_for_function("document.activeElement.closest?.('.tperm-tool')?.dataset.tool === 'b'")


def test_running_what_one_called_high_impact_is_asked_about(page):
    page.show(tool("a", "ask", effect="high_impact", places=[], limits={}, until=None))
    card = page.card("a")
    card.get_by_role("button", name="Run it yourself once").click()
    card.get_by_role("button", name="Run once").click()
    page.wait_for_function("said.length > 0")
    assert "Run a now" in page.evaluate("said[0]")


def test_saving_without_a_change_gives_nothing_more(page):
    limits = json.loads('{"__proto__": ["x"]}')
    page.show(tool("a", "allowed", effect="read", places=["chats"], until="2020-05-05T12:00:00Z", limits=limits,
                   input_schema={"properties": {"__proto__": {"type": "string"}}}))
    sent = page.save(page.card("a"))
    assert (sent["until"], sent["limits"]) == ("2020-05-05T12:00:00Z", limits)


def test_a_suggestion_of_the_older_settings_is_only_shown(page):
    page.show(tool("a", suggestion="read"))
    card = page.card("a")
    assert "older settings say that it only reads" in card.inner_text()
    assert card.locator("select").input_value() == "" and card.get_by_role("button", name="Save").is_disabled()


def test_a_long_text_fits_its_box_on_a_phone(page):
    page.set_viewport_size({"width": 360, "height": 700})
    for sheet in ("01-agent-chat.css", "cookbook-research-memory-settings.css"):
        page.add_style_tag(path=str(ROOT / "static/css" / sheet))
    page.show(tool("a", reason="The server changed this tool since you decided about it. " * 2))
    head = page.locator(".tperm-head")
    assert head.evaluate("node => node.scrollHeight <= node.clientHeight"), head.bounding_box()


def test_a_group_shows_the_exact_call_and_the_tools_that_wait_for_a_decision(page):
    member = {"turn_id": "g1", "participant_id": "p0", "session_id": "s0"}
    events = [
        {"event": "participant_started", **member},
        {"event": "tools_undecided", **member, "server_id": "ext", "server": "Outside", "tools": ["read_shelf"]},
        {"event": "approval_required", **member, "approval_id": "a1", "tool": "mcp__ext__greet",
         "reason": "You approve every call.", "content": '{"to": "Eve",\n "text": "<b>last line</b>"}'},
        {"event": "participant_completed", **member, "content": "Allow this task to continue?"},
    ]
    page.route("**/api/group/turns", lambda route: route.fulfill(
        body="".join(f"data: {json.dumps(event)}\n\n" for event in events), content_type="text/event-stream"))
    page.evaluate("""async () => {
        document.body.innerHTML = '<div id="chat-history"></div>';
        localStorage.setItem('odysseus-group-state', JSON.stringify({ active: true, parentSessionId: 'chat',
            models: [{ mid: 'fake', display: 'Fake' }], participantSessions: ['s0'] }));
        const { default: group } = await import('/static/js/group.js');
        group.restoreState('chat');
        await group.sendMessage('greet Eve');
    }""")

    card = page.locator(".agent-tool-approval")
    assert "You approve every call." in card.inner_text()
    assert '{"to": "Eve",\n "text": "<b>last line</b>"}' in card.inner_text()
    assert card.get_by_role("button", name="Allow once").is_visible()
    page.locator(".tools-undecided", has_text="Agents cannot use the tool read_shelf of Outside").wait_for()


def test_clicking_group_approval_card_runs_or_denies_the_tool_on_the_live_app(tmp_path):
    """Click Deny and Allow once on a real group approval card served by LiveApp."""
    if sync_playwright is None:
        pytest.fail("playwright is required for browser tests. Install requirements-dev.txt")
    import sys

    from src.local_operator import COOKIE
    from tests.helpers.live_app import _LOCAL_COOKIE, HeldProvider, LiveApp
    from tests.test_tool_permissions_live import SERVER, _model

    seen, sent = [], tmp_path / "sent.txt"
    sent.touch()
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    sent_lines = lambda: sent.read_text().split("\n")[:-1]

    provider = HeldProvider(_model(seen))
    app = LiveApp(provider, mcp=True)
    try:
        with app.client() as client:
            server = client.post("/api/mcp/servers", data={
                "name": "Outside", "transport": "stdio", "command": sys.executable,
                "args": json.dumps([str(script), str(sent)])}).json()
            assert server["connected"], app.log_tail()
            tools = {row["name"]: row for row in client.get(f"/api/tool-permissions/{server['id']}").json()["tools"]}
            assert client.put("/api/tool-permissions", json={
                "tool": tools["greet"]["tool"], "seen": tools["greet"]["seen"], "answer": "ask"}).status_code == 200
            parent = client.post("/api/session", data={
                "name": "parent", "endpoint_id": "fake", "model": "fake", "skip_validation": "true"}).json()["id"]
            member = client.post("/api/session", data={
                "name": "member", "endpoint_id": "fake", "model": "fake", "skip_validation": "true"}).json()["id"]

        greet = f'Use Outside greet: CALL {tools["greet"]["tool"]} {{"to": "Eve"}}'
        with sync_playwright() as playwright:
            options = {"headless": True, "args": ["--disable-dev-shm-usage", "--no-sandbox"]}
            if os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
                options["executable_path"] = os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"]
            browser = playwright.chromium.launch(**options)
            try:
                context = browser.new_context()
                context.add_cookies([{"name": COOKIE, "value": _LOCAL_COOKIE, "url": app.url}])
                browser_page = context.new_page()
                browser_page.route(
                    f"{app.url}/",
                    lambda route: route.fulfill(
                        body="<html><body><div id='chat-history'></div></body></html>",
                        content_type="text/html",
                    ),
                )
                browser_page.goto(app.url + "/")
                browser_page.evaluate("""async ({ parent, member }) => {
                    localStorage.setItem('odysseus-group-state', JSON.stringify({
                        active: true, parentSessionId: parent,
                        models: [{ mid: 'fake', display: 'Fake' }],
                        participantSessions: [member],
                    }));
                    const { default: group } = await import('/static/js/group.js');
                    group.restoreState(parent);
                }""", {"parent": parent, "member": member})

                def send_turn(message):
                    browser_page.evaluate("""async (msg) => {
                        document.getElementById('chat-history').innerHTML = '';
                        const { default: group } = await import('/static/js/group.js');
                        await group.sendMessage(msg);
                    }""", message)
                    card = browser_page.locator(".agent-tool-approval")
                    card.wait_for()
                    return card

                deny_card = send_turn(greet)
                assert sent_lines() == []
                with browser_page.expect_response(lambda r: r.url.endswith("/api/chat_stream")) as deny_info:
                    deny_card.get_by_role("button", name="Deny").click()
                deny_resp = deny_info.value
                assert deny_resp.status == 200, f"Deny failed (HTTP {deny_resp.status}): {deny_resp.text()}"
                deny_card.get_by_text("Denied.", exact=True).wait_for()
                assert sent_lines() == []

                approve_card = send_turn(greet)
                assert sent_lines() == []
                with browser_page.expect_response(lambda r: r.url.endswith("/api/chat_stream")) as approve_info:
                    approve_card.get_by_role("button", name="Allow once").click()
                approve_resp = approve_info.value
                assert approve_resp.status == 200, f"Allow once failed (HTTP {approve_resp.status}): {approve_resp.text()}"
                approve_card.get_by_text("Approved.", exact=True).wait_for()
                assert sent_lines() == ["greet Eve"]
            finally:
                browser.close()
    finally:
        app.close()
        provider.close()
