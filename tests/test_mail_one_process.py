"""Mail work runs inside Theseus, on its own threads (issues #107 and #112).

A provider that stops answering may hold up the request that needs it and
nothing else. The agent's mail tools are connected in memory instead of
running in a process of their own.
"""

import asyncio
import threading
from contextvars import ContextVar

import httpx
import pytest

pytest.importorskip("mcp")

from fastapi import FastAPI

import mcp_servers.email_server as es
from routes.email import email_helpers
from routes.email import email_routes as er
from src import builtin_mcp, mail_workers
from src.email_imap import ImapSession
from src.execution.errors import ErrorCode
from src.mail.contract import Message, mail_error
from src.mcp_manager import McpManager
from tests.helpers.fake_imap_server import FakeImapServer, simple_message
from tests.helpers.mail_accounts import (
    account_row, agent_tool, finish_refreshes, install, list_folder, mail_routes,
)

WAIT = 10


class SilentProvider:
    """Stands in for opening a connection to a server that never answers. Each
    attempt is recorded and then held until ``release``."""

    def __init__(self):
        self.waiting = threading.Semaphore(0)
        self.release = threading.Event()
        self.attempts = []

    def __call__(self, account=None, *_args, **kwargs):
        self.attempts.append((account, kwargs.get("owner"), threading.current_thread().name))
        self.waiting.release()
        self.release.wait(WAIT)
        raise TimeoutError("no answer")

    async def reached(self, count=1):
        """Wait on the event loop, which must therefore still be running."""
        for _ in range(count):
            assert await asyncio.to_thread(self.waiting.acquire, timeout=WAIT), "the provider was not contacted"


@pytest.fixture
def provider():
    silent = SilentProvider()
    yield silent
    silent.release.set()


@pytest.fixture
def app(monkeypatch, tmp_path, provider):
    install(monkeypatch, tmp_path, account_row())
    monkeypatch.setattr(er, "_assert_owns_account", lambda *a, **k: None)
    # Lists, folders and search are already in the mail server.
    monkeypatch.setattr("routes.email.email_helpers._imap_session", provider)
    monkeypatch.setattr("src.mail.server.connections.open_imap", provider)
    application = FastAPI()
    application.include_router(er.setup_email_routes())
    for name in ("require_email_read", "require_email_draft", "require_email_send",
                 "require_email_browser_session", "require_email_browser_session_owner"):
        application.dependency_overrides[getattr(er, name)] = lambda: "alice"

    @application.get("/other")
    async def other():
        return {"ok": True}

    return application


_SELECTED = {"messages": [{"uid": "1"}]}


@pytest.mark.parametrize("method,path,body", [
    # The 18 handlers of issue #112.
    ("POST", "/mark-read/1", None),
    ("POST", "/mark-unread/1", None),
    ("POST", "/flag/1", None),
    ("POST", "/mark-answered/1", None),
    ("POST", "/clear-answered/1", None),
    ("POST", "/move/1?dest=Archive", None),
    ("DELETE", "/delete/1", None),
    ("DELETE", "/delete-permanent/1", None),
    ("DELETE", "/odysseus/reminders", None),
    ("GET", "/attachments/1", None),
    ("GET", "/attachment/1/0", None),
    ("GET", "/attachments-download/1", None),
    ("POST", "/attachments-download-bulk", _SELECTED),
    ("POST", "/messages-download-bulk", _SELECTED),
    ("GET", "/inline-image/1?cid=x", None),
    ("POST", "/attachment-path/1/0", None),
    ("POST", "/compose-from-attachment/1/0", None),
    ("GET", "/resolve-contact?name=bob", None),
    # These did not block the loop, but used the threads other features need.
    ("GET", "/list", None),
    ("GET", "/read/1", None),
    ("GET", "/folders", None),
    ("GET", "/search?q=bob", None),
    ("POST", "/archive/1", None),
    ("POST", "/delete-bulk", {"uids": ["1"]}),
    ("POST", "/unsubscribe/cleanup", {"uids": ["1"], "action": "delete"}),
    ("POST", "/attachment-as-doc/1/0", None),
])
async def test_a_silent_provider_holds_up_only_its_own_request(app, provider, method, path, body):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=None) as client:
        mail = asyncio.create_task(client.request(method, "/api/email" + path, json=body))
        await provider.reached()
        assert (await client.get("/other")).json() == {"ok": True}
        assert not mail.done()
        provider.release.set()
        await mail
    assert provider.attempts[0][2].startswith("mail")


