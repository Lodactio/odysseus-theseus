"""A folder's cached UIDs are only trusted while its UIDVALIDITY is unchanged.

IMAP UIDs name a message only together with the folder's UIDVALIDITY
(RFC 3501 §2.3.1.1). When a server renumbers a folder, the durable header
index must not keep showing the old messages' subjects under the new UIDs.
"""
import asyncio
import sqlite3

import pytest

from routes.email import email_helpers
from routes.email import email_routes as er
from tests.helpers.fake_imap_server import FakeImapServer, fetch_uid_sets, session_factory


@pytest.fixture
def scheduled_db(monkeypatch, tmp_path):
    database = tmp_path / "email.db"
    monkeypatch.setattr(email_helpers, "SCHEDULED_DB", database)
    monkeypatch.setattr(er, "SCHEDULED_DB", database)
    email_helpers._init_scheduled_db()
    return database


@pytest.fixture
def server():
    with FakeImapServer() as srv:
        yield srv


def _mailbox(server, uidvalidity, messages):
    """INBOX on the in-memory IMAP server with the given UIDVALIDITY and
    ``{uid: subject}`` messages."""
    inbox = server.folders["INBOX"]
    inbox.uidvalidity = uidvalidity
    for uid, subject in messages.items():
        header = f"Subject: {subject}\r\nMessage-ID: <{uid}-{uidvalidity}@x>\r\n\r\n".encode()
        server.add_message("INBOX", header + b"body\r\n", uid=int(uid))
    return server


def _fetched(server):
    return [str(uid) for uids in fetch_uid_sets(server) for uid in uids]


class FakeMailbox:
    """imaplib-shaped fake: SELECT reports UIDVALIDITY as an untagged response."""

    def __init__(self, uidvalidity, messages):
        self.uidvalidity = uidvalidity
        self.messages = messages  # uid -> subject
        self.fetched = []
        self.untagged_responses = {}

    def select(self, folder, readonly=False):
        self.untagged_responses = {
            "EXISTS": [str(len(self.messages)).encode()],
            "UIDVALIDITY": [str(self.uidvalidity).encode()],
        }
        return "OK", [str(len(self.messages)).encode()]

    def uid(self, command, *args):
        if command == "SEARCH":
            return "OK", [" ".join(self.messages).encode()]
        if command == "FETCH":
            uid_set = args[0].decode() if isinstance(args[0], bytes) else str(args[0])
            out = []
            for seq, uid in enumerate(uid_set.split(","), start=1):
                self.fetched.append(uid)
                header = f"Subject: {self.messages[uid]}\r\nMessage-ID: <{uid}-{self.uidvalidity}@x>\r\n\r\n".encode()
                out.append((f"{seq} (UID {uid} FLAGS () RFC822.SIZE 100 RFC822.HEADER {{{len(header)}}}".encode(), header))
                out.append(b")")
            return "OK", out
        raise AssertionError(command)

    def noop(self):
        return "OK", []

    def logout(self):
        pass


def _list(monkeypatch, mailbox, owner="alice", account_id="acct"):
    monkeypatch.setattr(er, "_start_poller", lambda: None)
    monkeypatch.setattr("routes.email.email_helpers._imap_session", session_factory(mailbox))
    # Force the blocking IMAP path (no stale-while-revalidate snapshot).
    monkeypatch.setattr(er, "_email_index_list", lambda *a, **k: ([], 0, None))
    router = er.setup_email_routes()
    endpoint = next(r.endpoint for r in router.routes if getattr(r, "name", "") == "list_emails")
    return asyncio.run(endpoint(
        folder="INBOX", limit=50, offset=0, filter="all", from_addr=None,
        account_id=account_id, has_attachments=0, date_from=None, date_to=None,
        cached_only=0, cache_bust=None, refresh=0, owner=owner,
    ))


