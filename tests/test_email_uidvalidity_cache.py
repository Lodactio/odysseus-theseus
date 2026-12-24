"""A folder's cached UIDs are only trusted while its UIDVALIDITY is unchanged.

IMAP UIDs name a message only together with the folder's UIDVALIDITY
(RFC 3501 §2.3.1.1). When a server renumbers a folder, the durable header
index must not keep showing the old messages' subjects under the new UIDs.
"""
import sqlite3

import pytest

from src.mail.server import index
from tests.helpers.fake_imap_server import FakeImapServer, fetch_uid_sets, session_factory
from tests.helpers.mail_accounts import (
    ALICE, account_row, install, list_folder, mail_routes, save_rows, saved_rows,
)


@pytest.fixture
def account(server):
    return account_row(server)


@pytest.fixture
def scheduled_db(monkeypatch, tmp_path, account):
    return install(monkeypatch, tmp_path, account)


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


def _list():
    return list_folder(mail_routes(), refresh=1)


def _seed_old_folder(database):
    save_rows("INBOX", {"uid": "1", "subject": "Old message", "date_epoch": 1})
    save_rows("Archive", {"uid": "1", "subject": "Archived", "date_epoch": 1})
    conn = sqlite3.connect(database)
    for folder in ("INBOX", "Archive"):
        conn.execute(
            "INSERT INTO email_body_preview_cache (owner, account_key, folder, uid, payload_json, updated_at)"
            " VALUES (?, ?, ?, '1', '{}', 'now')",
            (*ALICE, folder),
        )
    conn.commit()
    conn.close()
    assert index.renumbered(ALICE, "INBOX", "100") is False


def _count(database, table, folder):
    conn = sqlite3.connect(database)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE folder=?", (folder,)).fetchone()[0]
    finally:
        conn.close()


def test_renumbered_folder_shows_the_servers_messages_not_cached_subjects(scheduled_db, server):
    _seed_old_folder(scheduled_db)
    _mailbox(server, uidvalidity=200, messages={"1": "New message"})

    result = _list()

    assert [e["subject"] for e in result["emails"]] == ["New message"]
    assert _fetched(server) == ["1"]
    # The renumbered folder's preview cache is gone; other folders are untouched.
    assert _count(scheduled_db, "email_body_preview_cache", "INBOX") == 0
    assert _count(scheduled_db, "email_body_preview_cache", "Archive") == 1
    assert _count(scheduled_db, "email_message_index", "Archive") == 1
    # The index now holds the new message under the new UIDVALIDITY.
    assert [row.subject for row in saved_rows()] == ["New message"]


def test_unchanged_uidvalidity_keeps_serving_indexed_headers(scheduled_db, server):
    _seed_old_folder(scheduled_db)
    _mailbox(server, uidvalidity=100, messages={"1": "Server copy"})

    result = _list()

    assert [e["subject"] for e in result["emails"]] == ["Old message"]
    assert not [command for command in server.commands if b"HEADER" in command]
    assert _count(scheduled_db, "email_body_preview_cache", "INBOX") == 1


def test_first_uidvalidity_sighting_records_without_dropping_rows(scheduled_db):
    save_rows("INBOX", {"uid": "7", "subject": "Kept", "date_epoch": 1})

    assert index.renumbered(ALICE, "INBOX", "5") is False
    assert index.renumbered(ALICE, "INBOX", "5") is False
    assert _count(scheduled_db, "email_message_index", "INBOX") == 1
    # Another owner's state for the same folder is independent.
    assert index.renumbered(ALICE._replace(owner="bob"), "INBOX", "9") is False
    assert index.renumbered(ALICE, "INBOX", "6") is True
    assert _count(scheduled_db, "email_message_index", "INBOX") == 0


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
