"""Regression tests for Gmail FLAGS placement in list rows.

imaplib hands back UID FETCH responses as an interleaved list of
``(meta, literal)`` tuples and bare ``bytes`` elements. Dovecot sends FLAGS
before the RFC822.HEADER literal, so they sit inside the tuple meta; Gmail
sends FLAGS *after* the literal, as a bare ``b' FLAGS (\\Seen))'`` element.
An old grouping loop only looked at tuples, so on Gmail every message lost
its FLAGS and rendered as unread/unflagged in the email library.

The routes now read FETCH responses through IMAPClient (ImapSession), whose
parser is fed exactly these imaplib shapes; the list row must keep the
flags, size and header of each message either way.
"""

from imapclient.response_parser import parse_fetch_response

from routes.email_routes import _parse_email_list_record


def _literal(meta: bytes, body: bytes) -> tuple[bytes, bytes]:
    return (meta + b" {%d}" % len(body), body)


# Captured shape of a real Gmail response to
# UID FETCH a,b (UID FLAGS RFC822.HEADER RFC822.SIZE):
GMAIL_RESPONSE = [
    _literal(b"10779 (UID 18723 RFC822.SIZE 54308 RFC822.HEADER", b"Subject: read one\r\n\r\n"),
    rb" FLAGS (\Seen))",
    _literal(b"10780 (UID 18724 RFC822.SIZE 124310 RFC822.HEADER", b"Subject: unread one\r\n\r\n"),
    rb" FLAGS ())",
]

# Dovecot puts FLAGS before the literal and terminates with a bare b')'.
DOVECOT_RESPONSE = [
    _literal(rb"1 (UID 5 FLAGS (\Seen) RFC822.SIZE 100 RFC822.HEADER", b"Subject: hi\r\n\r\n"),
    b")",
    _literal(b"2 (UID 6 FLAGS () RFC822.SIZE 90 RFC822.HEADER", b"Subject: new\r\n\r\n"),
    b")",
]


def _rows(response):
    parsed = parse_fetch_response(response, uid_is_key=True)
    return [_parse_email_list_record(uid, data) for uid, data in parsed.items()]


def test_gmail_post_literal_flags_attach_to_their_own_message():
    first, second = _rows(GMAIL_RESPONSE)

    assert first["uid"] == "18723"
    assert first["flags"] == r"\Seen"
    assert first["is_read"] is True
    assert first["subject"] == "read one"

    assert second["uid"] == "18724"
    assert second["flags"] == ""
    assert second["is_read"] is False
    assert second["subject"] == "unread one"


def test_dovecot_pre_literal_flags_unchanged():
    first, second = _rows(DOVECOT_RESPONSE)

    assert first["flags"] == r"\Seen"
    assert second["flags"] == ""
    assert second["subject"] == "new"


def test_size_and_uid_survive_parsing():
    rows = _rows(GMAIL_RESPONSE)
    assert [r["size"] for r in rows] == [54308, 124310]
    assert [r["uid"] for r in rows] == ["18723", "18724"]


def test_empty_and_headerless_inputs():
    assert _parse_email_list_record("1", None) is None
    assert _parse_email_list_record("1", {}) is None
    # FLAGS without a header literal makes no row and must not crash.
    assert _parse_email_list_record("1", {b"FLAGS": (b"\\Seen",)}) is None
