"""The email MCP server signs in to Google-connected accounts with the
account's OAuth token, over real sockets, and never with an empty password."""
import base64
import socket
import sqlite3
import threading
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

pytest.importorskip("mcp")

import mcp_servers.email_server as es
from core import database
from core.database import Base, EmailAccount
from routes import email_helpers
from src.secret_storage import encrypt
from tests.helpers.fake_imap_server import FakeImapServer, simple_message
from tests.helpers.mail_accounts import agent_call

USER = "alice@example.com"


class FakeSmtpServer:
    """One plain SMTP connection that accepts XOAUTH2 with ``token``."""

    def __init__(self, token: str):
        self.expected = f"user={USER}\x01auth=Bearer {token}\x01\x01"
        self.commands: list[str] = []
        self.message = b""
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self._listener.close()

    def _serve(self):
        try:
            sock, _ = self._listener.accept()
        except OSError:
            return
        with sock, sock.makefile("rb") as rfile:
            sock.sendall(b"220 fake\r\n")
            for raw in rfile:
                line = raw.decode().strip()
                self.commands.append(line)
                verb = line.split(" ", 1)[0].upper()
                if verb == "EHLO":
                    sock.sendall(b"250-fake\r\n250 AUTH XOAUTH2\r\n")
                elif verb == "AUTH":
                    sent = base64.b64decode(line.split(" ")[2]).decode()
                    sock.sendall(b"235 ok\r\n" if sent == self.expected else b"535 bad credentials\r\n")
                elif verb == "DATA":
                    sock.sendall(b"354 go\r\n")
                    for body in rfile:
                        if body == b".\r\n":
                            break
                        self.message += body
                    sock.sendall(b"250 ok\r\n")
                elif verb == "QUIT":
                    sock.sendall(b"221 bye\r\n")
                    return
                else:
                    sock.sendall(b"250 ok\r\n")


@pytest.fixture
def google_account(monkeypatch, tmp_path):
    """A Google-connected account row (no passwords) on fake mail servers."""
    imap = FakeImapServer(user=USER, oauth_token="live-token")
    smtp = FakeSmtpServer("live-token")
    db_path = tmp_path / "app.db"

    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)

    def store(access_token="live-token", expires_in=3600):
        with sessions.begin() as db:
            db.query(EmailAccount).delete()
            db.add(EmailAccount(
                id="acct-g", owner="alice", name="Gmail", is_default=True, enabled=True,
                imap_host="127.0.0.1", imap_port=imap.port, imap_user=USER, imap_password="",
                imap_starttls=False, smtp_host="127.0.0.1", smtp_port=smtp.port, smtp_security="none",
                smtp_user=USER, smtp_password="", from_address=USER, oauth_provider="google",
                oauth_access_token=encrypt(access_token), oauth_refresh_token=encrypt("refresh"),
                oauth_token_expiry=str(int(time.time()) + expires_in),
            ))

    store()
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr("core.database.SessionLocal", sessions)
    monkeypatch.setattr("src.constants.SCHEDULED_EMAILS_DB", str(tmp_path / "scheduled.db"))
    monkeypatch.setattr(es, "_fixture_email_enabled", lambda: False)
    monkeypatch.setattr(es, "_read_agent_email_confirm_setting", lambda: False)
    monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
    monkeypatch.setenv("ODYSSEUS_MCP_EMAIL_OWNER", "alice")
    yield imap, smtp, store
    imap.close()
    smtp.close()


def test_reads_mail_with_the_google_token(google_account):
    imap, _smtp, _store = google_account
    uid = imap.add_message("INBOX", simple_message("Quarterly numbers"))

    assert agent_call(es._read_email, uid=str(uid))["subject"] == "Quarterly numbers"
    assert [mechanism for mechanism, _ in imap.logins] == ["XOAUTH2"]


def test_sends_mail_with_the_google_token_and_files_a_sent_copy(google_account):
    imap, smtp, _store = google_account
    imap.add_folder("[Gmail]/Sent Mail", flags=("\\Sent",))

    result = es._send_email("bob@example.com", "Hello", "Hi Bob")

    assert result["sent"] is True
    assert b"Hi Bob" in smtp.message
    assert result["sent_folder"] == "[Gmail]/Sent Mail"
    assert len(imap.uids("[Gmail]/Sent Mail")) == 1


def test_expired_token_is_refreshed_for_that_account(google_account, monkeypatch):
    imap, _smtp, store = google_account
    store(access_token="stale", expires_in=-10)
    refreshed = []
    monkeypatch.setattr(
        email_helpers, "_refresh_google_token", lambda account_id: refreshed.append(account_id) or "live-token",
    )

    es._imap_connect().logout()

    assert refreshed == ["acct-g"]


def test_unavailable_token_asks_to_reconnect_and_never_tries_a_password(google_account, monkeypatch):
    imap, smtp, store = google_account
    store(access_token="stale", expires_in=-10)
    monkeypatch.setattr(email_helpers, "_refresh_google_token", lambda account_id: None)

    with pytest.raises(RuntimeError, match="Reconnect the account"):
        es._imap_connect()
    with pytest.raises(RuntimeError, match="Reconnect the account"):
        es._smtp_connect()
    assert imap.connections == 0
    assert smtp.commands == []


def test_accounts_load_from_a_database_without_oauth_columns(monkeypatch, tmp_path):
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    conn.execute("""CREATE TABLE email_accounts (
        id, owner, name, is_default, enabled, imap_host, imap_port, imap_user, imap_password,
        imap_starttls, smtp_host, smtp_port, smtp_user, smtp_password, from_address, created_at, updated_at)""")
    conn.execute(
        "INSERT INTO email_accounts VALUES ('a',NULL,'Old',1,1,'h',993,'u','',0,'','465','','','','2020-01-01 00:00:00.000000','2020-01-01 00:00:00.000000')"
    )
    conn.commit()
    conn.close()
    # The app adds the missing columns when it starts.
    engine = create_engine(f"sqlite:///{db_path}")
    monkeypatch.setattr(database, "DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine))
    database._migrate_add_email_oauth_columns()
    database._migrate_add_email_smtp_security()

    (row,) = es._read_accounts_from_db()
    assert row["name"] == "Old"
    assert row["owner"] is None and row["oauth_provider"] is None and row["smtp_security"] == "ssl"