async def test_a_silent_mailbox_does_not_hold_up_another_ones_pooled_connection(app, provider, monkeypatch):
    """The health check of a pooled connection is not made under the pool's lock."""
    class Connection:
        def __init__(self, account):
            self.account = account

        def noop(self):
            if self.account == "slow":
                provider(self.account)

        def logout(self):
            pass

    monkeypatch.setattr("routes.email.email_helpers._imap_session", lambda account, owner="": Connection(account))

    def use(account):
        with email_helpers._imap(account, owner="alice") as conn:
            return conn.account

    assert use("slow") == "slow"
    slow = asyncio.create_task(mail_workers.run_mail(use, "slow"))
    await provider.reached()
    assert await asyncio.wait_for(mail_workers.run_mail(use, "quick"), WAIT) == "quick"
    assert not slow.done()
    provider.release.set()
    assert await slow == "slow"  # replaced by a fresh connection


# ── The pool ──


async def test_the_pool_follows_its_setting_and_keeps_context(monkeypatch):
    size = {"mail_worker_threads": 1}
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: size.get(key, default))
    user = ContextVar("user")
    user.set("alice")
    first, second = threading.Event(), threading.Event()

    def hold(started):
        started.set()
        release.wait(WAIT)
        return user.get()

    release = threading.Event()
    try:
        tasks = [asyncio.create_task(mail_workers.run_mail(hold, e)) for e in (first, second)]
        assert await asyncio.to_thread(first.wait, WAIT)
        assert not second.is_set()  # one thread, and it is busy
        size["mail_worker_threads"] = 2
        assert await asyncio.wait_for(mail_workers.run_mail(user.get), WAIT) == "alice"
    finally:
        release.set()
    assert await asyncio.gather(*tasks) == ["alice", "alice"]


@pytest.mark.parametrize("value,expected", [("x", 16), (None, 16), (0, 1), (10**6, 256), ("4", 4)])
def test_the_pool_size_is_bounded(monkeypatch, value, expected):
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: value)
    assert mail_workers.worker_threads() == expected


# ── The agent's tools ──


def _account(owner):
    return {
        "id": f"{owner}-id", "name": "Work", "is_default": 1, "enabled": 1, "owner": owner,
        "imap_host": f"{owner}.example", "imap_port": 993, "imap_user": f"{owner}@x.example",
        "imap_password": "", "imap_starttls": 0, "smtp_host": "", "smtp_port": 465, "smtp_security": "ssl",
        "smtp_user": "", "smtp_password": "", "from_address": f"{owner}@x.example",
    }


@pytest.fixture
async def manager(monkeypatch, tmp_path):
    """A manager with the built-in mail server connected, as at startup."""
    def no_process(*_a, **_k):
        raise AssertionError("a separate mail process was started")

    monkeypatch.setattr("mcp.client.stdio.stdio_client", no_process)
    install(monkeypatch, tmp_path, _account("alice"), _account("bob"))
    monkeypatch.setattr(es, "_fixture_email_enabled", lambda: False)
    value = McpManager()
    monkeypatch.setattr(value, "_load_server_dispatch_policy", lambda server_id: (True, set()))
    assert await value.connect_server(**builtin_mcp.builtin_connect_arguments("email"))
    yield value
    await value.disconnect_all()


def _call(manager, tool, owner="alice", **arguments):
    return manager.call_tool(f"mcp__email__{tool}", {**arguments, es._MCP_OWNER_ARG: owner})


async def test_a_silent_provider_holds_up_only_the_agents_call(manager, provider, monkeypatch):
    monkeypatch.setattr("src.mail.server.connections.open_imap", provider)
    slow = asyncio.create_task(_call(manager, "read_email", uid="1"))
    await provider.reached()
    # Neither the loop nor another call on the same connection waits.
    accounts = await asyncio.wait_for(_call(manager, "list_email_accounts"), WAIT)
    assert "alice@x.example" in accounts["stdout"]
    assert not slow.done()
    provider.release.set()
    assert "timed out" in str(await slow)


