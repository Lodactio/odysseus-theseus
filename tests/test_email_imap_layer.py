"""src/email_imap.py: the one IMAP layer behind the web app, the pollers and
the email MCP server, driven end to end against an in-memory IMAP server."""
import imaplib

import pytest

from src import email_imap
from tests.helpers.fake_imap_server import FakeImapServer, simple_message


@pytest.fixture
def server():
    with FakeImapServer(oauth_token="ya29.token") as srv:
        yield srv


def _web_account(srv, **extra):
    return {
        "imap_host": "127.0.0.1",
        "imap_port": srv.port,
        "imap_starttls": False,
        "imap_user": srv.user,
        "imap_password": srv.password,
        "owner": "alice",
        "account_id": "acct-1",
        **extra,
    }


def test_web_connect_logs_in_with_xoauth2_for_google_accounts(server, monkeypatch):
    import routes.email.email_helpers as helpers

    monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
    cfg = _web_account(server, oauth_provider="google", imap_password="")
    monkeypatch.setattr(helpers, "_get_email_config", lambda *a, **k: cfg)
    monkeypatch.setattr(helpers, "_get_valid_google_token", lambda account_id, cfg: "ya29.token")

    session = helpers._imap_session("acct-1", owner="alice")
    try:
        assert session.select("INBOX")[b"EXISTS"] == 0
    finally:
        session.logout()

    assert server.logins == [("XOAUTH2", f"user={server.user}\x01auth=Bearer ya29.token\x01\x01")]


def test_web_connect_rejects_a_bad_oauth_token_and_closes_the_socket(server, monkeypatch):
    import routes.email.email_helpers as helpers

    monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
    cfg = _web_account(server, oauth_provider="google")
    monkeypatch.setattr(helpers, "_get_email_config", lambda *a, **k: cfg)
    monkeypatch.setattr(helpers, "_get_valid_google_token", lambda account_id, cfg: "expired")
    opened = []
    real_open = email_imap.open_imap4
    monkeypatch.setattr(email_imap, "open_imap4", lambda *a, **k: opened.append(real_open(*a, **k)) or opened[-1])

    with pytest.raises(imaplib.IMAP4.error, match="AUTHENTICATIONFAILED"):
        helpers._imap_connect("acct-1", owner="alice")

    assert len(opened) == 1
    assert opened[0].sock.fileno() == -1, "a failed login must close the socket"


def test_password_login_and_folder_state(server):
    server.add_folder("Archive", uidvalidity=777)
    server.add_message("Archive", simple_message("old"))

    session = email_imap.connect(
        "127.0.0.1", server.port, security="plain", user=server.user,
        password=server.password, timeout=5, block_private=False,
    )
    try:
        info = session.select("Archive", readonly=True)
        assert session.uidvalidity(info) == "777"
        assert info[b"EXISTS"] == 1
        assert session.try_select("Missing") is None
        assert session.supports_idle() is True
    finally:
        session.logout()
    assert ("LOGIN", server.user) in server.logins


def test_idle_probe_is_false_without_the_capability():
    with FakeImapServer(capabilities=("IMAP4rev1",)) as srv:
        session = email_imap.connect(
            "127.0.0.1", srv.port, security="plain", user=srv.user,
            password=srv.password, timeout=5, block_private=False,
        )
        try:
            assert session.supports_idle() is False
        finally:
            session.logout()


def test_loopback_is_refused_when_private_hosts_are_blocked(server):
    from src.url_safety import OutboundAddressBlocked

    with pytest.raises(OutboundAddressBlocked):
        email_imap.connect(
            "127.0.0.1", server.port, security="plain", user=server.user,
            password=server.password, timeout=5, block_private=True,
        )
    assert server.logins == []


def test_long_response_lines_need_no_process_wide_limit(server):
    """A multi-megabyte ``* SEARCH`` line (#2883) is read under the
    connection's own limit; imaplib's module default stays untouched."""
    default_limit = imaplib._MAXLINE
    first = 10_000_000
    count = 150_000  # ~1.35 MB of UIDs, over imaplib's 1 MB default
    for i in range(count):
        server.add_message("INBOX", b"Subject: x\r\n\r\n", uid=first + i)

    session = email_imap.connect(
        "127.0.0.1", server.port, security="plain", user=server.user,
        password=server.password, timeout=30, block_private=False,
    )
    try:
        session.select("INBOX", readonly=True)
        found = session.try_search("ALL")
    finally:
        session.logout()

    assert len(found) == count
    assert imaplib._MAXLINE == default_limit


def test_append_normalises_line_endings_and_reports_the_new_uid(server):
    server.add_folder("Sent", flags=("\\Sent",))
    session = email_imap.connect(
        "127.0.0.1", server.port, security="plain", user=server.user,
        password=server.password, timeout=5, block_private=False,
    )
    try:
        new_uid = session.append_message("Sent", b"Subject: hi\n\nbody\n")
    finally:
        session.logout()

    assert new_uid == "1"
    assert server.folders["Sent"].messages[1].raw == b"Subject: hi\r\n\r\nbody\r\n"
    assert server.flags("Sent", 1) == {"\\Seen"}


def test_security_mode_matches_the_account_settings():
    assert email_imap.security_mode(143, starttls=True) == "starttls"
    assert email_imap.security_mode(993, starttls=False) == "ssl"
    assert email_imap.security_mode(31143, starttls=False) == "plain"
    assert email_imap.security_mode(1993, starttls=False, implicit_tls=True) == "ssl"
    assert email_imap.security_mode(993, starttls=False, implicit_tls=False) == "plain"


def test_fetch_section_returns_header_fields_and_partial_text(server):
    uid = server.add_message("INBOX", simple_message("Plans", body="0123456789" * 20))

    session = email_imap.connect(
        "127.0.0.1", server.port, security="plain", user=server.user,
        password=server.password, timeout=5, block_private=False,
    )
    try:
        session.select("INBOX", readonly=True)
        header = session.fetch_section(uid, "BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)]")
        text = session.fetch_section(uid, "BODY.PEEK[TEXT]<0.15>")
        missing = session.fetch_section(uid + 50, "BODY.PEEK[TEXT]")
    finally:
        session.logout()
    assert b"Subject: Plans" in header and b"From: Bob" in header
    assert b"To:" not in header
    assert text == b"012345678901234"
    assert missing is None
    assert server.flags("INBOX", uid) == set(), "a PEEK fetch must leave \\Seen alone"
