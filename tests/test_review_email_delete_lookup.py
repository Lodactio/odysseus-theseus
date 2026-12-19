"""Stale-UID resolution for delete: only a confirmed absence is idempotent.

Runs against the in-memory IMAP server through ImapSession, so the UID
probe, UID SEARCH fallback and Message-ID lookup go over a real socket.
"""

import imaplib

import pytest

from routes.email_routes import _resolve_current_email_uid
from tests.helpers.fake_imap_server import FakeImapServer, session_factory, simple_message


class _HeaderSearchRefused(FakeImapServer):
    """Answers ``UID SEARCH UID n`` but refuses the Message-ID header search."""

    def _handle_selected(self, tag, verb, args, state, send, ok):
        if verb == b"UID SEARCH" and b"HEADER" in b" ".join(a for a in _flat(args)).upper():
            send(tag + b" NO header search failed\r\n")
            return True
        return super()._handle_selected(tag, verb, args, state, send, ok)


def _flat(args):
    for arg in args:
        if isinstance(arg, list):
            yield from _flat(arg)
        else:
            yield bytes(arg)


def _session(server):
    conn = session_factory(server)()
    conn.select("INBOX")
    return conn


def test_disconnect_is_not_confirmed_absence():
    with FakeImapServer() as server:
        conn = _session(server)
        server.close()
        with pytest.raises((OSError, imaplib.IMAP4.abort)):
            _resolve_current_email_uid(conn, "123")


def test_rejected_search_is_not_confirmed_absence():
    with FakeImapServer(refuse={"UID SEARCH": "NO search failed"}) as server:
        conn = _session(server)
        with pytest.raises(RuntimeError):
            _resolve_current_email_uid(conn, "123")


def test_confirmed_absence_can_be_idempotent():
    with FakeImapServer() as server:
        server.add_message("INBOX", simple_message("other"), uid=7)
        assert _resolve_current_email_uid(_session(server), "123") == ""


def test_present_uid_is_kept():
    with FakeImapServer() as server:
        server.add_message("INBOX", simple_message("here"), uid=123)
        assert _resolve_current_email_uid(_session(server), "123") == "123"


def test_message_id_search_failure_is_not_confirmed_absence():
    with _HeaderSearchRefused() as server:
        conn = _session(server)
        with pytest.raises(RuntimeError):
            _resolve_current_email_uid(conn, "123", "<id@example.test>")


def test_stale_uid_resolves_by_message_id():
    with FakeImapServer() as server:
        server.add_message("INBOX", simple_message("moved", message_id="<id@example.test>"), uid=456)
        assert _resolve_current_email_uid(_session(server), "123", "<id@example.test>") == "456"
