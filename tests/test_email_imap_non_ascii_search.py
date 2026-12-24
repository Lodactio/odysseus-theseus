"""Non-ASCII IMAP search: UTF-8 literals, BADCHARSET fallback, Gmail X-GM-RAW.

``imaplib`` encodes command arguments as ASCII, so a search for "Müller"
raised ``UnicodeEncodeError`` before reaching the server. These tests drive
the real ``imaplib`` client against a scripted server and check the bytes it
sends.
"""
import asyncio
from datetime import datetime, timezone

import pytest

from src.email_imap import ImapSession
from src.mail import interface as mail
from src.mail.contract import SearchRequest, app_caller
from src.mail.server import lists
from src.mail.server.lists import _any_key
from tests.helpers.fake_imap import fake_imap
from tests.helpers.mail_accounts import account_row, install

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
    with fake_imap(utf8_server) as (conn, _):
        with pytest.raises(UnicodeEncodeError):
            conn.uid("SEARCH", None, _any_key("Müller"))


def _search(monkeypatch, tmp_path, conn, query, **request) -> list[str]:
    """Search INBOX over ``conn``: the UIDs the server found, not the rows."""
    install(monkeypatch, tmp_path, account_row())
    monkeypatch.setattr(conn, "logout", lambda: ("BYE", []))
    monkeypatch.setattr("src.mail.server.connections.open_imap", lambda *_args: ImapSession(conn, timeout=5))
    monkeypatch.setattr("src.mail.server.connections.as_session", lambda connection, *_args: connection)
    found = []

    def rows(_session, _box, _folder, uids, _epoch, **_known):
        found.extend(uids)
        return []

    monkeypatch.setattr(lists, "_rows", rows)
    asyncio.run(mail.search_messages(
        app_caller("alice"), SearchRequest(query=query, folders=("INBOX",), **request), "acct"))
    return sorted(found, key=int)


def _searches(commands):
    return [(criteria, literal) for criteria, literal in commands if criteria.startswith(b"UID SEARCH")]


def test_search_sends_non_ascii_terms_as_utf8_literals(monkeypatch, tmp_path):
    with fake_imap(utf8_server) as (conn, commands):
        assert _search(monkeypatch, tmp_path, conn, "Müller") == ["3", "5"]
    assert {literal for _, literal in _searches(commands)} == {"Müller".encode("utf-8")}
    assert [_key_of(criteria) for criteria, _ in _searches(commands)] == list(lists._SEARCH_KEYS)


def test_search_intersects_terms_and_keeps_ascii_terms_inline(monkeypatch, tmp_path):
    with fake_imap(utf8_server) as (conn, commands):
        # Every term must match: only uid 5 has Müller, Grüße and "report".
        # The fake ignores inline criteria, so the ASCII term is checked on the wire.
        assert _search(monkeypatch, tmp_path, conn, "Müller Grüße report") == ["5"]
    assert all(b'"report"' in criteria for criteria, _ in _searches(commands))


def test_ascii_search_is_one_command(monkeypatch, tmp_path):
    with fake_imap(lambda c, l: [7]) as (conn, commands):
        assert _search(monkeypatch, tmp_path, conn, "invoice") == ["7"]
    assert _searches(commands) == [(f'UID SEARCH ({_any_key("invoice")})'.encode(), None)]


def test_badcharset_falls_back_to_us_ascii_criteria(monkeypatch, tmp_path):
    def server(criteria, literal):
        if literal is not None:
            return "NO [BADCHARSET (US-ASCII)] charset not supported"
        return [3]

    with fake_imap(server) as (conn, commands):
        assert _search(monkeypatch, tmp_path, conn, "Müller") == ["3"]
    assert _searches(commands)[-1] == (f'UID SEARCH ({_any_key("Muller")})'.encode(), None)


def test_gmail_uses_one_x_gm_raw_search(monkeypatch, tmp_path):
    with fake_imap(lambda c, l: [9, 2], capabilities=("IMAP4rev1", "X-GM-EXT-1")) as (conn, commands):
        assert _search(monkeypatch, tmp_path, conn, "from:Müller Grüße") == ["2", "9"]
    assert _searches(commands) == [
        (b"UID SEARCH CHARSET UTF-8 X-GM-RAW", "from:Müller Grüße".encode("utf-8"))]


def test_non_ascii_search_keeps_the_date_criteria(monkeypatch, tmp_path):
    with fake_imap(lambda c, l: []) as (conn, commands):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        assert _search(monkeypatch, tmp_path, conn, "Müller", sent_from=start) == []
    assert _searches(commands)
    for criteria, literal in _searches(commands):
        assert literal == "Müller".encode("utf-8")
        assert criteria.startswith(b"UID SEARCH CHARSET UTF-8 ") and b"SENTSINCE" in criteria
