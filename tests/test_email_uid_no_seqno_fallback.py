"""Email move/flag must never fall back to sequence-number IMAP ops (#1874 sibling).

`imaplib`'s plain `store()` / `copy()` operate on message SEQUENCE NUMBERS, not
UIDs. `_store_email_flag` / `_move_email_message` (used by the archive / delete /
move / mark endpoints) had an `else` fallback that, when `_uid_exists` returned
False, ran `conn.store(uid, …)` / `conn.copy(uid, …)` + `conn.expunge()` — i.e.
it flagged/copied whichever message occupied sequence position == the UID value
and then permanently expunged it. A stale cached UID (or a server whose UID
probe misbehaves) therefore deleted an unrelated email.

The fix fails safe: when the UID isn't present, return False (callers surface
"Email not found") and never touch a message by sequence number.

This is distinct from #1874, which fixes the auto-spam poller's `_imap_move` in
`routes/email_helpers.py`; this covers the user-facing endpoints in
`routes/email_routes.py`.
"""
import pytest

from routes import email_routes
from routes.email_routes import _store_email_flag, _move_email_message
from tests.helpers.fake_imap_server import FakeImapServer, session_factory, simple_message

# Commands that address messages by sequence number. None may ever be sent
# with a UID (STORE/COPY/MOVE without the UID prefix).
_SEQNO_VERBS = (b"STORE", b"COPY", b"MOVE", b"FETCH")


def _seqno_commands(server):
    return [cmd for cmd in server.commands if cmd.split(b" ")[0].upper() in _SEQNO_VERBS]


@pytest.fixture(autouse=True)
def _no_folder_resolution(monkeypatch):
    # _move_email_message resolves the destination folder via the connection;
    # short-circuit it so the test focuses on the UID-vs-seqno behaviour.
    monkeypatch.setattr(email_routes, "_resolve_mail_folder", lambda conn, dest, role="": dest)


@pytest.fixture
def mailbox():
    """INBOX with one message at sequence 1 / UID 7 and folders to move to.
    Asking for UID 5031 must never touch sequence number 5031 or UID 7."""
    with FakeImapServer(capabilities=("IMAP4rev1", "MOVE")) as server:
        for name in ("Trash", "Archive"):
            server.add_folder(name)
        server.add_message("INBOX", simple_message("unrelated"), uid=7)
        conn = session_factory(server)()
        conn.select("INBOX")
        yield server, conn


def test_store_flag_missing_uid_fails_safe(mailbox):
    server, conn = mailbox
    assert _store_email_flag(conn, "5031", "\\Deleted", add=True) is False
    assert _seqno_commands(server) == []  # never touched a message by sequence number
    assert server.flags("INBOX", 7) == set()


def test_move_missing_uid_fails_safe(mailbox):
    server, conn = mailbox
    assert _move_email_message(conn, "5031", "Trash", role="trash") is False
    assert _seqno_commands(server) == []  # no copy/store/expunge on a phantom seqno
    assert server.uids("INBOX") == [7]
    assert server.uids("Trash") == []


def test_store_flag_present_uid_uses_uid_store(mailbox):
    server, conn = mailbox
    uid = server.add_message("INBOX", simple_message("target"), uid=5031)
    assert _store_email_flag(conn, str(uid), "\\Seen", add=True) is True
    assert any(cmd.upper().startswith(b"UID STORE 5031") for cmd in server.commands)
    assert _seqno_commands(server) == []
    assert server.flags("INBOX", 5031) == {"\\Seen"}
    assert server.flags("INBOX", 7) == set()


def test_move_present_uid_uses_uid_move(mailbox):
    server, conn = mailbox
    server.add_message("INBOX", simple_message("target"), uid=5031)
    assert _move_email_message(conn, "5031", "Archive", role="archive") is True
    assert any(cmd.upper().startswith(b"UID MOVE 5031") for cmd in server.commands)
    assert _seqno_commands(server) == []
    assert server.uids("INBOX") == [7]
    assert len(server.uids("Archive")) == 1


def test_move_without_move_capability_copies_then_expunges_by_uid():
    with FakeImapServer(capabilities=("IMAP4rev1", "UIDPLUS")) as server:
        server.add_folder("Archive")
        server.add_message("INBOX", simple_message("unrelated"), uid=7)
        server.add_message("INBOX", simple_message("target"), uid=5031)
        conn = session_factory(server)()
        conn.select("INBOX")
        assert _move_email_message(conn, "5031", "Archive", role="archive") is True
        assert server.uids("INBOX") == [7]
        assert len(server.uids("Archive")) == 1
        assert _seqno_commands(server) == []
