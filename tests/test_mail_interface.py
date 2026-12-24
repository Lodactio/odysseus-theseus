"""The mail interface: who may do what, whose accounts, how much at once, and
the Google sign-in that keeps a connection working."""
import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.database import Base, EmailAccount
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import contract, interface
from src.mail.server import accounts, connections, google, user_data
from src.mail.server.slots import Slots
from src.secret_storage import decrypt, encrypt

WAIT = 10  # seconds to wait for something that should happen at once


@pytest.fixture
def db(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/app.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr("core.database.SessionLocal", sessions)
    monkeypatch.setattr("src.constants.SCHEDULED_EMAILS_DB", str(tmp_path / "scheduled.db"))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    yield sessions
    engine.dispose()


def _add(db, account_id, owner="alice", **fields):
    values = {"name": account_id, "is_default": False, "enabled": True, "imap_host": "imap.example",
              "imap_user": f"{account_id}@x.example", "imap_password": encrypt("pw"), **fields}
    with db.begin() as session:
        session.add(EmailAccount(id=account_id, owner=owner, **values))


def _get(db, account_id):
    with db() as session:
        return session.get(EmailAccount, account_id)


def _settings(monkeypatch, **values):
    from src import settings

    saved = settings.get_setting
    monkeypatch.setattr(settings, "get_setting",
                        lambda key, *rest: values[key] if key in values else saved(key, *rest))


# ── Who may do what ──


def test_an_agent_can_never_approve_and_gets_only_what_its_tool_needs():
    for tool in contract.AGENT_TOOL_PERMISSIONS:
        caller = contract.agent_caller("alice", tool)
        assert contract.APPROVE not in caller.permissions
        assert contract.MANAGE_ACCOUNTS not in caller.permissions
        assert contract.agent_may_run(caller, tool)
    reading = contract.agent_caller("alice", "read_email")
    assert not contract.agent_may_run(reading, "send_email")
    assert contract.agent_caller("alice", "something_else").permissions == frozenset()


def test_every_mail_tool_has_its_permissions_listed():
    es = pytest.importorskip("mcp_servers.email_server")
    assert {tool.name for tool in asyncio.run(es.list_tools())} == set(contract.AGENT_TOOL_PERMISSIONS)


@pytest.mark.parametrize("scopes,allowed", [
    (["email:read"], {contract.READ}),
    (["email:draft", "chat"], {contract.DRAFT}),
    (["email:read", "email:send"], {contract.READ, contract.SEND}),
    ([], set()),
])
def test_an_api_token_gets_its_email_scopes(scopes, allowed):
    assert contract.token_caller("alice", scopes).permissions == allowed


def test_a_caller_without_the_permission_is_refused(db):
    _add(db, "a")
    for call in (
        lambda c: interface.remove_account(c, "a"),
        lambda c: interface.set_default_account(c, "a"),
        lambda c: interface.start_google_sign_in(c, "a", "http://x"),
        lambda c: interface.rename_user(c, "alice", "bob"),
        lambda c: interface.remove_user(c, "alice"),
        lambda c: asyncio.run(interface.add_account(c, {"name": "x"})),
    ):
        for caller in (contract.agent_caller("alice", "send_email"), contract.token_caller("alice", ["email:read"]),
                       contract.task_caller("alice")):
            with pytest.raises(ExecutionError) as refused:
                call(caller)
            assert refused.value.code == ErrorCode.NOT_ALLOWED
    assert _get(db, "a").owner == "alice"


def test_a_caller_without_a_user_is_refused_while_sign_in_is_on(db):
    _add(db, "a")
    with pytest.raises(ExecutionError) as refused:
        interface.list_accounts(contract.app_caller(""))
    assert refused.value.code == ErrorCode.NEEDS_SIGN_IN


async def test_the_agents_mail_tools_check_the_caller(monkeypatch):
    es = pytest.importorskip("mcp_servers.email_server")
    monkeypatch.setattr(es, "_run_tool", lambda *a: pytest.fail("the tool ran"))
    answer = await es.call_tool("send_email", {
        "to": "bob@x.example", es._MCP_OWNER_ARG: "alice",
        es._MCP_CALLER_ARG: contract.agent_caller("alice", "read_email").to_dict()})
    assert "not allowed" in answer[0].text.lower()


# ── Whose account ──


@pytest.mark.parametrize("account_id", ["bobs", "missing", "off"])
def test_a_named_account_is_refused_and_never_replaced_by_the_default(db, monkeypatch, account_id):
    monkeypatch.setenv("IMAP_USER", "shared@x.example")
    monkeypatch.setenv("IMAP_PASSWORD", "shared")
    _add(db, "mine", is_default=True)
    _add(db, "off", enabled=False)
    _add(db, "bobs", owner="bob")
    with pytest.raises(ExecutionError) as refused:
        accounts.config_for("alice", account_id)
    assert refused.value.detail == contract.ACCOUNT_NOT_FOUND
    assert accounts.config_for("alice")["account_id"] == "mine"


def test_a_signed_in_user_never_gets_the_shared_environment_account(db, monkeypatch):
    monkeypatch.setenv("IMAP_USER", "shared@x.example")
    monkeypatch.setenv("IMAP_PASSWORD", "shared")
    for auth in ("true", "false"):
        monkeypatch.setenv("AUTH_ENABLED", auth)
        with pytest.raises(ExecutionError):
            accounts.config_for("alice")
    assert accounts.config_for("")["imap_user"] == "shared@x.example"  # sign-in is off, no user


async def test_the_account_list_has_no_passwords(db):
    _add(db, "a", oauth_access_token=encrypt("secret-token"))
    (account,) = interface.list_accounts(contract.app_caller("ALICE"))
    assert account.has_imap_password
    assert "secret-token" not in str(account.to_dict()) and "pw" not in account.to_dict().values()


# ── Renaming and removing a user ──


def _defaults(db):
    with db() as session:
        return {row.id: (row.owner, row.is_default) for row in session.query(EmailAccount)}


def test_a_rename_can_be_taken_back_exactly(db):
    app = contract.app_caller("admin")
    _add(db, "a1", is_default=True)
    _add(db, "a2")
    _add(db, "other", owner="carol", is_default=True)
    before = _defaults(db)
    receipt = interface.rename_user(app, "Alice", "bob")
    assert _defaults(db) == {**before, "a1": ("bob", True), "a2": ("bob", False)}
    interface.undo_rename_user(app, receipt)
    assert _defaults(db) == before


def test_a_rename_that_fails_changes_nothing(db, monkeypatch):
    _add(db, "a1", is_default=True)
    before = _defaults(db)
    moved = []
    monkeypatch.setattr(user_data, "rename_scheduled", lambda old, new, *a: moved.append((old, new)) or 0)
    monkeypatch.setattr(accounts, "lock", lambda *a: (_ for _ in ()).throw(RuntimeError("database is busy")))
    with pytest.raises(RuntimeError):
        interface.rename_user(contract.app_caller("admin"), "alice", "bob")
    assert _defaults(db) == before
    assert not moved or moved == [("alice", "bob"), ("bob", "alice")]


def test_removing_a_user_leaves_the_others(db):
    _add(db, "a1")
    _add(db, "b1", owner="bob")
    assert interface.remove_user(contract.app_caller("admin"), "ALICE") == 1
    assert set(_defaults(db)) == {"b1"}
    assert interface.remove_user(contract.app_caller("admin"), "alice") == 0


# ── Google sign-in ──


@pytest.fixture
def token_server(monkeypatch):
    """Stands in for Google's token address."""
    state = SimpleNamespace(requests=[], status=200, answer={"access_token": "fresh", "expires_in": 3600},
                            before_answer=lambda: None)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            state.requests.append({key: values[0] for key, values in form.items()})
            state.before_answer()
            body = json.dumps(state.answer).encode()
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(google, "_TOKEN_URL", f"http://127.0.0.1:{server.server_port}/token")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "client")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "secret")
    google._last_refresh.clear()
    yield state
    google._last_refresh.clear()
    server.shutdown()
    server.server_close()


