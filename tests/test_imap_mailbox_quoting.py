"""Regression coverage for IMAP mailbox names that contain spaces.

imaplib does not quote mailbox arguments for SELECT/APPEND/MOVE/COPY, so raw
imaplib callers must quote names such as "[Gmail]/All Mail" or "Sent Items"
themselves. The email MCP server, the background pollers and the document
reply prefill go through src/email_imap.ImapSession (IMAPClient), which quotes
every mailbox argument; they are tested end to end against an in-memory IMAP
server.
"""

import pytest

pytest.importorskip("mcp")

import mcp_servers.email_server as es
from tests.helpers.fake_imap_server import FakeImapServer, mcp_account_config, simple_message
from tests.helpers.mail_accounts import account_row, agent_tool, install, listed


@pytest.fixture
def mailbox(monkeypatch):
    """An IMAP server with spaced Gmail-style folders, wired into the MCP."""
    def make(**kwargs):
        server = FakeImapServer(**kwargs)
        server.add_folder("Sent Items")
        server.add_folder("[Gmail]/All Mail", flags=("\\All",))
        server.add_folder("Trash", flags=("\\Trash",))
        # The fake server listens on loopback: opt in the way a LAN deployment does.
        monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
        monkeypatch.setattr(es, "_load_config", lambda account=None: mcp_account_config(server))
        made.append(server)
        return server

    made: list = []
    yield make
    for server in made:
        server.close()


def test_list_quotes_spaced_folder_on_select(mailbox, monkeypatch, tmp_path):
    server = mailbox()
    install(monkeypatch, tmp_path, account_row(server))
    server.add_message("Sent Items", simple_message("Quarterly report"))

    assert listed(agent_tool("list_emails", folder="Sent Items"), "Subject") == ["Quarterly report"]
    assert b'EXAMINE "Sent Items"' in server.commands


def test_mcp_move_message_falls_back_to_copy_when_move_is_refused(mailbox):
    server = mailbox(refuse={"UID MOVE": "NO [CANNOT] move refused"})
    uid = server.add_message("INBOX", simple_message("Archive me"))

    assert es._move_message(str(uid), "INBOX", "[Gmail]/All Mail") is True

    assert server.uids("INBOX") == []
    assert len(server.uids("[Gmail]/All Mail")) == 1
    assert b'UID MOVE 1 "[Gmail]/All Mail"' in server.commands
    assert b'UID COPY 1 "[Gmail]/All Mail"' in server.commands


def test_mcp_move_message_copies_when_server_lacks_move(mailbox):
    server = mailbox(capabilities=("IMAP4rev1", "UIDPLUS"))
    uid = server.add_message("INBOX", simple_message("Archive me"))

    assert es._move_message(str(uid), "INBOX", "[Gmail]/All Mail") is True

    assert len(server.uids("[Gmail]/All Mail")) == 1
    assert not any(cmd.startswith(b"UID MOVE") for cmd in server.commands)


def test_mcp_move_message_reports_missing_uid(mailbox):
    server = mailbox()
    server.add_message("INBOX", simple_message("Stay"))

    assert es._move_message("99", "INBOX", "Trash", role="trash") is False
    assert server.uids("INBOX") == [1]


def test_mcp_bulk_move_moves_into_spaced_destination(mailbox):
    server = mailbox(refuse={"UID MOVE": "NO [CANNOT] move refused"})
    uids = [server.add_message("INBOX", simple_message(f"m{i}")) for i in range(3)]

    assert es._bulk_move([str(u) for u in uids] + ["77"], "INBOX", "[Gmail]/All Mail") == 3

    assert server.uids("INBOX") == []
    assert len(server.uids("[Gmail]/All Mail")) == 3


def test_mcp_bulk_move_verifies_ok_noop_and_uses_copy_delete(mailbox):
    # The server lies: MOVE answers OK but moves nothing.
    server = mailbox(refuse={"UID MOVE": "OK pretended"})
    uid = server.add_message("INBOX", simple_message("Junk me"))

    assert es._bulk_move([str(uid)], "INBOX", "Trash", role="trash") == 1

    assert server.uids("INBOX") == []
    assert len(server.uids("Trash")) == 1
    assert b'UID COPY 1 "Trash"' in server.commands
    assert b"UID STORE 1 +FLAGS (\\Deleted)" in server.commands


def test_mcp_bulk_set_flag_counts_only_existing_uids(mailbox):
    server = mailbox()
    first = server.add_message("INBOX", simple_message("a"))
    second = server.add_message("INBOX", simple_message("b"))

    assert es._bulk_set_flag([str(first), str(second), "42"], "INBOX", "\\Seen") == 2
    assert "\\Seen" in server.flags("INBOX", first)
    assert es._bulk_set_flag(["42"], "INBOX", "\\Seen") == 0
    assert es._set_flag(str(first), "INBOX", "\\Seen", add=False) is True
    assert "\\Seen" not in server.flags("INBOX", first)
    assert es._set_flag("42", "INBOX", "\\Seen") is False


def test_mcp_resolves_trash_by_special_use_flag(mailbox):
    server = mailbox()
    server.add_folder("[Gmail]/Bin", flags=("\\Trash",))
    del server.folders["Trash"]
    uid = server.add_message("INBOX", simple_message("bye"))

    assert es._move_message(str(uid), "INBOX", "Trash", role="trash") is True
    assert len(server.uids("[Gmail]/Bin")) == 1


def test_signed_reply_headers_come_from_the_stored_uid_in_a_spaced_folder(monkeypatch):
    """The document reply prefill selects the (quoted) source folder and
    fetches the stored IMAP UID, not the message at that sequence number."""
    from routes.document import document_routes
    from routes.email import email_helpers
    from tests.helpers.fake_imap_server import session_factory

    opened = []
    with FakeImapServer() as server:
        server.add_folder("Sent Items")
        server.add_message("Sent Items", simple_message("Wrong one", sender="Eve <eve@x>"), uid=1)
        server.add_message("Sent Items", simple_message(
            "Lease", sender="Dana <dana@x>", message_id="<lease@x>",
            extra_headers="References: <root@x>\r\n",
        ), uid=40)
        connect = session_factory(server)

        def fake_session(account_id=None, owner=""):
            opened.append((account_id, owner))
            return connect()

        monkeypatch.setattr(email_helpers, "_imap_session", fake_session)
        reply = document_routes._source_email_reply_headers(
            "acct", "Sent Items", "40", "<stored@x>", owner="alice",
        )

    assert opened == [("acct", "alice")]
    assert b'EXAMINE "Sent Items"' in server.commands
    assert reply == {
        "to": "dana@x", "to_name": "Dana", "subject": "Re: Lease",
        "in_reply_to": "<lease@x>", "references": "<root@x> <lease@x>",
    }


def test_signed_reply_headers_fall_back_to_the_stored_message_id(monkeypatch):
    from routes.document import document_routes
    from routes.email import email_helpers

    def offline(*_a, **_k):
        raise OSError("offline")

    monkeypatch.setattr(email_helpers, "_imap_session", offline)
    reply = document_routes._source_email_reply_headers("acct", "INBOX", "7", "<stored@x>", owner="alice")
    assert reply == {"to": "", "to_name": "", "subject": "", "in_reply_to": "<stored@x>", "references": "<stored@x>"}
