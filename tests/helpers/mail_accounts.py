"""Mail accounts on a ``FakeImapServer``, for tests that go through the mail
interface. The accounts, the connection pool, the saved rows and the recent
lists are the real ones; only the account table and the paths are replaced."""

from __future__ import annotations

import asyncio
import re
import sqlite3
import threading
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from src.mail.contract import ListRequest, Message, agent_caller
from src.mail.server import accounts, connections, index, lists, opened, outbox, recent


def account_row(server=None, **fields) -> dict:
    """An account the way the database stores it, on ``server`` if given."""
    row = {
        "id": "acct", "name": "Work", "is_default": True, "enabled": True, "owner": "alice",
        "imap_host": "", "imap_port": 143, "imap_user": "alice@example.com", "imap_password": "",
        "imap_starttls": False, "smtp_host": "", "smtp_port": 465, "smtp_security": "ssl",
        "smtp_user": "", "smtp_password": "", "from_address": "alice@example.com",
    }
    if server is not None:
        row.update(imap_host="127.0.0.1", imap_port=server.port, imap_user=server.user,
                   imap_password=server.password, from_address=server.user)
    return {**row, **fields}


def use_accounts(monkeypatch, *rows) -> None:
    """Use only these accounts. ``rows`` may be changed afterwards: each
    lookup copies them."""
    def found() -> list[dict]:
        return [{**dict.fromkeys(accounts._ROW_FIELDS), **row} for row in rows]

    def listed(owner: str) -> list:
        return [accounts._answer(SimpleNamespace(**row)) for row in found() if not owner or accounts.visible_to(row, owner)]

    monkeypatch.setattr(accounts, "enabled_rows", lambda: [row for row in found() if row["enabled"] is not False])
    monkeypatch.setattr(accounts, "list_accounts", listed)
    monkeypatch.setattr(accounts, "all_ids", lambda: {row["id"] for row in rows})
    monkeypatch.setattr(accounts, "owner_of", lambda account_id: next(
        (row["owner"] or "" for row in found() if row["id"] == account_id), None))


def install(monkeypatch, tmp_path, *rows) -> Path:
    """Use only these accounts and a new mail database, whose path is returned.
    ``rows`` may be changed afterwards."""
    from routes.email import email_helpers, email_pollers, email_routes

    database = tmp_path / "scheduled.db"
    # The fake server listens on loopback: opt in the way a LAN deployment does.
    monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
    monkeypatch.delenv("EMAIL_LIST_CACHE_TTL_SECONDS", raising=False)
    monkeypatch.setattr("src.constants.SCHEDULED_EMAILS_DB", str(database))
    for module in (email_helpers, email_routes, email_pollers):
        monkeypatch.setattr(module, "SCHEDULED_DB", database)
    use_accounts(monkeypatch, *rows)
    monkeypatch.setattr(email_routes, "_start_poller", lambda: None)
    email_helpers._init_scheduled_db()
    prepare_tables(database)
    recent.clear()
    opened.clear()
    connections.drop()
    return database


def prepare_tables(database) -> None:
    """Make the tables of the outbox and of the saved rows, which mail
    otherwise does at its first use of them."""
    with sqlite3.connect(database) as db:
        outbox.prepare(db)
        index.prepare(db)


def serve(monkeypatch, server, database, **fields) -> None:
    """Give one user an account on ``server`` and keep the rest of the test's
    set-up. ``database`` is the mail database that the test made."""
    monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
    monkeypatch.setattr("src.constants.SCHEDULED_EMAILS_DB", str(database))
    use_accounts(monkeypatch, account_row(server, **{"id": "acct-alice", "from_address": "alice@example.com", **fields}))
    recent.clear()
    opened.clear()
    connections.drop()


def set_approval(monkeypatch, needed: bool) -> None:
    """Whether mail that the agent sends waits for the user."""
    from src import settings

    real = settings.get_setting
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: (
        needed if key == "agent_email_confirm" else real(key, default)))


def queue_row(database, entry_id: str, **fields) -> None:
    """A message that is due, as an older version of Theseus wrote it."""
    row = {"id": entry_id, "to_addr": "bob@example.com", "subject": "Subject", "body": "Body", "attachments": "[]",
           "send_at": "2000-01-01T00:00:00", "created_at": "1999-12-31T00:00:00", "account_id": "acct",
           "owner": "alice", **fields}
    with sqlite3.connect(database) as db:
        db.execute(f"INSERT INTO scheduled_emails ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                   list(row.values()))


def use_session(monkeypatch, session) -> None:
    """Answer every mailbox with ``session``, a stand-in for an ``ImapSession``."""
    monkeypatch.setattr(lists.Mailbox, "session", lambda _self: nullcontext(session))


def finish_refreshes() -> None:
    """Wait for list refreshes that still run: they would write into the next
    test's database."""
    for thread in threading.enumerate():
        if thread.name == "email-list-refresh":
            thread.join(timeout=10)
    recent.clear()
    opened.clear()
    connections.drop()


# ── Saved rows ──

ALICE = index.Box("alice", "acct")


def save_rows(folder: str, *rows: dict, box: index.Box = ALICE) -> None:
    """Save rows as a list from the mail server would. A row is the fields of
    a ``Message``."""
    index.save(box, [Message(**{"folder": folder, "message_id": "", **row}) for row in rows])


def saved_rows(folder: str = "INBOX", box: index.Box = ALICE, **request) -> list[Message]:
    return index.page(box, ListRequest(folder=folder, limit=1000, **request))[0]


def mail_routes() -> dict:
    """The mail route handlers by name, run to their end when called."""
    from routes.email import email_routes

    def runner(endpoint):
        def call(*args, **kwargs):
            result = endpoint(*args, **kwargs)
            return asyncio.run(result) if asyncio.iscoroutine(result) else result
        return call

    return {getattr(route, "name", ""): runner(route.endpoint) for route in email_routes.setup_email_routes().routes}


def list_folder(routes: dict, **parameters) -> dict:
    """``GET /api/email/list`` with the browser's defaults."""
    return routes["list_emails"](**{
        "folder": "INBOX", "limit": 50, "offset": 0, "filter": "all", "from_addr": None, "account_id": "acct",
        "has_attachments": 0, "date_from": None, "date_to": None, "cached_only": 0, "refresh": 0, "owner": "alice",
        **parameters})


def agent_tool(name: str, owner: str = "alice", **arguments) -> str:
    """What the agent's mail tool ``name`` tells the model."""
    import mcp_servers.email_server as email_server

    result = asyncio.run(email_server.call_tool(name, {**arguments, email_server._MCP_OWNER_ARG: owner}))
    return "\n".join(item.text for item in result)


def agent_call(function, *args, owner: str = "alice", tool: str = "read_email", **kwargs):
    """Run one of the agent's mail functions as ``tool`` would for ``owner``."""
    return asyncio.run(function(agent_caller(owner, tool), *args, **kwargs))


def listed(text: str, field: str = "UID") -> list[str]:
    """One field of each message in a list or search answer of the agent."""
    pattern = r"^\d+\. \*\*(.*)\*\*$" if field == "Subject" else rf"^\s*{field}:\s*(.*)$"
    return re.findall(pattern, text, re.M)
