"""Regression: the sig-learner and daily-brief IMAP reads address messages by
UID, not by sequence number.

Sequence numbers shift whenever messages are expunged; UIDs are persistent
(RFC 3501 §2.3.1.1, §6.4.8). Both actions read through
src/email_imap.ImapSession against an in-memory IMAP server whose UIDs differ
from the sequence numbers, and every SEARCH/FETCH on the wire must be a UID
command.
"""
import pytest

from tests.helpers.fake_imap_server import FakeImapServer, session_factory, simple_message


@pytest.fixture
def imap_server(monkeypatch):
    from routes import email_helpers

    with FakeImapServer() as server:
        for uid in (10, 20, 30):
            server.add_message("INBOX", simple_message(
                f"Hello {uid}", sender="Writer <writer@example.com>",
                body="Body text\r\n\r\nRegards,\r\nThe Writer",
            ), uid=uid)
        monkeypatch.setattr(email_helpers, "_imap_session", session_factory(server))
        yield server


def _search_and_fetch(server):
    verbs = [cmd.split(b" ")[0:2] for cmd in server.commands]
    assert [b"SEARCH"] not in [v[:1] for v in verbs], "plain SEARCH uses sequence numbers"
    assert [b"FETCH"] not in [v[:1] for v in verbs], "plain FETCH uses sequence numbers"
    return [cmd for cmd in server.commands if cmd.startswith((b"UID SEARCH", b"UID FETCH"))]


@pytest.mark.asyncio
async def test_sig_learner_reads_sender_headers_by_uid(imap_server, monkeypatch):
    from src import task_endpoint
    from src.builtin_actions import action_learn_sender_signatures

    monkeypatch.setattr(task_endpoint, "resolve_task_candidates", lambda *a, **kw: [])

    message, ok = await action_learn_sender_signatures("alice")

    assert ok is False  # no LLM candidates — stops before LLM, after IMAP
    assert message == "No LLM endpoint available"
    commands = _search_and_fetch(imap_server)
    assert b"UID SEARCH ALL" in commands
    assert {c for c in commands if c.startswith(b"UID FETCH")} == {
        f"UID FETCH {uid} (BODY.PEEK[HEADER.FIELDS (FROM)])".encode() for uid in (10, 20, 30)
    }


@pytest.mark.asyncio
async def test_daily_brief_lists_unread_by_uid(imap_server, monkeypatch):
    from core import database
    from core import auth as _auth_mod
    from src.builtin_actions import action_daily_brief

    class _Q:
        def filter(self, *a, **kw): return self
        def join(self, *a, **kw): return self
        def order_by(self, *a): return self
        def all(self): return []

    class _Db:
        def query(self, *a): return _Q()
        def close(self): pass

    class _FakeAuth:
        is_configured = False

    monkeypatch.setattr(database, "SessionLocal", _Db)
    monkeypatch.setattr(_auth_mod, "AuthManager", lambda: _FakeAuth())
    imap_server.folders["INBOX"].messages[20].flags.add("\\Seen")

    message, ok = await action_daily_brief("")

    assert ok is True
    assert "Email: 2 unread" in message
    assert "Hello 30" in message and "Hello 10" in message
    assert "Hello 20" not in message
    commands = _search_and_fetch(imap_server)
    assert b"UID SEARCH UNSEEN" in commands
    assert imap_server.flags("INBOX", 10) == set(), "the brief must not mark mail read"
