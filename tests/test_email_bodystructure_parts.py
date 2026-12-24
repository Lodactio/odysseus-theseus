"""BODYSTRUCTURE part fetches for the reader and the attachment routes.

The attachment index contract (``src.email_mime.attachment_parts``) must not
move: every representative message below is fetched part by part over the
in-memory IMAP server and checked against a full parse of the same bytes.
"""

import asyncio
import base64
import email
from email.message import EmailMessage

import pytest

from routes.email import email_helpers
from routes.email import email_routes as er
from src import email_bodystructure as bs
from src import email_mime
from tests.helpers.fake_imap_server import FakeImapServer, session_factory, simple_message


def _routes(monkeypatch, tmp_path, server):
    database = tmp_path / "email.db"
    monkeypatch.setattr(email_helpers, "SCHEDULED_DB", database)
    monkeypatch.setattr(er, "SCHEDULED_DB", database)
    monkeypatch.setattr(email_helpers, "ATTACHMENTS_DIR", tmp_path / "attachments")
    email_helpers._init_scheduled_db()
    monkeypatch.setattr(er, "_start_poller", lambda: None)
    monkeypatch.setattr("routes.email.email_helpers._imap_session", session_factory(server))
    router = er.setup_email_routes()
    endpoints = {getattr(r, "name", ""): r.endpoint for r in router.routes}

    def call(name, *args, **kwargs):
        result = endpoints[name](*args, **kwargs)
        return asyncio.run(result) if asyncio.iscoroutine(result) else result

    return call


@pytest.fixture
def server():
    with FakeImapServer(capabilities=("IMAP4rev1", "MOVE", "UIDPLUS")) as srv:
        yield srv


# ── representative messages ──────────────────────────────────────────────────

def _wire(msg) -> bytes:
    """A message as it sits on an IMAP server: CRLF line endings."""
    return msg.as_bytes(policy=msg.policy.clone(linesep="\r\n"))


def _base(subject="Mixed"):
    msg = EmailMessage()
    msg["From"] = "Bob <bob@example.com>"
    msg["To"] = "alice@example.com"
    msg["Subject"] = subject
    msg["Message-ID"] = f"<{subject.replace(' ', '-')}@example.com>"
    msg["Date"] = "Mon, 01 Jun 2026 10:00:00 +0000"
    return msg


def _forwarded():
    inner = _base("Inner")
    inner.set_content("inner body")
    inner.add_attachment(b"inner pdf", maintype="application", subtype="pdf", filename="inner.pdf")
    return inner


def nested_alternative_with_files():
    msg = _base("Nested")
    msg.set_content("plain body")
    msg.add_alternative("<p>html body</p>", subtype="html")
    msg.add_attachment(b"%PDF one", maintype="application", subtype="pdf", filename="one.pdf")
    msg.add_attachment(b"a,b\n1,2\n", maintype="text", subtype="csv", filename="data.csv")
    msg.add_attachment(b"text file", maintype="text", subtype="plain", filename="notes.txt")
    return _wire(msg)


def inline_images():
    msg = _base("Related")
    msg.set_content("plain")
    msg.add_alternative('<p>logo <img src="cid:logo@x"></p>', subtype="html")
    html = msg.get_payload()[1]
    html.add_related(b"\x89PNG logo", maintype="image", subtype="png", cid="<logo@x>", filename="logo.png")
    msg.add_attachment(b"\x89PNG photo", maintype="image", subtype="png", filename="photo.png")
    return _wire(msg)


def attached_message():
    msg = _base("Forward")
    msg.set_content("see forwarded")
    msg.add_attachment(_forwarded(), filename="fwd.eml")
    msg.add_attachment(b"after", maintype="application", subtype="octet-stream", filename="after.bin")
    return _wire(msg)


def unnamed_inline_rfc822():
    """A message/rfc822 part with no filename and no attachment disposition
    is not listed itself, but the files inside it are."""
    outer = _base("Digesty")
    outer.set_content("outer text")
    outer.add_attachment(_forwarded())
    part = outer.get_payload()[1]
    del part["Content-Disposition"]
    return _wire(outer)


def calendar_parts():
    ics = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nSUMMARY:Sync\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    msg = _base("Invite")
    msg.set_content("You are invited")
    msg.add_alternative("<p>invited</p>", subtype="html")
    msg.get_payload()  # multipart/alternative
    cal = EmailMessage()
    cal.set_content(ics, subtype="calendar", params={"method": "REQUEST"})
    msg.attach(cal)
    msg.make_mixed()
    msg.add_attachment(ics.encode(), maintype="text", subtype="calendar", filename="invite.ics")
    return _wire(msg)


def attached_text_and_html_files():
    msg = _base("Text files")
    msg.set_content("body")
    msg.add_attachment("<b>page</b>", subtype="html", filename="page.html")
    msg.add_attachment("plain file", filename="file.txt")
    return _wire(msg)


