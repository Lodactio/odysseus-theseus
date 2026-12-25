"""Regression tests for IMAP connection leak fixes.

Whatever breaks on a connection, it is closed and not kept for the next caller.
"""

import asyncio
import imaplib
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="odysseus-imap-leak-fixes-"))
os.environ.setdefault("DATA_DIR", str(_TMP))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_TMP / 'app.db'}")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


# ── Reply context ─────────────────────────────────────────────────────────────

@pytest.fixture
def opened(monkeypatch, tmp_path):
    """A mailbox with one message, and what was opened and closed on it."""
    from src.mail.server import connections
    from tests.helpers.fake_imap_server import FakeImapServer, simple_message
    from tests.helpers.mail_accounts import account_row, install

    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda owner: False)
    with FakeImapServer() as server:
        server.add_message("INBOX", simple_message("Hello", sender="Known <known@example.com>"))
        install(monkeypatch, tmp_path, account_row(server))
        opened, closed, as_session, hang_up = [], [], connections.as_session, connections.hang_up
        monkeypatch.setattr(connections, "as_session", lambda *a: opened.append(as_session(*a)) or opened[-1])
        monkeypatch.setattr(connections, "hang_up", lambda one: closed.append(one) or hang_up(one))
        yield opened, closed


def _boom(*a, **kw):
    raise RuntimeError("simulated IMAP failure")


def test_sender_context_is_empty_and_closes_what_broke(opened, monkeypatch):
    from routes.email import email_helpers
    from src.email_imap import ImapSession

    monkeypatch.setattr(ImapSession, "try_select", _boom)
    assert asyncio.run(email_helpers._fetch_sender_thread_context("known@example.com", owner="alice")) == ""
    was_opened, was_closed = opened
    assert was_opened and was_closed == was_opened


def test_sender_context_is_empty_when_the_server_cannot_be_reached(opened, monkeypatch):
    from routes.email import email_helpers
    from src.mail.server import connections

    def refuse(*a, **kw):
        raise ConnectionRefusedError("cannot connect")

    monkeypatch.setattr(connections, "open_imap", refuse)
    assert asyncio.run(email_helpers._fetch_sender_thread_context("known@example.com", owner="alice")) == ""


def test_search_context_is_empty_and_closes_what_broke(opened, monkeypatch):
    from routes.email import email_helpers
    from src.email_imap import ImapSession

    real = ImapSession.search_terms

    def search(self, terms, **kwargs):
        return _boom() if "Project Alpha" in str(terms) else real(self, terms, **kwargs)

    monkeypatch.setattr(ImapSession, "search_terms", search)
    snippets, terms = asyncio.run(email_helpers._pre_retrieve_context(
        body="Project Alpha update", sender="Known Sender <known@example.com>", owner="alice"))
    assert (snippets, terms) == ([], ["Project Alpha"])
    was_opened, was_closed = opened
    assert was_closed and was_closed == was_opened


@pytest.mark.asyncio
async def test_the_mail_scan_reports_a_mailbox_that_broke_and_closes_it(opened, monkeypatch):
    from routes.email import email_pollers
    from src.email_imap import ImapSession

    monkeypatch.setattr(ImapSession, "try_search", _boom)
    monkeypatch.setattr(email_pollers, "_load_settings", lambda: {"email_auto_summarize": True})
    result = await email_pollers._auto_summarize_pass_single(account_id="acct")
    assert result.startswith("Error:")
    was_opened, was_closed = opened
    assert was_opened and was_closed == was_opened


# ── email_server ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tool,arguments,step", [
    ("list_emails", {}, "try_select"),
    ("list_emails", {}, "try_search"),
    ("read_email", {"uid": "1"}, "try_select"),
    ("read_email", {"uid": "1"}, "try_fetch"),
    ("reply_to_email", {"uid": "1", "body": "hi"}, "try_select"),
    ("download_attachment", {"uid": "1", "index": 0}, "try_select"),
])
def test_a_tool_that_breaks_closes_its_connection(monkeypatch, tmp_path, tool, arguments, step):
    from src.email_imap import ImapSession
    from src.mail.server import connections
    from tests.helpers.fake_imap_server import FakeImapServer
    from tests.helpers.mail_accounts import account_row, agent_tool, install

    def broken(*_args, **_kwargs):
        raise RuntimeError("simulated failure")

    with FakeImapServer() as server:
        install(monkeypatch, tmp_path, account_row(server))
        monkeypatch.setattr(ImapSession, step, broken)
        opened, closed, as_session, hang_up = [], [], connections.as_session, connections.hang_up
        monkeypatch.setattr(connections, "as_session", lambda *a: opened.append(as_session(*a)) or opened[-1])
        monkeypatch.setattr(connections, "hang_up", lambda one: closed.append(one) or hang_up(one))
        assert "simulated failure" in agent_tool(tool, **arguments)
        assert len(opened) == 1 and closed == opened


# ── A connection that cannot be used (#3174) ──────────────────────────────────
# The cases above break after the login. Here the connection itself fails (a
# wrong password, a refused STARTTLS), and its open socket must be closed.


@pytest.mark.parametrize("starttls, step", [(False, "login"), (True, "starttls")])
def test_imap_connection_is_closed_when_it_cannot_be_used(monkeypatch, starttls, step):
    from src import email_imap
    from src.mail.server import connections

    conn = MagicMock()
    getattr(conn, step).side_effect = imaplib.IMAP4.error("refused")
    monkeypatch.setattr(email_imap, "PolicyIMAP4" if starttls else "PolicyIMAP4_SSL", lambda *a, **kw: conn)

    with pytest.raises(imaplib.IMAP4.error, match="refused"):
        connections.open_imap({
            "imap_host": "imap.example.com", "imap_port": 143 if starttls else 993, "imap_starttls": starttls,
            "imap_user": "user@example.com", "imap_password": "wrong",
        })
    conn.shutdown.assert_called_once()


def _cfg_smtp(security):
    return {
        "smtp_host": "smtp.example.com",
        "smtp_port": 587 if security == "starttls" else 465,
        "smtp_security": security, "smtp_user": "user@example.com",
        "smtp_password": "wrong", "account_name": "test",
    }


@pytest.mark.parametrize("security, step", [("ssl", "login"), ("starttls", "starttls")])
def test_smtp_connection_is_closed_when_it_cannot_be_used(monkeypatch, security, step):
    from src import email_imap
    from src.mail.server import connections

    conn = MagicMock()
    getattr(conn, step).side_effect = Exception("refused")
    monkeypatch.setattr(email_imap, "PolicySMTP_SSL" if security == "ssl" else "PolicySMTP", lambda *a, **kw: conn)

    with pytest.raises(Exception, match="refused"):
        connections.open_smtp(_cfg_smtp(security))
    conn.close.assert_called_once()
