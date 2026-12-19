"""Non-ASCII IMAP search: UTF-8 literals, BADCHARSET fallback, Gmail X-GM-RAW.

``imaplib`` encodes command arguments as ASCII, so a search for "Müller"
raised ``UnicodeEncodeError`` before reaching the server. These tests drive
the real ``imaplib`` client against a scripted server and check the bytes it
sends.
"""
import pytest

from tests.helpers.fake_imap import fake_imap

# A tiny mailbox: uid -> searchable text per key.
MAILBOX = {
    3: {"FROM": "Jörg Müller <j@example.de>", "SUBJECT": "Termin", "TEXT": "Hallo"},
    5: {"FROM": "a@example.com", "SUBJECT": "Grüße von Müller", "TEXT": "report"},
    8: {"FROM": "b@example.com", "SUBJECT": "Grüße", "TEXT": "nothing"},
}


def _key_of(criteria: bytes) -> str:
    """The search key right before the literal (the last criterion)."""
    text = criteria.decode("ascii")
    for key in ("HEADER Content-Disposition", "HEADER Content-Type", "X-GM-RAW",
                "FROM", "TO", "CC", "SUBJECT", "TEXT"):
        if text.endswith(key):
            return key
    raise AssertionError(f"no key at the end of {text!r}")


def utf8_server(criteria, literal):
    if literal is None:
        return []
    assert criteria.startswith(b"CHARSET UTF-8 ")
    term = literal.decode("utf-8")
    key = _key_of(criteria)
    return [uid for uid, fields in MAILBOX.items() if term in fields.get(key, "")]


def test_plain_imaplib_cannot_send_a_non_ascii_search():
    from routes.email.email_routes import _email_imap_search_criteria

    with fake_imap(utf8_server) as (conn, _):
        with pytest.raises(UnicodeEncodeError):
            conn.uid("SEARCH", None, _email_imap_search_criteria("Müller"))


def _session(conn):
    """The web routes search through ImapSession (IMAPClient) over the
    same imaplib connection."""
    from src.email_imap import ImapSession

    return ImapSession(conn, timeout=5)


def test_web_search_sends_non_ascii_terms_as_utf8_literals():
    from routes.email.email_routes import _EMAIL_IMAP_SEARCH_KEYS, _email_imap_search

    with fake_imap(utf8_server) as (conn, commands):
        uids = _email_imap_search(_session(conn), "Müller")

    assert uids == ["3", "5"]
    assert {literal for _, literal in commands} == {"Müller".encode("utf-8")}
    assert [_key_of(c) for c, _ in commands] == list(_EMAIL_IMAP_SEARCH_KEYS)


def test_web_search_intersects_terms_and_keeps_ascii_terms_inline():
    from routes.email.email_routes import _email_imap_search

    with fake_imap(utf8_server) as (conn, commands):
        uids = _email_imap_search(_session(conn), "Müller Grüße report")

    # Every term must match: only uid 5 has Müller, Grüße and "report".
    # The fake ignores inline criteria, so the ASCII term is checked on the wire.
    assert uids == ["5"]
    assert all(b'"report"' in criteria for criteria, _ in commands)


def test_ascii_search_is_unchanged():
    from routes.email.email_routes import _email_imap_search, _email_imap_search_criteria

    with fake_imap(lambda c, l: [7]) as (conn, commands):
        uids = _email_imap_search(_session(conn), "invoice")

    assert uids == ["7"]
    assert commands == [(b"UID SEARCH " + _email_imap_search_criteria("invoice").encode(), None)]


def test_badcharset_falls_back_to_us_ascii_criteria():
    from routes.email.email_routes import _email_imap_search, _email_imap_search_criteria

    def server(criteria, literal):
        if literal is not None:
            return "NO [BADCHARSET (US-ASCII)] charset not supported"
        return [3]

    with fake_imap(server) as (conn, commands):
        uids = _email_imap_search(_session(conn), "Müller")

    assert uids == ["3"]
    last_criteria, last_literal = commands[-1]
    assert last_literal is None
    assert last_criteria == b"UID SEARCH " + _email_imap_search_criteria("Muller").encode()


def test_gmail_uses_one_x_gm_raw_search():
    from routes.email.email_routes import _email_imap_search

    with fake_imap(lambda c, l: [9, 2], capabilities=("IMAP4rev1", "X-GM-EXT-1")) as (conn, commands):
        uids = _email_imap_search(_session(conn), "from:Müller Grüße")

    assert uids == ["2", "9"]
    assert commands == [(b"UID SEARCH CHARSET UTF-8 X-GM-RAW", "from:Müller Grüße".encode("utf-8"))]


def _mcp_search(monkeypatch, tmp_path, conn, query, **kwargs):
    from mcp_servers import email_server as srv

    # Single-user mode with no stored accounts and a throwaway summary cache.
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("EMAIL_CACHE_DB", str(tmp_path / "cache.db"))
    monkeypatch.setattr(srv, "_read_accounts_from_db", lambda: [])
    monkeypatch.setattr(srv, "_indexed_search_emails", lambda *a, **k: None)
    from src.email_imap import ImapSession

    monkeypatch.setattr(srv, "_imap_connect", lambda *a, **k: ImapSession(conn, timeout=5))
    monkeypatch.setattr(conn, "logout", lambda: ("BYE", []))
    return srv._search_emails(query, folders=["INBOX"], **kwargs)


def test_mcp_search_sends_utf8_literal_with_date_criteria(monkeypatch, tmp_path):
    with fake_imap(lambda c, l: []) as (conn, commands):
        result = _mcp_search(monkeypatch, tmp_path, conn, "Müller", date_from="2026-01-01")

    assert result == []
    searches = [(c, l) for c, l in commands if c.startswith(b"UID SEARCH")]
    assert searches, commands
    for criteria, literal in searches:
        assert literal == "Müller".encode("utf-8")
        assert criteria.startswith(b"UID SEARCH CHARSET UTF-8 ")
        assert b"SINCE" in criteria


def test_mcp_search_falls_back_to_folded_ascii(monkeypatch, tmp_path):
    def server(criteria, literal):
        return "NO [BADCHARSET (US-ASCII)] no" if literal is not None else []

    with fake_imap(server) as (conn, commands):
        _mcp_search(monkeypatch, tmp_path, conn, "Müller")

    ascii_searches = [c for c, l in commands if c.startswith(b"UID SEARCH") and l is None]
    assert ascii_searches and b'FROM "Muller"' in ascii_searches[-1]