def non_ascii_filename():
    msg = _base("Umlaut")
    msg.set_content("body")
    msg.add_attachment(b"data", maintype="application", subtype="octet-stream", filename="Bericht über Ärger.pdf")
    return _wire(msg)


def headerless_part():
    raw = (
        "From: bob@example.com\r\nTo: alice@example.com\r\nSubject: Bare\r\nMessage-ID: <bare@x>\r\n"
        "MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=\"BB\"\r\n\r\n"
        "--BB\r\n\r\nno headers here\r\n"
        "--BB\r\nContent-Type: application/zip\r\nContent-Disposition: attachment; filename=a.zip\r\n"
        "Content-Transfer-Encoding: base64\r\n\r\n" + base64.b64encode(b"PK zip").decode() + "\r\n"
        "--BB--\r\n"
    )
    return raw.encode()


REPRESENTATIVE = {
    "nested": nested_alternative_with_files,
    "inline_images": inline_images,
    "attached_message": attached_message,
    "unnamed_inline_rfc822": unnamed_inline_rfc822,
    "calendar": calendar_parts,
    "text_and_html_files": attached_text_and_html_files,
    "non_ascii_filename": non_ascii_filename,
    "headerless_part": headerless_part,
}


# ── the mapping matches attachment_parts ─────────────────────────────────────

@pytest.mark.parametrize("name", sorted(REPRESENTATIVE))
def test_structure_mapping_matches_attachment_parts(server, name):
    raw = REPRESENTATIVE[name]()
    uid = server.add_message("INBOX", raw)
    expected = email_mime.list_attachments(email.message_from_bytes(raw))
    assert expected, "every representative message has attachments"
    conn = session_factory(server)()
    try:
        conn.select("INBOX", readonly=True)
        root = er._structure_tree(conn, uid)
        nodes = bs.attachment_nodes(root)
        assert [n.mime_type for n in nodes] == [a["content_type"] for a in expected]
        for index, att in enumerate(expected):
            pruned = email.message_from_bytes(er._pruned_attachment_message(conn, uid, index=index))
            # Same index list on the pruned copy...
            listed = email_mime.list_attachments(pruned)
            assert [(a["index"], a["filename"], a["content_type"], a["content_id"]) for a in listed] == [
                (a["index"], a["filename"], a["content_type"], a["content_id"]) for a in expected
            ]
            # ...and the wanted part carries the exact payload.
            part = email_mime.attachment_parts(pruned)[index]
            full = email_mime.attachment_parts(email.message_from_bytes(raw))[index]
            assert email_mime.attachment_payload(part) == email_mime.attachment_payload(full), (name, index)
    finally:
        conn.logout()


@pytest.mark.parametrize("name", sorted(REPRESENTATIVE))
def test_download_route_fetches_only_the_wanted_part(monkeypatch, tmp_path, server, name):
    raw = REPRESENTATIVE[name]()
    uid = server.add_message("INBOX", raw)
    call = _routes(monkeypatch, tmp_path, server)
    full = email.message_from_bytes(raw)
    for index, part in enumerate(email_mime.attachment_parts(full)):
        response = call("download_attachment", str(uid), index, folder="INBOX", account_id="acct", owner="alice")
        with open(response.path, "rb") as handle:
            assert handle.read() == email_mime.attachment_payload(part), (name, index)
    assert not any(b"BODY.PEEK[]" in c or c.endswith(b"(RFC822)") for c in server.commands)


def test_download_out_of_range_index_still_reports_not_found(monkeypatch, tmp_path, server):
    uid = server.add_message("INBOX", nested_alternative_with_files())
    call = _routes(monkeypatch, tmp_path, server)
    assert call("download_attachment", str(uid), 9, folder="INBOX", account_id="acct", owner="alice") == {
        "error": "Attachment index 9 not found"
    }


def test_inline_image_is_found_by_content_id_without_the_whole_message(monkeypatch, tmp_path, server):
    uid = server.add_message("INBOX", inline_images())
    call = _routes(monkeypatch, tmp_path, server)
    response = call("inline_image", str(uid), cid="logo@x", folder="INBOX", account_id="acct", owner="alice")
    with open(response.path, "rb") as handle:
        assert handle.read() == b"\x89PNG logo"
    assert not any(b"BODY.PEEK[]" in c for c in server.commands)


def test_attachment_path_route_uses_the_same_indexes(monkeypatch, tmp_path, server):
    raw = attached_message()
    uid = server.add_message("INBOX", raw)
    call = _routes(monkeypatch, tmp_path, server)
    result = call("get_attachment_path", str(uid), 0, folder="INBOX", account_id="acct", owner="alice")
    assert result["filename"] == "fwd.eml"
    with open(result["path"], "rb") as handle:
        assert email.message_from_bytes(handle.read()).get_payload()[0]["Subject"] == "Inner"


