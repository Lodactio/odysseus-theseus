"""The email MCP server's IMAP calls, end to end through src/email_imap.py
against an in-memory IMAP server."""
import json

import pytest

pytest.importorskip("mcp")

import mcp_servers.email_server as es
from tests.helpers.fake_imap_server import FakeImapServer, mcp_account_config, simple_message
from tests.helpers.mail_accounts import account_row, agent_tool, install, listed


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


def test_wrong_password_is_an_error(mailbox, monkeypatch):
    monkeypatch.setattr(es, "_load_config", lambda account=None: mcp_account_config(mailbox, imap_password="nope"))
    with pytest.raises(Exception, match="AUTHENTICATIONFAILED"):
        es._imap_connect()


# ── search ──

@pytest.fixture
def gmail(mailbox, monkeypatch, tmp_path):
    """Gmail's folder names."""
    install(monkeypatch, tmp_path, account_row(mailbox))
    mailbox.add_folder("[Gmail]/Sent Mail", flags=("\\Sent",))
    mailbox.add_folder("[Gmail]/All Mail", flags=("\\All",))
    mailbox.add_folder("[Gmail]/Trash", flags=("\\Trash",))
    return mailbox


def _found(query, **arguments):
    text = agent_tool("search_emails", query=query, **arguments)
    return list(zip(listed(text, "Subject"), listed(text, "Folder")))


def test_default_search_finds_gmail_sent_and_archived_mail_once(gmail):
    inbox, sent, archived = (simple_message(f"invoice {n}") for n in ("inbox", "sent", "archived"))
    gmail.add_message("INBOX", inbox)
    gmail.add_message("[Gmail]/Sent Mail", sent)
    for raw in (inbox, sent, archived):
        gmail.add_message("[Gmail]/All Mail", raw)

    assert _found("invoice") == [
        ("invoice inbox", "INBOX"),
        ("invoice sent", "[Gmail]/Sent Mail"),
        ("invoice archived", "[Gmail]/All Mail"),
    ]


def test_all_mail_is_searched_even_with_a_label_called_archive(gmail):
    gmail.add_folder("Archive")
    gmail.add_message("[Gmail]/All Mail", simple_message("invoice"))

    assert _found("invoice") == [("invoice", "[Gmail]/All Mail")]


def test_search_requires_every_word_but_not_as_one_phrase(gmail):
    gmail.add_message("INBOX", simple_message("The invoice is late", sender="Ann <ann9@example.com>"))
    gmail.add_message("INBOX", simple_message("Lunch", sender="Ann <ann9@example.com>"))

    assert _found("ann9 invoice") == [("The invoice is late", "INBOX")]
    assert _found('"invoice late"') == []
    assert _found('"invoice is late" ann9') == [("The invoice is late", "INBOX")]


def test_line_break_in_a_quoted_phrase_stays_inside_the_search(gmail):
    _found('"one\r\nA1 LOGOUT"')
    assert b"LOGOUT" not in [c.strip() for c in gmail.commands[:-1]]
    assert any(b'"one A1 LOGOUT"' in c for c in gmail.commands)


def test_named_folder_is_resolved_and_a_missing_one_is_reported(gmail):
    gmail.add_message("[Gmail]/Sent Mail", simple_message("invoice"))

    assert _found("invoice", folders=["Sent"]) == [("invoice", "[Gmail]/Sent Mail")]
    missing = agent_tool("search_emails", query="invoice", folders=["Cabinet"])
    assert missing == "Error: Search failed: Folder not found: Cabinet"


# ── changes (tests/test_mail_changes.py covers how they are made) ──

@pytest.mark.parametrize("tool,arguments", [
    ("delete_email", {"uid": "2", "permanent": True}),
    ("bulk_email", {"uids": ["2"], "action": "delete", "permanent": True}),
])
def test_permanent_delete_without_uidplus_explains_and_changes_nothing(gmail, tool, arguments):
    gmail.capabilities = ("IMAP4rev1", "MOVE")
    gmail.add_message("INBOX", simple_message("marked elsewhere"), flags=("\\Deleted",))
    gmail.add_message("INBOX", simple_message("keep"))

    text = agent_tool(tool, **arguments)

    assert "Nothing was deleted" in text and "Trash" in text
    assert gmail.uids("INBOX") == [1, 2]
    assert gmail.flags("INBOX", 2) == set()


