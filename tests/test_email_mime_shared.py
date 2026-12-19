"""The shared MIME module (src/email_mime.py) as the routes and MCP server use it.

* Outgoing To/Cc headers are structured addresses, so a non-ASCII display
  name no longer turns the whole header into one encoded-word that hides the
  address from servers and clients.
* A forwarded message (message/rfc822) is an attachment, not the body.
* Attachment indexes are a contract with the frontend and the download
  routes; they are pinned here.
"""
import email
import sqlite3
from pathlib import Path
from email import policy
from email.message import EmailMessage

import pytest

from mcp_servers import email_server as mcp
from routes.email import email_helpers as web
from src.email_mime import build_outbound

RECIPIENTS = 'Jörg Müller <jorg@example.de>, "Smith, John" <john@corp.example>'
EXPECTED = [("Jörg Müller", "jorg@example.de"), ("Smith, John", "john@corp.example")]


def _addresses(raw: str, header: str):
    parsed = email.message_from_string(raw, policy=policy.default)
    return [(a.display_name, a.addr_spec) for a in parsed[header].addresses]


def _header_line(raw: str, header: str) -> str:
    unfolded = raw.replace("\r\n", "\n").replace("\n ", " ")
    return next(line for line in unfolded.split("\n") if line.startswith(f"{header}:"))


def test_legacy_mime_header_hid_addresses_behind_one_encoded_word():
    """The bug: the old builder encoded the whole To value, address included."""
    from email.mime.text import MIMEText

    old = MIMEText("hi", "plain", "utf-8")
    old["To"] = RECIPIENTS
    assert "jorg@example.de" not in _header_line(old.as_string(), "To")


def test_outbound_keeps_addresses_readable_with_non_ascii_names():
    msg = build_outbound(
        from_header=("Zoë Ops", "ops@example.org"),
        to=RECIPIENTS,
        cc="Åsa <asa@example.se>",
        subject="Grüße\r\nBcc: injected@example.com",
        text="héllo",
        html_body="<p>héllo</p>",
        attachments=[("résumé.pdf", b"%PDF-1", "application/pdf")],
    )
    raw = msg.as_string()

    assert raw.isascii()
    assert "<jorg@example.de>" in _header_line(raw, "To")
    assert _addresses(raw, "To") == EXPECTED
    assert _addresses(raw, "Cc") == [("Åsa", "asa@example.se")]
    assert _addresses(raw, "From") == [("Zoë Ops", "ops@example.org")]
    parsed = email.message_from_string(raw, policy=policy.default)
    assert parsed["Subject"] == "Grüße Bcc: injected@example.com"
    assert "Bcc" not in parsed
    assert parsed.get_body(("plain",)).get_content().strip() == "héllo"
    assert parsed.get_body(("html",)).get_content().strip() == "<p>héllo</p>"
    [att] = list(parsed.iter_attachments())
    assert (att.get_filename(), att.get_content()) == ("résumé.pdf", b"%PDF-1")


def test_scheduled_delivery_sends_structured_recipients(tmp_path, monkeypatch):
    import routes.email.email_pollers as pollers

    db_path = tmp_path / "scheduled_emails.db"
    monkeypatch.setattr(web, "SCHEDULED_DB", db_path)
    monkeypatch.setattr(pollers, "SCHEDULED_DB", db_path)
    web._init_scheduled_db()
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO scheduled_emails (id, to_addr, cc, subject, body, attachments, send_at,"
        " created_at, status, account_id, owner) VALUES (?,?,?,?,?,?,?,?,'pending',?,?)",
        ("s1", RECIPIENTS, "Åsa <asa@example.se>", "Grüße", "Hallo", "[]",
         "2000-01-01T00:00:00", "1999-12-31T00:00:00", "acct", "alice"),
    )
    conn.commit()
    conn.close()

    sent = []

    class NoSentFolder:
        def __init__(self, *a, **k):
            raise OSError("no IMAP in this test")

    monkeypatch.setattr(pollers, "_get_email_config", lambda *a, **k: {"from_address": "alice@example.com"})
    monkeypatch.setattr(pollers, "_send_smtp_message", lambda cfg, frm, rcpts, message: sent.append((rcpts, message)))
    monkeypatch.setattr(pollers, "_imap", NoSentFolder)
    monkeypatch.setattr(pollers, "_cleanup_compose_uploads", lambda attachments: None)

    pollers._scheduled_poll_once()

    [(_, message)] = sent
    assert _addresses(message, "To") == EXPECTED
    assert _addresses(message, "Cc") == [("Åsa", "asa@example.se")]
    parsed = email.message_from_string(message, policy=policy.default)
    assert parsed["Subject"] == "Grüße"
    assert parsed["X-Odysseus-Ref"] == "s1"


