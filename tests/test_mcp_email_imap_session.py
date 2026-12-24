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


# ── search ──

@pytest.fixture
def gmail(mailbox, monkeypatch, tmp_path):
    """Gmail's folder names, and no local index to answer first."""
    monkeypatch.setattr(es, "SCHEDULED_EMAILS_DB", str(tmp_path / "missing.db"))
    monkeypatch.setattr(es, "_read_accounts_from_db", lambda: [])
    mailbox.add_folder("[Gmail]/Sent Mail", flags=("\\Sent",))
    mailbox.add_folder("[Gmail]/All Mail", flags=("\\All",))
    mailbox.add_folder("[Gmail]/Trash", flags=("\\Trash",))
    return mailbox


def _found(hits):
    return [(hit["subject"], hit["_folder"]) for hit in hits]


def test_default_search_finds_gmail_sent_and_archived_mail_once(gmail):
    inbox, sent, archived = (simple_message(f"invoice {n}") for n in ("inbox", "sent", "archived"))
    gmail.add_message("INBOX", inbox)
    gmail.add_message("[Gmail]/Sent Mail", sent)
    for raw in (inbox, sent, archived):
        gmail.add_message("[Gmail]/All Mail", raw)

    assert _found(es._search_emails("invoice")) == [
        ("invoice inbox", "INBOX"),
        ("invoice sent", "[Gmail]/Sent Mail"),
        ("invoice archived", "[Gmail]/All Mail"),
    ]


def test_all_mail_is_searched_even_with_a_label_called_archive(gmail):
    gmail.add_folder("Archive")
    gmail.add_message("[Gmail]/All Mail", simple_message("invoice"))

    assert _found(es._search_emails("invoice")) == [("invoice", "[Gmail]/All Mail")]


def test_search_requires_every_word_but_not_as_one_phrase(gmail):
    gmail.add_message("INBOX", simple_message("The invoice is late", sender="Ann <ann9@example.com>"))
    gmail.add_message("INBOX", simple_message("Lunch", sender="Ann <ann9@example.com>"))

    assert _found(es._search_emails("ann9 invoice")) == [("The invoice is late", "INBOX")]
    assert es._search_emails('"invoice late"') == []
    assert _found(es._search_emails('"invoice is late" ann9')) == [("The invoice is late", "INBOX")]


def test_line_break_in_a_quoted_phrase_stays_inside_the_search(gmail):
    es._search_emails('"one\r\nA1 LOGOUT"')
    assert b"LOGOUT" not in [c.strip() for c in gmail.commands[:-1]]
    assert any(b'"one A1 LOGOUT"' in c for c in gmail.commands)


def test_named_folder_is_resolved_and_a_missing_one_is_reported(gmail):
    gmail.add_message("[Gmail]/Sent Mail", simple_message("invoice"))

    assert _found(es._search_emails("invoice", folders=["Sent"])) == [("invoice", "[Gmail]/Sent Mail")]
    with pytest.raises(ValueError, match="Folder not found: Cabinet"):
        es._search_emails("invoice", folders=["Cabinet"])


# ── moves ──

@pytest.mark.parametrize("move", [
    lambda uid, dest: es._move_message(uid, "INBOX", dest),
    lambda uid, dest: es._bulk_move([uid], "INBOX", dest),
], ids=["single", "bulk"])
@pytest.mark.parametrize("dest", ["Cabinet", "Robin", "Old spam reports", "Projects/Archive"])
def test_move_to_a_missing_folder_leaves_the_message_in_place(gmail, move, dest):
    gmail.add_folder("[Gmail]/Spam", flags=("\\Junk",))
    uid = gmail.add_message("INBOX", simple_message("keep me"))

    assert not move(str(uid), dest)
    assert gmail.uids("INBOX") == [uid]
    assert not any(gmail.uids(name) for name in gmail.folders if name != "INBOX")


@pytest.mark.parametrize("dest", ["Trash", "Bin", "Deleted Items", "INBOX.Trash", "[Gmail]/Bin"])
def test_conventional_trash_names_still_find_the_real_folder(gmail, dest):
    uid = gmail.add_message("INBOX", simple_message("bye"))

    assert es._move_message(str(uid), "INBOX", dest) is True
    assert len(gmail.uids("[Gmail]/Trash")) == 1


# ── permanent delete ──

@pytest.fixture
def marked_by_another_client(mailbox):
    """INBOX holding one message that another mail client marked deleted."""
    return mailbox, mailbox.add_message("INBOX", simple_message("marked elsewhere"), flags=("\\Deleted",))


def test_permanent_delete_removes_only_the_chosen_messages(marked_by_another_client):
    mailbox, other = marked_by_another_client
    first, second, third = (mailbox.add_message("INBOX", simple_message(f"m{n}")) for n in range(3))

    assert es._delete_email(str(first), permanent=True) is True
    assert mailbox.uids("INBOX") == [other, second, third]

    assert es._bulk_set_flag([str(second), str(third), "999"], "INBOX", "\\Deleted") == 2
    assert mailbox.uids("INBOX") == [other]
    assert es._delete_email("999", permanent=True) is False
    assert mailbox.uids("INBOX") == [other]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,args", [
    ("delete_email", lambda uid: {"uid": uid, "permanent": True}),
    ("bulk_email", lambda uid: {"uids": [uid], "action": "delete", "permanent": True}),
])
async def test_permanent_delete_without_uidplus_explains_and_changes_nothing(
    marked_by_another_client, monkeypatch, tool, args,
):
    mailbox, other = marked_by_another_client
    monkeypatch.setattr(es, "_read_accounts_from_db", lambda: [])
    monkeypatch.setattr(es, "_mcp_owner_required", lambda *a: False)
    mailbox.capabilities = ("IMAP4rev1", "MOVE")
    uid = mailbox.add_message("INBOX", simple_message("keep"))

    text = (await es.call_tool(tool, args(str(uid))))[0].text

    assert "Nothing was deleted" in text and "Trash" in text
    assert mailbox.uids("INBOX") == [other, uid]
    assert mailbox.flags("INBOX", uid) == set()


def test_bulk_move_retry_expunges_only_the_moved_message(marked_by_another_client):
    """A server that answers OK to MOVE without moving falls back to copying."""
    mailbox, other = marked_by_another_client
    mailbox.add_folder("Archive")
    uid = mailbox.add_message("INBOX", simple_message("move me"))
    mailbox.refuse["UID MOVE"] = "OK done"

    assert es._bulk_move([str(uid)], "INBOX", "Archive") == 1
    assert mailbox.uids("INBOX") == [other]
    assert len(mailbox.uids("Archive")) == 1