def _add_google(db, expires_in=-10):
    _add(db, "g", oauth_provider="google", oauth_access_token=encrypt("stale"),
         oauth_refresh_token=encrypt("refresh"), oauth_token_expiry=str(int(time.time()) + expires_in))


def test_an_expired_token_is_refreshed_and_saved(db, token_server):
    _add_google(db)
    config = accounts.config_for("alice", "g")
    assert google.valid_token("g", config) == "fresh"
    assert token_server.requests == [{"client_id": "client", "client_secret": "secret",
                                      "refresh_token": "refresh", "grant_type": "refresh_token"}]
    row = _get(db, "g")
    assert decrypt(row.oauth_access_token) == "fresh" and row.oauth_access_token != "fresh"
    assert int(row.oauth_token_expiry) > time.time() + 3000
    # The saved one is good now, so Google is not asked again.
    assert google.valid_token("g", accounts.config_for("alice", "g")) == "fresh"
    assert len(token_server.requests) == 1


def _in_parallel(count, func):
    results = []
    start = threading.Barrier(count)

    def run():
        start.wait(WAIT)
        results.append(func())

    threads = [threading.Thread(target=run) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
    return results


@pytest.mark.parametrize("status,expected", [(200, "fresh"), (400, None)])
def test_connections_opened_together_ask_google_once(db, token_server, status, expected):
    _add_google(db)
    token_server.status = status
    # real-wait: gives the other connections time to ask as well
    token_server.before_answer = lambda: time.sleep(0.3)
    config = accounts.config_for("alice", "g")
    assert _in_parallel(4, lambda: google.valid_token("g", config)) == [expected] * 4
    assert len(token_server.requests) == 1


def test_a_refused_refresh_keeps_the_account_as_it_was_and_can_be_tried_again(db, token_server):
    _add_google(db)
    token_server.status = 400
    assert google.refresh_token("g") is None
    assert decrypt(_get(db, "g").oauth_access_token) == "stale"
    token_server.status = 200
    assert google.refresh_token("g") == "fresh"


def test_a_refresh_does_not_overwrite_an_account_connected_again_meanwhile(db, token_server):
    _add_google(db)

    def reconnect():
        with db.begin() as session:
            row = session.get(EmailAccount, "g")
            row.oauth_access_token, row.oauth_refresh_token = encrypt("newer"), encrypt("newer refresh")

    token_server.before_answer = reconnect
    google.refresh_token("g")
    row = _get(db, "g")
    assert (decrypt(row.oauth_access_token), decrypt(row.oauth_refresh_token)) == ("newer", "newer refresh")


# ── How much at once ──


class Mailboxes:
    """Provider connections that do not answer for the ``silent`` account."""

    def __init__(self):
        self.release = threading.Event()
        self.opened = []
        self.reached = threading.Semaphore(0)

    def open_imap(self, config, timeout=None):
        self.opened.append(config["account_id"])
        self.reached.release()
        if config["account_id"] == "silent":
            self.release.wait(30)
            raise TimeoutError("no answer")
        return SimpleNamespace(list_folders=lambda: [((), "/", "INBOX")], noop=lambda: None,
                               shutdown=lambda: None, logout=lambda: None)


@pytest.fixture
def mailboxes(db, monkeypatch):
    provider = Mailboxes()
    monkeypatch.setattr(connections, "SLOTS", Slots(connections.per_account_limit))
    monkeypatch.setattr(connections, "open_imap", provider.open_imap)
    monkeypatch.setattr(connections, "as_session", lambda connection, timeout=None: connection)
    _add(db, "silent", is_default=True)
    _add(db, "healthy", owner="bob", is_default=True)
    yield provider
    provider.release.set()


async def _until(condition):
    for _ in range(WAIT * 100):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen")


async def test_a_healthy_mailbox_answers_while_a_silent_one_has_more_calls_than_threads(mailboxes, monkeypatch):
    _settings(monkeypatch, mail_worker_threads=16, email_connections_per_account=4)
    alice, bob = contract.app_caller("alice"), contract.app_caller("bob")
    # Named or not, it is the same mailbox. An agent's calls count too.
    calls = [asyncio.create_task(interface.list_folders(caller, account_id))
             for _ in range(10) for account_id in ("silent", None)
             for caller in (alice, contract.agent_caller("alice", "read_email"))]
    assert len(calls) == 40
    await _until(lambda: mailboxes.opened.count("silent") == 4)

    started = time.monotonic()
    folders = await asyncio.wait_for(interface.list_folders(bob), WAIT)
    assert [folder.name for folder in folders] == ["INBOX"]
    assert time.monotonic() - started < 2
    assert mailboxes.opened.count("silent") == 4  # the other 36 wait without a thread
    assert not any(call.done() for call in calls)

    mailboxes.release.set()
    answers = await asyncio.wait_for(asyncio.gather(*calls, return_exceptions=True), WAIT)
    assert all(isinstance(answer, TimeoutError) for answer in answers)
    assert connections.SLOTS.running(("account", "silent")) == 0


async def test_work_on_all_of_a_users_mailboxes_waits_only_for_the_busy_one(mailboxes, monkeypatch):
    _settings(monkeypatch, email_connections_per_account=1)
    alice = contract.app_caller("alice")
    first = asyncio.create_task(interface.list_folders(alice, "silent"))
    await _until(lambda: mailboxes.opened == ["silent"])
    entered = threading.Event()

    def every():
        with interface.one_of_many("alice", "silent"):
            entered.set()

    second = asyncio.create_task(interface.run_for_every_mailbox(alice, every))
    await asyncio.sleep(0.1)
    assert not entered.is_set()
    mailboxes.release.set()
    await asyncio.wait_for(second, WAIT)
    assert entered.is_set()
    with pytest.raises(TimeoutError):
        await first


async def test_a_cancelled_call_keeps_its_place_until_its_work_ends(mailboxes, monkeypatch):
    _settings(monkeypatch, email_connections_per_account=1)
    alice, mailbox = contract.app_caller("alice"), ("account", "silent")
    running = asyncio.create_task(interface.list_folders(alice))
    await _until(lambda: mailboxes.opened == ["silent"])
    waiting = asyncio.create_task(interface.list_folders(alice))
    await asyncio.sleep(0.05)
    for call in (waiting, running):
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
    assert connections.SLOTS.running(mailbox) == 1  # its connection is still open
    mailboxes.release.set()
    await _until(lambda: connections.SLOTS.running(mailbox) == 0)
    assert mailboxes.opened == ["silent"]


async def test_places_are_given_in_order_and_follow_the_setting():
    limit = {"value": 1}
    slots = Slots(lambda: limit["value"])
    order = []

    async def work(name):
        await slots.wait("m")
        order.append(name)

    await slots.wait("m")
    tasks = [asyncio.create_task(work(n)) for n in "abc"]
    await asyncio.sleep(0.05)
    assert order == []
    tasks[0].cancel()
    limit["value"] = 2
    slots.release("m")
    await asyncio.wait_for(asyncio.gather(*tasks[1:]), WAIT)
    assert order == ["b", "c"]
    assert slots.running("m") == 2
    slots.release("m")
    slots.release("m")
    assert slots.running("m") == 0 and not slots._waiting


@pytest.mark.parametrize("value,expected", [("x", 4), (None, 4), (0, 1), (10**6, 50), ("7", 7)])
def test_the_connections_setting_is_bounded(monkeypatch, value, expected):
    _settings(monkeypatch, email_connections_per_account=value)
    assert connections.per_account_limit() == expected


# ── Connections kept open ──


class Session:
    def __init__(self):
        self.closed = False
        self.alive = True

    def noop(self):
        if not self.alive:
            raise ConnectionError("gone")

    def shutdown(self):
        self.closed = True

    logout = shutdown


def _use(pool, count, account="a", owner="alice"):
    """Hold ``count`` sessions at once, and return them all."""
    if not count:
        return []
    with pool.lease(account, owner, Session) as session:
        return [session, *_use(pool, count - 1, account, owner)]


def test_a_mailbox_keeps_several_connections_up_to_the_setting(monkeypatch):
    _settings(monkeypatch, email_connections_per_account=3)
    pool = connections.Pool()
    used = _use(pool, 5)
    assert len(set(used)) == 5
    assert pool.idle_count() == 3
    assert sum(session.closed for session in used) == 2
    again = _use(pool, 3)
    assert set(again) == {session for session in used if not session.closed}
    # Another user's request for the same account never gets one of them.
    assert not set(_use(pool, 1, owner="bob")) & set(used)


def test_a_dead_connection_is_replaced(monkeypatch):
    pool = connections.Pool()
    used = _use(pool, 2)
    for session in used:
        session.alive = False
    (fresh,) = _use(pool, 1)
    assert fresh not in used and all(session.closed for session in used)


def test_a_connection_that_failed_is_not_kept():
    pool = connections.Pool()
    with pytest.raises(ValueError):
        with pool.lease("a", "alice", Session) as session:
            raise ValueError
    assert session.closed and pool.idle_count() == 0


def test_dropping_an_account_closes_its_connections():
    pool = connections.Pool()
    (named,), (default,), (other,) = _use(pool, 1), _use(pool, 1, None), _use(pool, 1, "b")
    pool.drop("a", "alice")
    assert named.closed and default.closed and not other.closed
    pool.drop()
    assert other.closed