def test_mcp_send_uses_structured_recipients(monkeypatch):
    sent = []

    class FakeSmtp:
        def send_message(self, msg, from_addr=None, to_addrs=None):
            sent.append(msg.as_string())

        def quit(self):
            pass

    monkeypatch.setattr(mcp, "_read_agent_email_confirm_setting", lambda: False)
    monkeypatch.setattr(mcp, "_resolve_send_config", lambda account=None: (None, {"from_address": "me@example.com"}))
    monkeypatch.setattr(mcp, "_smtp_connect", lambda *a, **k: FakeSmtp())
    monkeypatch.setattr(mcp, "_imap_connect", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))

    result = mcp._send_email(to=RECIPIENTS, subject="Grüße", body="Hallo")

    assert result["sent"] is True
    assert _addresses(sent[0], "To") == EXPECTED


# ── Body selection ──────────────────────────────────────────────────────────


def _forward(note: str | None):
    inner = EmailMessage()
    inner["Subject"] = "Original"
    inner.set_content("Original body")
    inner.add_alternative("<p>Original body</p>", subtype="html")
    outer = EmailMessage()
    outer["Subject"] = "Fwd: Original"
    if note is None:
        outer.make_mixed()
    else:
        outer.set_content(note)
    outer.add_attachment(inner, filename="original.eml")
    return email.message_from_bytes(outer.as_bytes())


@pytest.mark.parametrize("extract", [web._extract_text, mcp._extract_text], ids=["web", "mcp"])
def test_forwarded_message_body_is_not_the_main_body(extract):
    assert extract(_forward("See below.")).strip() == "See below."


def test_forwarded_html_is_not_the_main_html():
    assert web._extract_html(_forward("See below.")) is None


@pytest.mark.parametrize("extract", [web._extract_text, mcp._extract_text], ids=["web", "mcp"])
def test_bare_forward_still_shows_the_forwarded_text(extract):
    assert extract(_forward(None)).strip() == "Original body"
    assert web._extract_html(_forward(None)) == "<p>Original body</p>\n"


# ── Attachment indexes (frontend contract) ──────────────────────────────────


def _rich_message():
    inner = EmailMessage()
    inner["Subject"] = "Inner"
    inner.set_content("inner text")
    inner.add_attachment(b"inner-pdf", maintype="application", subtype="pdf", filename="inner.pdf")

    outer = EmailMessage()
    outer.set_content("hello")
    outer.add_alternative('<p>hello <img src="cid:logo"></p>', subtype="html")
    outer.get_payload()[1].add_related(b"PNG", maintype="image", subtype="png", cid="<logo>")
    outer.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="=?utf-8?q?r=C3=A9sum=C3=A9.pdf?=")
    outer.add_attachment(inner, filename="Inner message")
    outer.add_attachment("notes", subtype="plain", filename="notes.txt")
    return email.message_from_bytes(outer.as_bytes())


EXPECTED_ATTACHMENTS = [
    (0, "attachment_0.png", "image/png", True, "logo"),
    (1, "résumé.pdf", "application/pdf", False, ""),
    (2, "Inner message.eml", "message/rfc822", False, ""),
    (3, "inner.pdf", "application/pdf", False, ""),
    (4, "notes.txt", "text/plain", False, ""),
]


def test_attachment_indexes_are_pinned():
    listed = web._list_attachments_from_msg(_rich_message())
    assert [
        (a["index"], a["filename"], a["content_type"], a["is_inline"], a["content_id"]) for a in listed
    ] == EXPECTED_ATTACHMENTS


def test_mcp_attachment_indexes_match_the_web_reader():
    web_listed = web._list_attachments_from_msg(_rich_message())
    mcp_listed = mcp._list_attachments_from_msg(_rich_message())
    assert [(a["index"], a["filename"]) for a in mcp_listed] == [(a["index"], a["filename"]) for a in web_listed]


@pytest.mark.parametrize("module", [web, mcp], ids=["web", "mcp"])
def test_extracted_file_matches_its_listed_index(module, tmp_path):
    msg = _rich_message()
    expected_bytes = {0: b"PNG", 1: b"%PDF", 3: b"inner-pdf"}
    for index, name, *_ in EXPECTED_ATTACHMENTS:
        path = Path(module._extract_attachment_to_disk(msg, index, tmp_path / str(index)))
        assert path.name == name
        data = path.read_bytes()
        if index == 2:
            assert b"inner text" in data and b"inner.pdf" in data
        elif index == 4:
            assert data.strip() == b"notes"
        else:
            assert data == expected_bytes[index]
    assert module._extract_attachment_to_disk(msg, len(EXPECTED_ATTACHMENTS), tmp_path / "x") is None