@pytest.mark.parametrize("action,said,flags", [
    ("favorite", "Marked UID 1 as favorite", {"\\Flagged"}),
    ("mark_read", "Marked UID 1 as read", {"\\Seen"}),
    ("mark_done", "Marked UID 1 as done", {"\\Answered"}),
])
def test_a_state_is_set_and_taken_back(gmail, action, said, flags):
    gmail.add_message("INBOX", simple_message("one"))

    assert agent_tool("manage_email_state", uid="1", action=action) == said
    assert gmail.flags("INBOX", 1) == flags
    back = {"favorite": "unfavorite", "mark_read": "mark_unread", "mark_done": "mark_undone"}[action]
    assert agent_tool("manage_email_state", uid="1", action=back).startswith("Marked UID 1 as ")
    assert gmail.flags("INBOX", 1) == set()


def test_archived_mail_can_be_put_back(gmail):
    gmail.add_message("INBOX", simple_message("one"))

    assert agent_tool("archive_email", uid="1") == "Archived UID 1"
    assert gmail.uids("[Gmail]/All Mail") == [1]
    assert agent_tool("manage_email_state", uid="1", action="unarchive",
                      folder="[Gmail]/All Mail") == "Unarchived UID 1"
    assert len(gmail.uids("INBOX")) == 1


def test_bulk_says_which_messages_were_not_changed(gmail):
    for subject in ("one", "two", "three"):
        gmail.add_message("INBOX", simple_message(subject))
    gmail.capabilities = ("IMAP4rev1", "UIDPLUS")
    gmail.refuse["UID COPY"] = lambda args: "NO quota" if b"2" in args[0].split(b",") else None

    text = agent_tool("bulk_email", action="delete", uids=["1", "2", "3", "99"])

    assert text.startswith("Done — 2 email(s) moved to Trash (2 of 4 requested UIDs).")
    assert "Not moved to Trash: UIDs 2." in text
    assert "Not found in INBOX: UIDs 99." in text
    assert agent_tool("bulk_email", action="delete", uids=["99"]) == (
        "No matching UIDs found in INBOX; 0 of 1 email(s) moved to Trash.")


@pytest.mark.parametrize("tool,arguments", [
    ("delete_email", {"uid": "1"}), ("bulk_email", {"uids": ["1"], "action": "delete"})])
def test_a_lost_answer_is_neither_success_nor_failure(gmail, tool, arguments):
    gmail.add_message("INBOX", simple_message("one"))

    # The next command moves the message.
    gmail.refuse["LIST"] = lambda _args: setattr(gmail, "drop_at", len(gmail.commands) + 1)
    gmail.drop_after = True

    text = agent_tool(tool, **arguments)

    assert not text.startswith(("Done", "Deleted"))
    assert "may or may not have been made" in text and "check before" in text


def test_blocking_a_sender_moves_their_mail_to_junk(gmail):
    gmail.add_folder("[Gmail]/Spam", flags=("\\Junk",))
    gmail.add_message("INBOX", simple_message("buy", sender="Shop <news@shop.example>"))
    gmail.add_message("INBOX", simple_message("hello"))

    text = agent_tool("block_sender", sender="news@shop.example")

    assert "Moved 1 current message(s) to Junk." in text and "Moved UIDs: 1" in text
    assert gmail.uids("INBOX") == [2]
    assert len(gmail.uids("[Gmail]/Spam")) == 1


def test_blocking_a_sender_says_why_their_mail_was_not_moved(gmail):
    gmail.add_message("INBOX", simple_message("buy", sender="Shop <news@shop.example>"))

    text = agent_tool("block_sender", sender="news@shop.example")

    assert "Moved 0 current message(s) to Junk." in text
    assert "1 message(s) were not moved to Junk: Folder not found: Junk" in text
    assert gmail.uids("INBOX") == [1]


# ── the local test mailbox ──

def test_changes_in_the_test_mailbox_never_reach_a_mail_server(mailbox, monkeypatch, tmp_path):
    rows = [{"owner": "alice", "uid": str(n), "folder": "INBOX", "from": "bob@x.example", "subject": f"m{n}",
             "body": "hello"} for n in range(1, 5)]
    (tmp_path / "fixture_email_messages.json").write_text(json.dumps({"messages": rows}))
    monkeypatch.setattr(es, "DATA_DIR", tmp_path)
    monkeypatch.setattr(es, "_fixture_email_enabled", lambda: True)

    assert agent_tool("delete_email", uid="1") == "Deleted UID 1"
    assert agent_tool("bulk_email", uids=["2", "99"], action="archive").startswith("Done — 1 email(s) archived")
    assert agent_tool("archive_email", uid="99").startswith("Failed to archive UID 99")
    assert agent_tool("manage_email_state", uid="3", action="mark_done") == "Marked UID 3 as done"

    saved = {row["uid"]: row for row in json.loads((tmp_path / "fixture_email_messages.json").read_text())["messages"]}
    assert [saved[uid]["folder"] for uid in "1234"] == ["Trash", "Archive", "INBOX", "INBOX"]
    assert saved["3"]["answered"] and not saved["4"].get("answered")
    assert mailbox.commands == []
