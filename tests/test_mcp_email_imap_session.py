"""The email MCP server's IMAP calls, end to end through src/email_imap.py
against an in-memory IMAP server."""
import pytest

pytest.importorskip("mcp")

import mcp_servers.email_server as es
from tests.helpers.fake_imap_server import FakeImapServer, mcp_account_config, simple_message


@pytest.fixture
def mailbox(monkeypatch):
    server = FakeImapServer()
    # The fake server listens on loopback: opt in the way a LAN deployment does.
    monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
    monkeypatch.setattr(es, "_load_config", lambda account=None: mcp_account_config(server))
    monkeypatch.setattr(es, "_fixture_email_enabled", lambda: False)
    yield server
    server.close()


def test_scan_unsubscribe_candidates_reads_list_unsubscribe_headers(mailbox):
    mailbox.add_message("INBOX", simple_message(
        "Weekly deals", sender="Shop <news@shop.example>",
        extra_headers="List-Unsubscribe: <mailto:leave@shop.example?subject=stop>\r\n",
    ))
    mailbox.add_message("INBOX", simple_message("Personal note"))

    result = es._scan_unsubscribe_candidates()

    assert result["success"] is True
    assert result["scanned"] == 2
    assert [c["uid"] for c in result["candidates"]] == ["1"]
    assert b'EXAMINE "INBOX"' in mailbox.commands


def test_scan_unsubscribe_reports_a_missing_folder(mailbox):
    result = es._scan_unsubscribe_candidates(folder="Nope")
    assert result == {"success": False, "error": "Folder not found: Nope", "candidates": []}


def test_search_uids_returns_uid_strings(mailbox):
    mailbox.add_message("INBOX", simple_message("read"), flags=("\\Seen",))
    unread = mailbox.add_message("INBOX", simple_message("unread"))

    assert es._search_uids("INBOX", "UNSEEN") == [str(unread)]


def test_detect_sent_folder_prefers_the_special_use_flag(mailbox):
    mailbox.add_folder("Sent")
    mailbox.add_folder("Gesendete Objekte", flags=("\\Sent",))
    conn = es._imap_connect()
    try:
        assert es._detect_sent_folder(conn) == "Gesendete Objekte"
    finally:
        conn.logout()


def test_delete_moves_to_trash_and_permanent_delete_expunges(mailbox):
    mailbox.add_folder("Trash", flags=("\\Trash",))
    first = mailbox.add_message("INBOX", simple_message("one"))
    second = mailbox.add_message("INBOX", simple_message("two"))

    assert es._delete_email(str(first)) is True
    assert mailbox.uids("INBOX") == [second]
    assert len(mailbox.uids("Trash")) == 1

    assert es._delete_email(str(second), permanent=True) is True
    assert mailbox.uids("INBOX") == []


def test_wrong_password_is_an_error(mailbox, monkeypatch):
    monkeypatch.setattr(es, "_load_config", lambda account=None: mcp_account_config(mailbox, imap_password="nope"))
    with pytest.raises(Exception, match="AUTHENTICATIONFAILED"):
        es._imap_connect()
