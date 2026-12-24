"""Regression coverage for IMAP mailbox names that contain spaces.

imaplib does not quote mailbox arguments for SELECT/APPEND/MOVE/COPY, so raw
imaplib callers must quote names such as "[Gmail]/All Mail" or "Sent Items"
themselves. The email MCP server, the background pollers and the document
reply prefill go through src/email_imap.ImapSession (IMAPClient), which quotes
every mailbox argument; they are tested end to end against an in-memory IMAP
server.
"""

import asyncio

import pytest

pytest.importorskip("mcp")

from src.mail import contract
from tests.helpers.fake_imap_server import FakeImapServer, simple_message
from tests.helpers.mail_accounts import account_row, agent_tool, install, listed


def test_list_quotes_spaced_folder_on_select(monkeypatch, tmp_path):
    with FakeImapServer() as server:
        install(monkeypatch, tmp_path, account_row(server))
        server.add_folder("Sent Items")
        server.add_message("Sent Items", simple_message("Quarterly report"))

        assert listed(agent_tool("list_emails", folder="Sent Items"), "Subject") == ["Quarterly report"]
        assert b'EXAMINE "Sent Items"' in server.commands


def _signed_reply_fields(folder, uid, message_id):
    from routes.document import document_routes

    return asyncio.run(document_routes._source_email_reply_headers(
        contract.app_caller("alice"), "acct", folder, uid, message_id))


@pytest.mark.parametrize("uid", ["40", "1"], ids=["current", "out-of-date"])
def test_signed_reply_headers_come_from_the_stored_message_in_a_spaced_folder(monkeypatch, tmp_path, uid):
    """The document reply prefill selects the (quoted) source folder and
    fetches the stored IMAP UID, not the message at that sequence number. A
    UID that names another message by now is not trusted."""
    with FakeImapServer() as server:
        install(monkeypatch, tmp_path, account_row(server))
        server.add_folder("Sent Items")
        server.add_message("Sent Items", simple_message("Wrong one", sender="Eve <eve@x>"), uid=1)
        server.add_message("Sent Items", simple_message(
            "Lease", sender="Dana <dana@x>", message_id="<lease@x>",
            extra_headers="References: <root@x>\r\n",
        ), uid=40)
        reply = _signed_reply_fields("Sent Items", uid, "<lease@x>")

    assert b'EXAMINE "Sent Items"' in server.commands
    assert reply == {
        "to": "dana@x", "to_name": "Dana", "subject": "Re: Lease",
        "in_reply_to": "<lease@x>", "references": "<root@x> <lease@x>",
    }


def test_signed_reply_headers_fall_back_to_the_stored_message_id(monkeypatch, tmp_path):
    install(monkeypatch, tmp_path, account_row(imap_host="127.0.0.1", imap_port=1, imap_password="x"))
    assert _signed_reply_fields("INBOX", "7", "<stored@x>") == {
        "to": "", "to_name": "", "subject": "", "in_reply_to": "<stored@x>", "references": "<stored@x>"}