async def test_two_users_calls_at_the_same_time_stay_separate(manager, monkeypatch):
    together = threading.Barrier(2)

    def connect(config, _timeout=None):
        together.wait(WAIT)  # both calls are now running
        raise mail_error(ErrorCode.UNAVAILABLE, "mailbox of " + config["imap_user"])

    monkeypatch.setattr("src.mail.server.connections.open_imap", connect)
    alice, bob = await asyncio.gather(
        _call(manager, "read_email", "alice", uid="1"), _call(manager, "read_email", "bob", uid="1"))
    assert "alice@x.example" in str(alice) and "bob" not in str(alice)
    assert "bob@x.example" in str(bob) and "alice" not in str(bob)


async def test_a_call_without_an_owner_is_refused(manager):
    result = await manager.call_tool("mcp__email__list_emails", {})
    assert "requires an authenticated owner" in str(result)


async def test_a_disabled_tool_does_not_run(manager, monkeypatch):
    ran = []
    monkeypatch.setattr(es, "_run_tool", lambda name, arguments: ran.append(name))
    monkeypatch.setattr(manager, "_load_server_dispatch_policy", lambda server_id: (True, {"delete_email"}))
    result = await _call(manager, "delete_email", uid="1")
    assert result == {"error": "MCP tool is disabled: mcp__email__delete_email", "exit_code": 1}
    assert ran == []


async def test_a_call_timeout_ends_the_wait_and_later_calls_still_work(manager, provider, monkeypatch):
    monkeypatch.setattr("src.mail.server.connections.open_imap", provider)
    monkeypatch.setattr("src.mcp_manager.mcp_call_timeout", lambda: 0.05)
    result = await _call(manager, "read_email", uid="1")
    assert "timed out" in result["error"] and "not repeated" in result["error"]
    monkeypatch.setattr("src.mcp_manager.mcp_call_timeout", lambda: None)
    assert (await _call(manager, "list_email_accounts"))["exit_code"] == 0


async def test_an_approval_given_before_a_reconnect_is_not_used_after_it(manager, monkeypatch):
    from src import tool_execution
    from src.agent_runtime.authority import OperationGrant, RequestAuthority
    from src.tool_approvals import ToolApprovalStore
    from src.tool_capabilities import ToolRunSecurityContext, capabilities_for_action
    from src.tool_types import ToolBlock

    ran = []
    monkeypatch.setattr(es, "_delete_email", lambda uid, *a, **k: ran.append((es._current_owner(), uid)) or True)
    monkeypatch.setattr(tool_execution, "get_mcp_manager", lambda: manager)
    monkeypatch.setattr(tool_execution, "_owner_is_admin", lambda owner: True)
    tool, content = "delete_email", '{"uid": "7"}'

    def approve():
        authority = RequestAuthority("request", "alice", "s", "", (OperationGrant(tool),))
        store = ToolApprovalStore()
        pending = store.create(
            owner="alice", session_id="s", origin_run_id="run", tool_name=tool, content=content, workspace=None,
            request_authority=authority, external_untrusted_context_seen=True,
            capabilities=capabilities_for_action(tool, content))
        return authority, store.consume(pending.approval_id, decision="approve", owner="alice", session_id="s")

    async def run(authority, exact):
        _, result = await tool_execution.execute_tool_block(
            ToolBlock(tool, content), owner="alice", session_id="s", request_authority=authority,
            exact_approval=exact, security_context=ToolRunSecurityContext(external_untrusted_context_seen=True))
        return result

    before = approve()
    assert await manager._reconnect_builtin("email")
    assert (await run(*before))["failure_kind"] == "resource_identity_denied"
    assert ran == []
    # Approved again on the new connection, it runs once, as the right user.
    assert (await run(*approve()))["exit_code"] == 0
    assert ran == [("alice", "7")]


async def test_a_connection_opened_by_one_task_is_closed_by_another(manager):
    """A reconnect happens in the request whose call failed, which then ends."""
    assert await asyncio.create_task(manager._reconnect_builtin("email"))
    assert (await _call(manager, "list_email_accounts"))["exit_code"] == 0
    owner = manager._owner_tasks["email"]
    await asyncio.create_task(manager.disconnect_server("email"))
    assert owner.done() and owner.exception() is None
    assert "email" not in manager._sessions


async def test_a_server_that_fails_to_start_is_reported(monkeypatch):
    from mcp.server import Server

    broken = Server("broken")  # has no tools to list
    value = McpManager()
    assert not await value.connect_server("email", "Mail", "in_process", in_process_server=broken)
    assert value.get_server_status("email")["status"] == "error"
    assert "email" not in value._sessions
    # A configured server cannot ask for this transport.
    assert not await value.connect_server("user", "User", "in_process", command="os")