# ── fallbacks ────────────────────────────────────────────────────────────────

def digest_message():
    return (
        "From: bob@example.com\r\nSubject: Digest\r\nMIME-Version: 1.0\r\n"
        "Content-Type: multipart/mixed; boundary=\"OUT\"\r\n\r\n"
        "--OUT\r\nContent-Type: text/plain\r\n\r\nintro\r\n"
        "--OUT\r\nContent-Type: multipart/digest; boundary=\"DG\"\r\n\r\n"
        "--DG\r\n\r\nSubject: one\r\nContent-Type: application/pdf\r\n\r\npdfdata\r\n"
        "--DG--\r\n"
        "--OUT--\r\n"
    ).encode()


def test_digest_is_ambiguous_and_falls_back_to_the_whole_message(monkeypatch, tmp_path, server):
    raw = digest_message()
    uid = server.add_message("INBOX", raw)
    conn = session_factory(server)()
    try:
        conn.select("INBOX", readonly=True)
        with pytest.raises(bs.Unsupported):
            er._pruned_attachment_message(conn, uid, index=0)
    finally:
        conn.logout()
    call = _routes(monkeypatch, tmp_path, server)
    expected = email_mime.attachment_parts(email.message_from_bytes(raw))
    response = call("download_attachment", str(uid), 0, folder="INBOX", account_id="acct", owner="alice")
    with open(response.path, "rb") as handle:
        assert handle.read() == email_mime.attachment_payload(expected[0])
    assert any(c.endswith(b"(RFC822)") for c in server.commands)


def test_header_and_server_disagreement_is_unsupported():
    root = bs.parse_structure((b"TEXT", b"PLAIN", None, None, None, b"7BIT", 3, 1))
    with pytest.raises(bs.Unsupported):
        bs.bind_headers(root, {"HEADER": b"Content-Type: application/pdf\r\n\r\n"})


def test_server_refusing_bodystructure_falls_back(monkeypatch, tmp_path):
    with FakeImapServer(capabilities=("IMAP4rev1",), refuse_fetch_items=("BODYSTRUCTURE",)) as server:
        raw = nested_alternative_with_files()
        uid = server.add_message("INBOX", raw)
        call = _routes(monkeypatch, tmp_path, server)
        response = call("download_attachment", str(uid), 0, folder="INBOX", account_id="acct", owner="alice")
        with open(response.path, "rb") as handle:
            assert handle.read() == b"%PDF one"
        read = call("read_email_by_uid", str(uid), folder="INBOX", account_id="acct",
                    mark_seen=False, full=False, owner="alice")
        assert read["body"].strip() == "plain body"


# ── the reader ───────────────────────────────────────────────────────────────

def _big_attachment_then_html(html_text: str, attachment_size: int = 600 * 1024):
    """An HTML body placed after an attachment larger than the reader's
    384 KB preview: the old preview cut the body off entirely."""
    raw = (
        "From: bob@example.com\r\nTo: alice@example.com\r\nSubject: Big\r\nMessage-ID: <big@x>\r\n"
        "MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=\"MX\"\r\n\r\n"
        "--MX\r\nContent-Type: application/octet-stream\r\nContent-Disposition: attachment; filename=big.bin\r\n"
        "Content-Transfer-Encoding: base64\r\n\r\n"
        + base64.encodebytes(b"\0" * attachment_size).decode().replace("\n", "\r\n")
        + "--MX\r\nContent-Type: text/html; charset=iso-8859-1\r\nContent-Transfer-Encoding: quoted-printable\r\n\r\n"
        + html_text + "\r\n"
        "--MX--\r\n"
    )
    return raw.encode("latin-1")


def _read(call, uid):
    return call("read_email_by_uid", str(uid), folder="INBOX", account_id="acct",
                mark_seen=False, full=False, owner="alice")


def test_reader_fetches_the_html_part_after_a_large_attachment(monkeypatch, tmp_path, server):
    uid = server.add_message("INBOX", _big_attachment_then_html("<p>Gr=FC=DFe at the end</p>"))
    call = _routes(monkeypatch, tmp_path, server)

    result = _read(call, uid)

    assert result["body_html"] == "<p>Grüße at the end</p>"
    assert "Grüße at the end" in result["body"]
    assert result["body_truncated"] is False
    # The body part came by section; the attachment was never downloaded.
    assert any(b"BODY.PEEK[2]" in c for c in server.commands)
    assert not any(b"BODY.PEEK[1]" in c and b"MIME" not in c for c in server.commands)