def _seed_old_folder(database, owner="alice", account_id="acct"):
    key = er._account_cache_key(account_id, owner)
    er._email_index_upsert(owner, account_id, "INBOX", [{"uid": "1", "subject": "Old message", "date_epoch": 1}])
    er._email_index_upsert(owner, account_id, "Archive", [{"uid": "1", "subject": "Archived", "date_epoch": 1}])
    conn = sqlite3.connect(database)
    for folder in ("INBOX", "Archive"):
        conn.execute(
            "INSERT INTO email_body_preview_cache (owner, account_key, folder, uid, payload_json, updated_at)"
            " VALUES (?, ?, ?, '1', '{}', 'now')",
            (owner, key, folder),
        )
    conn.commit()
    conn.close()
    assert email_helpers.email_folder_uidvalidity_changed(owner, key, "INBOX", "100") is False
    return key


def _count(database, table, folder):
    conn = sqlite3.connect(database)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE folder=?", (folder,)).fetchone()[0]
    finally:
        conn.close()


def test_renumbered_folder_shows_the_servers_messages_not_cached_subjects(monkeypatch, scheduled_db, server):
    _seed_old_folder(scheduled_db)
    mailbox = _mailbox(server, uidvalidity=200, messages={"1": "New message"})

    result = _list(monkeypatch, mailbox)

    assert [e["subject"] for e in result["emails"]] == ["New message"]
    assert _fetched(server) == ["1"]
    # The renumbered folder's preview cache is gone; other folders are untouched.
    assert _count(scheduled_db, "email_body_preview_cache", "INBOX") == 0
    assert _count(scheduled_db, "email_body_preview_cache", "Archive") == 1
    assert _count(scheduled_db, "email_message_index", "Archive") == 1
    # The index now holds the new message under the new UIDVALIDITY.
    rows = er._email_index_rows("alice", "acct", "INBOX", ["1"])
    assert rows["1"]["subject"] == "New message"


def test_unchanged_uidvalidity_keeps_serving_indexed_headers(monkeypatch, scheduled_db, server):
    _seed_old_folder(scheduled_db)
    mailbox = _mailbox(server, uidvalidity=100, messages={"1": "Server copy"})

    result = _list(monkeypatch, mailbox)

    assert [e["subject"] for e in result["emails"]] == ["Old message"]
    assert _fetched(server) == []
    assert _count(scheduled_db, "email_body_preview_cache", "INBOX") == 1


def test_first_uidvalidity_sighting_records_without_dropping_rows(scheduled_db):
    key = er._account_cache_key("acct", "alice")
    er._email_index_upsert("alice", "acct", "INBOX", [{"uid": "7", "subject": "Kept", "date_epoch": 1}])

    assert email_helpers.email_folder_uidvalidity_changed("alice", key, "INBOX", "5") is False
    assert email_helpers.email_folder_uidvalidity_changed("alice", key, "INBOX", "5") is False
    assert _count(scheduled_db, "email_message_index", "INBOX") == 1
    # Another owner's state for the same folder is independent.
    assert email_helpers.email_folder_uidvalidity_changed("bob", key, "INBOX", "9") is False
    assert email_helpers.email_folder_uidvalidity_changed("alice", key, "INBOX", "6") is True
    assert _count(scheduled_db, "email_message_index", "INBOX") == 0


def test_selected_uidvalidity_reads_imaplib_untagged_responses():
    mailbox = FakeMailbox(uidvalidity=4242, messages={})
    assert email_helpers.imap_selected_uidvalidity(mailbox) is None
    mailbox.select("INBOX")
    assert email_helpers.imap_selected_uidvalidity(mailbox) == "4242"
    # Reading does not consume the response for other callers.
    assert email_helpers.imap_selected_uidvalidity(mailbox) == "4242"
    assert email_helpers.imap_selected_uidvalidity(object()) is None


def test_session_select_reports_the_folders_uidvalidity(server):
    """The routes read UIDVALIDITY from ImapSession's parsed SELECT answer."""
    from src.email_imap import ImapSession

    _mailbox(server, uidvalidity=4242, messages={})
    conn = session_factory(server)()
    try:
        assert ImapSession.uidvalidity(conn.try_select("INBOX", readonly=True)) == "4242"
        assert ImapSession.uidvalidity(None) is None
    finally:
        conn.logout()