# ── Recent lists ──


def test_a_list_read_before_a_change_is_not_kept_after_it(monkeypatch, tmp_path):
    """The change ends while the mail server's older answer is under way."""
    with FakeImapServer() as server:
        server.add_message("INBOX", simple_message("hello"), uid=1)
        install(monkeypatch, tmp_path, account_row(server))
        routes, fetch = mail_routes(), ImapSession.try_fetch

        def read_meanwhile(session, *args, **kwargs):
            answer = fetch(session, *args, **kwargs)
            monkeypatch.setattr(ImapSession, "try_fetch", fetch)
            assert agent_tool("mark_email_read", uid="1").startswith("Marked")
            return answer

        monkeypatch.setattr(ImapSession, "try_fetch", read_meanwhile)
        assert [e["is_read"] for e in list_folder(routes)["emails"]] == [False]
        assert [e["is_read"] for e in list_folder(routes)["emails"]] == [True]
        finish_refreshes()


@pytest.mark.parametrize("tool,arguments", [
    ("send_email", {"to": "b@x.example", "subject": "s", "body": "b"}),
    ("reply_to_email", {"uid": "1", "body": "b"}),
    ("unsubscribe_email", {"uid": "1"}),
    ("archive_email", {"uid": "1"}),
    ("delete_email", {"uid": "1"}),
    ("mark_email_read", {"uid": "1"}),
    ("manage_email_state", {"uid": "1", "action": "favorite"}),
    ("bulk_email", {"uids": ["1"], "action": "archive"}),
    ("block_sender", {"uids": ["1"]}),
])
async def test_every_changing_tool_refreshes_the_web_lists_even_when_it_fails(monkeypatch, tool, arguments):
    """A failed change may have been made in part."""
    refreshed = []
    monkeypatch.setattr("src.mail.interface.forget_lists", lambda *_a: refreshed.append(tool))
    monkeypatch.setattr(es, "_read_accounts_from_db", lambda: [_account("alice")])

    def unreachable(*_a, **_k):
        raise ConnectionError("connection lost")

    async def original(*_a, **_k):
        return Message("1", "INBOX", from_address="b@x.example")

    monkeypatch.setattr(es, "_original_for_reply", original)

    monkeypatch.setattr(es, "_imap_connect", unreachable)
    monkeypatch.setattr(es, "_smtp_connect", unreachable)
    monkeypatch.setattr(es, "_read_agent_email_confirm_setting", lambda: False)
    await es.call_tool(tool, {**arguments, es._MCP_OWNER_ARG: "alice"})
    assert refreshed == [tool]
    await es.call_tool("list_email_accounts", {es._MCP_OWNER_ARG: "alice"})
    assert refreshed == [tool]


# ── Files written from several threads ──


def test_an_attachment_being_sent_is_not_rewritten_in_place(tmp_path):
    from src.email_mime import write_attachment

    name = "n" * 251 + ".pdf"  # the longest name most systems allow
    target = write_attachment(tmp_path / "folder", name, b"first version")
    with open(target, "rb") as being_sent:
        assert write_attachment(tmp_path / "folder", name, b"second") == target
        assert being_sent.read() == b"first version"
    assert target.read_bytes() == b"second"
    assert [p.name for p in target.parent.iterdir()] == [target.name]


@pytest.mark.parametrize("name", ["..", ".", "../outside.txt", "/tmp/outside.txt", "link.txt"])
def test_an_attachment_cannot_leave_its_folder(tmp_path, name):
    from src.email_mime import write_attachment

    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "link.txt").symlink_to(tmp_path / "outside.txt")
    with pytest.raises(ValueError):
        write_attachment(folder, name, b"x")
    assert not (tmp_path / "outside.txt").exists()


def test_senders_blocked_at_the_same_time_are_all_kept(monkeypatch, tmp_path):
    monkeypatch.setattr(es, "DATA_DIR", tmp_path)
    monkeypatch.setattr(es, "_current_owner", lambda: "alice")
    names = [f"s{i}@x.example" for i in range(20)]
    threads = [threading.Thread(target=es._add_blocked_sender, args=(name,)) for name in names]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
    entries = es._blocked_senders_payload()["owners"]["alice"]
    assert sorted(e["sender"] for e in entries) == sorted(names)
