"""Special-use folders and the search for reply context, driven end to end
against an in-memory IMAP server."""
import asyncio

import pytest

from routes.email import email_helpers
from src.mail.server import folders
from tests.helpers.fake_imap_server import FakeImapServer, session_factory, simple_message
from tests.helpers.mail_accounts import account_row, install


@pytest.fixture
def imap_server():
    with FakeImapServer() as server:
        yield server


def _folders(server, *specs):
    for name, flags in specs:
        server.add_folder(name, flags=flags)


def _found(conn):
    listing = folders.listing(conn)
    return [folders.match(listing, "", role) for role in ("sent", "drafts", "junk")]


@pytest.fixture
def connection(imap_server):
    conn = session_factory(imap_server)()
    yield conn
    conn.logout()


def test_special_use_flags_win_over_common_names(imap_server, connection):
    _folders(imap_server,
             ("Sent", ()), ("Gesendete Objekte", ("\\Sent",)),
             ("Drafts", ()), ("Entw\u00fcrfe", ("\\Drafts",)),
             ("Spam", ()), ("Werbung", ("\\Junk",)))
    assert _found(connection) == ["Gesendete Objekte", "Entw\u00fcrfe", "Werbung"]


def test_common_names_without_special_use_flags(imap_server, connection):
    _folders(imap_server, ("[Gmail]/Sent Mail", ()), ("[Gmail]/Drafts", ()), ("[Gmail]/Spam", ()))
    assert _found(connection) == ["[Gmail]/Sent Mail", "[Gmail]/Drafts", "[Gmail]/Spam"]


def test_no_folder_when_nothing_matches(connection):
    assert _found(connection) == [None, None, None]


def test_no_folder_when_list_is_refused():
    with FakeImapServer(refuse={"LIST": "NO listing disabled"}) as server:
        conn = session_factory(server)()
        try:
            assert _found(conn) == [None, None, None]
        finally:
            conn.logout()


def test_reply_context_skips_unknown_senders(imap_server, monkeypatch, tmp_path):
    imap_server.add_message("INBOX", simple_message("Project Alpha", sender="Carol <carol@x>"))
    install(monkeypatch, tmp_path, account_row(imap_server))
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda owner: False)

    snippets, terms = asyncio.run(email_helpers._pre_retrieve_context(
        "About Project Alpha.", "Mallory <mallory@x>", owner="alice",
    ))

    assert (snippets, terms) == ([], [])
    assert b'UID SEARCH (FROM "mallory@x")' in imap_server.commands


def test_reply_context_finds_earlier_mail_mentioning_the_terms(imap_server, monkeypatch, tmp_path):
    imap_server.add_message("INBOX", simple_message("Hello", sender="Bob <bob@x>", body="Hi."))
    imap_server.add_message("INBOX", simple_message(
        "Kickoff", sender="Dana <dana@x>", body="The Project Alpha budget is approved.",
    ))
    imap_server.add_message("INBOX", simple_message("Lunch", sender="Erik <erik@x>", body="Pizza?"))
    install(monkeypatch, tmp_path, account_row(imap_server))
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda owner: False)

    snippets, terms = asyncio.run(email_helpers._pre_retrieve_context(
        "Can you resend the Project Alpha notes?", "Bob <bob@x>", owner="alice",
    ))

    assert terms == ["Project Alpha"]
    [snippet] = snippets
    assert snippet.startswith('[INBOX match for "Project Alpha"]\nFrom: Dana <dana@x>')
    assert "The Project Alpha budget is approved." in snippet
    assert any(b"Project Alpha" in command for command in imap_server.commands if command.startswith(b"UID SEARCH"))
    # Read-only: nothing was marked \Seen.
    assert all(not imap_server.flags("INBOX", uid) for uid in imap_server.uids("INBOX"))
