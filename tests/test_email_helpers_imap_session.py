"""routes/email/email_helpers.py IMAP readers on src/email_imap.ImapSession,
driven end to end against an in-memory IMAP server: special-use folder
detection and the reply-context search."""
import pytest

from routes.email import email_helpers
from src import email_imap
from src.mail.server import folders
from tests.helpers.fake_imap_server import FakeImapServer, session_factory, simple_message


@pytest.fixture
def imap_server():
    with FakeImapServer() as server:
        yield server


def _folders(server, *specs):
    for name, flags in specs:
        server.add_folder(name, flags=flags)


@pytest.fixture(params=["session", "imaplib"])
def connection(request, imap_server):
    """Both connection kinds the detectors accept: an ImapSession, and the raw
    imaplib connection the web routes' pool still hands out."""
    if request.param == "session":
        conn = session_factory(imap_server)()
    else:
        conn = email_imap.authenticate(
            email_imap.open_imap4("127.0.0.1", imap_server.port, security="plain",
                                  timeout=5, block_private=False),
            imap_server.user, password=imap_server.password,
        )

    def make():
        return conn

    yield make
    conn.logout()


def test_special_use_flags_win_over_common_names(imap_server, connection):
    _folders(imap_server,
             ("Sent", ()), ("Gesendete Objekte", ("\\Sent",)),
             ("Drafts", ()), ("Entw\u00fcrfe", ("\\Drafts",)),
             ("Spam", ()), ("Werbung", ("\\Junk",)))
    conn = connection()
    assert email_helpers._detect_sent_folder(conn) == "Gesendete Objekte"
    assert folders.match(folders.listing(conn), "", "drafts") == "Entw\u00fcrfe"
    assert email_helpers._detect_spam_folder(conn) == "Werbung"


def test_common_names_without_special_use_flags(imap_server, connection):
    _folders(imap_server, ("[Gmail]/Sent Mail", ()), ("[Gmail]/Drafts", ()), ("[Gmail]/Spam", ()))
    conn = connection()
    assert email_helpers._detect_sent_folder(conn) == "[Gmail]/Sent Mail"
    assert folders.match(folders.listing(conn), "", "drafts") == "[Gmail]/Drafts"
    assert email_helpers._detect_spam_folder(conn) == "[Gmail]/Spam"


def test_defaults_when_nothing_matches(connection):
    conn = connection()
    assert email_helpers._detect_sent_folder(conn) == "Sent"
    assert folders.match(folders.listing(conn), "", "drafts") is None
    assert email_helpers._detect_spam_folder(conn) is None


def test_defaults_when_list_is_refused():
    with FakeImapServer(refuse={"LIST": "NO listing disabled"}) as server:
        conn = session_factory(server)()
        try:
            assert email_helpers._detect_sent_folder(conn) == "Sent"
            assert folders.match(folders.listing(conn), "", "drafts") is None
            assert email_helpers._detect_spam_folder(conn) is None
        finally:
            conn.logout()


def test_reply_context_skips_unknown_senders(imap_server, monkeypatch):
    imap_server.add_message("INBOX", simple_message("Project Alpha", sender="Carol <carol@x>"))
    monkeypatch.setattr(email_helpers, "_imap_session", session_factory(imap_server))
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda owner: False)

    snippets, terms = email_helpers._pre_retrieve_context(
        "About Project Alpha.", "Mallory <mallory@x>", owner="alice",
    )

    assert (snippets, terms) == ([], [])
    assert b"UID SEARCH FROM mallory@x" in imap_server.commands


def test_reply_context_finds_earlier_mail_mentioning_the_terms(imap_server, monkeypatch):
    imap_server.add_message("INBOX", simple_message("Hello", sender="Bob <bob@x>", body="Hi."))
    imap_server.add_message("INBOX", simple_message(
        "Kickoff", sender="Dana <dana@x>", body="The Project Alpha budget is approved.",
    ))
    imap_server.add_message("INBOX", simple_message("Lunch", sender="Erik <erik@x>", body="Pizza?"))
    monkeypatch.setattr(email_helpers, "_imap_session", session_factory(imap_server))
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda owner: False)

    snippets, terms = email_helpers._pre_retrieve_context(
        "Can you resend the Project Alpha notes?", "Bob <bob@x>", owner="alice",
    )

    assert terms == ["Project Alpha"]
    [snippet] = snippets
    assert snippet.startswith('[INBOX match for "Project Alpha"]\nFrom: Dana <dana@x>')
    assert "The Project Alpha budget is approved." in snippet
    assert b'UID SEARCH TEXT "Project Alpha"' in imap_server.commands
    # Read-only: nothing was marked \Seen.
    assert all(not imap_server.flags("INBOX", uid) for uid in imap_server.uids("INBOX"))
