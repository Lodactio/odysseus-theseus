"""Regression for issue #1961 — read_email (and reply_to_email,
download_attachment) failed on iCloud IMAP accounts.

iCloud's IMAP server silently ignores the legacy bare `RFC822` fetch item: a
`UID FETCH <uid> (RFC822)` returns status OK but only `(UID <uid>)` with no body
tuple, so the parse treats the message as "not found" — even though list_emails
works (it uses `RFC822.HEADER`, which iCloud honours). The modern
`BODY.PEEK[]` item is honoured by iCloud and Gmail alike and doesn't set \\Seen.

The email MCP server runs here against an in-memory IMAP server that answers
bare `RFC822` the way iCloud does.
"""
import pytest

pytest.importorskip("mcp")

import mcp_servers.email_server as es
from tests.helpers.fake_imap_server import FakeImapServer, mcp_account_config, simple_message
from tests.helpers.mail_accounts import account_row, agent_tool, install, listed


@pytest.fixture
def icloud(monkeypatch, tmp_path):
    server = FakeImapServer(ignore_fetch_items=("RFC822",))
    # The fake server listens on loopback: opt in the way a LAN deployment does.
    monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
    monkeypatch.setattr(es, "_load_config", lambda account=None: mcp_account_config(server))
    monkeypatch.setattr(es, "_fixture_read_email", lambda *a, **k: None)
    monkeypatch.setattr(es, "_fixture_attachment_source", lambda *a, **k: None)
    monkeypatch.setattr(es, "_fixture_email_enabled", lambda: False)
    monkeypatch.setattr(es, "MAIL_ATTACHMENTS_DIR", str(tmp_path / "attachments"))
    yield server
    server.close()


def test_read_email_fetches_body_peek_and_leaves_message_unread(icloud):
    uid = icloud.add_message("INBOX", simple_message("Lunch?", body="Noon at the usual place"))

    result = es._read_email(uid=str(uid))

    assert result["subject"] == "Lunch?"
    assert "Noon at the usual place" in result["body"]
    assert "\\Seen" not in icloud.flags("INBOX", uid)
    assert not any(cmd.endswith(b"(RFC822)") for cmd in icloud.commands)


def test_read_email_by_message_id(icloud):
    icloud.add_message("INBOX", simple_message("First", message_id="<first@example.com>"))
    uid = icloud.add_message("INBOX", simple_message("Second", message_id="<second@example.com>"))

    result = es._read_email(message_id="<second@example.com>")

    assert result["uid"] == str(uid)
    assert result["subject"] == "Second"


def test_download_attachment_reads_full_message_on_icloud(icloud):
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["Subject"] = "Invoice"
    msg["From"] = "billing@example.com"
    msg.set_content("See attached")
    msg.add_attachment(b"%PDF-1.4 invoice", maintype="application", subtype="pdf", filename="invoice.pdf")
    uid = icloud.add_message("INBOX", msg.as_bytes())

    result = es._download_attachment(str(uid), 0)

    assert result["filename"] == "invoice.pdf"
    with open(result["path"], "rb") as handle:
        assert handle.read() == b"%PDF-1.4 invoice"


def test_listing_still_uses_header_fetches(icloud, monkeypatch, tmp_path):
    install(monkeypatch, tmp_path, account_row(icloud))
    icloud.add_message("INBOX", simple_message("Listed"))

    assert listed(agent_tool("list_emails", max_results=5), "Subject") == ["Listed"]
    assert any(b"RFC822.HEADER" in cmd for cmd in icloud.commands)