def test_reader_result_matches_a_full_parse_for_representative_messages(monkeypatch, tmp_path, server):
    call = _routes(monkeypatch, tmp_path, server)
    for name, build in sorted(REPRESENTATIVE.items()):
        raw = build()
        uid = server.add_message("INBOX", raw)
        full = email.message_from_bytes(raw)
        result = _read(call, uid)
        assert result["body"] == email_mime.extract_text(full), name
        assert result["body_html"] == email_mime.extract_html(full), name


def test_reader_structure_path_matches_a_full_parse(monkeypatch, tmp_path, server):
    """Force the part-by-part path (tiny preview) on every representative
    message: the body equals what a full parse extracts."""
    monkeypatch.setattr(er, "_PREVIEW_BYTES", 16)
    call = _routes(monkeypatch, tmp_path, server)
    for name, build in sorted(REPRESENTATIVE.items()):
        raw = build()
        uid = server.add_message("INBOX", raw)
        full = email.message_from_bytes(raw)
        result = _read(call, uid)
        assert result["body"] == email_mime.extract_text(full), name
        assert result["body_html"] == email_mime.extract_html(full), name
        assert result["body_truncated"] is False, name


def test_reader_body_over_the_size_guard_is_cut_and_says_so(monkeypatch, tmp_path, server):
    monkeypatch.setattr(bs, "READER_BODY_MAX_BYTES", 2000)
    monkeypatch.setattr(er, "_PREVIEW_BYTES", 1000)
    long_html = "<p>" + ("word " * 2000) + "</p>"
    uid = server.add_message("INBOX", _big_attachment_then_html(long_html, attachment_size=4000))
    call = _routes(monkeypatch, tmp_path, server)

    result = _read(call, uid)

    assert result["body_truncated"] is True
    assert result["body_html"].startswith("<p>word word")
    assert len(result["body_html"]) <= 2000


def test_single_part_message_over_the_preview_is_completed(monkeypatch, tmp_path, server):
    monkeypatch.setattr(er, "_PREVIEW_BYTES", 64)
    body = "line of text\r\n" * 40
    uid = server.add_message("INBOX", simple_message("Long", body=body))
    call = _routes(monkeypatch, tmp_path, server)

    result = _read(call, uid)

    raw = server.folders["INBOX"].messages[uid].raw
    assert result["body"] == email_mime.extract_text(email.message_from_bytes(raw))
    assert result["body"].count("line of text") == 40
    assert result["body_truncated"] is False
    assert any(b"BODY.PEEK[1]" in c for c in server.commands)


# ── units ────────────────────────────────────────────────────────────────────

def test_section_numbers_follow_rfc3501():
    # multipart/mixed: text, message/rfc822 (multipart inside), image.
    inner = ([(b"TEXT", b"PLAIN", None, None, None, b"7BIT", 3, 1),
              (b"APPLICATION", b"PDF", None, None, None, b"BASE64", 8)], b"MIXED")
    structure = (
        [
            (b"TEXT", b"PLAIN", None, None, None, b"7BIT", 3, 1),
            (b"MESSAGE", b"RFC822", None, None, None, b"7BIT", 100, None, inner, 5),
            (b"IMAGE", b"PNG", None, None, None, b"BASE64", 10),
        ],
        b"MIXED",
    )
    root = bs.parse_structure(structure)
    got = [(n.section, n.header_ref, n.mime_type) for n in root.walk()]
    assert got == [
        ("", "HEADER", "multipart/mixed"),
        ("1", "1.MIME", "text/plain"),
        ("2", "2.MIME", "message/rfc822"),
        ("2", "2.HEADER", "multipart/mixed"),
        ("2.1", "2.1.MIME", "text/plain"),
        ("2.2", "2.2.MIME", "application/pdf"),
        ("3", "3.MIME", "image/png"),
    ]
    single = bs.parse_structure((b"TEXT", b"HTML", None, None, None, b"QUOTED-PRINTABLE", 9, 1))
    assert (single.section, single.header_ref) == ("1", "HEADER")


def test_too_many_parts_is_unsupported(monkeypatch):
    monkeypatch.setattr(bs, "MAX_PARTS", 3)
    leaf = (b"TEXT", b"PLAIN", None, None, None, b"7BIT", 1, 1)
    with pytest.raises(bs.Unsupported):
        bs.parse_structure(([leaf, leaf, leaf], b"MIXED"))


def test_body_fetch_plan_respects_the_budget():
    nodes = [bs.Node(section="1", header_ref="1.MIME", mime_type="text/plain", size=10),
             bs.Node(section="2", header_ref="2.MIME", mime_type="text/html", size=50),
             bs.Node(section="3", header_ref="3.MIME", mime_type="text/plain", size=5)]
    assert bs.body_fetch_plan(nodes, budget=40) == ({"1": None, "2": 30}, True)
    assert bs.body_fetch_plan(nodes, budget=100) == ({"1": None, "2": None, "3": None}, False)
