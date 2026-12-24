"""A scheduled message whose sender stops mid-delivery stays visible, is never
sent again by itself, and can be sent again or removed by the user (#113)."""
import asyncio
import socket
import sqlite3
import threading

import pytest

from tests.helpers.fake_imap_server import FakeImapServer, session_factory


class _ProcessEnds(BaseException):
    """Stands in for the process ending: nothing in the poller catches it."""


class _SmtpServer:
    """Plain SMTP on 127.0.0.1. ``after_data`` is the reply to the message, or
    ``None`` to drop the connection once the whole message has arrived."""

    def __init__(self, after_data=b"250 ok\r\n", on_quit=b"221 bye\r\n"):
        self.after_data, self.on_quit, self.messages = after_data, on_quit, []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                sock, _ = self._listener.accept()
            except OSError:
                return
            with sock, sock.makefile("rb") as lines:
                self._talk(sock, lines)

    def _talk(self, sock, lines):
        sock.sendall(b"220 ready\r\n")
        for line in lines:
            verb = line.strip().upper()
            if verb == b"DATA":
                sock.sendall(b"354 go on\r\n")
                body = []
                for part in lines:
                    if part == b".\r\n":
                        break
                    body.append(part)
                self.messages.append(b"".join(body))
                if self.after_data is None:
                    return
                sock.sendall(self.after_data)
            elif verb == b"QUIT":
                sock.sendall(self.on_quit)
                return
            else:
                sock.sendall(b"250 ok\r\n")

    def close(self):
        self._listener.close()


@pytest.fixture
def mail(tmp_path, monkeypatch, request):
    import routes.email_helpers as helpers
    import routes.email_pollers as pollers
    import routes.email_routes as routes

    db = tmp_path / "scheduled_emails.db"
    for module in (helpers, pollers, routes):
        monkeypatch.setattr(module, "SCHEDULED_DB", db)
    monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
    helpers._init_scheduled_db()

    imap = FakeImapServer()
    request.addfinalizer(imap.close)
    imap.add_folder("Sent", flags=("\\Sent",))
    monkeypatch.setattr(pollers, "_imap_session", session_factory(imap))

    class Mail:
        poll = staticmethod(pollers._scheduled_poll_once)

        def __init__(self):
            self.pollers, self.imap = pollers, imap
            self.routes = {
                (method, route.path): route.endpoint
                for route in routes.setup_email_routes().routes for method in route.methods
            }

        def sql(self, statement, *args):
            conn = sqlite3.connect(db)
            try:
                rows = conn.execute(statement, args).fetchall()
                conn.commit()
                return rows
            finally:
                conn.close()

        def add(self, sid="m1", status="pending", claimed_at=None, owner="alice"):
            self.sql(
                "INSERT INTO scheduled_emails (id, to_addr, subject, body, attachments, send_at, created_at,"
                " status, account_id, owner, claimed_at) VALUES (?, 'bob@example.com', 'Hi', 'Body', '[]',"
                " '2000-01-01T00:00:00', '1999-12-31T00:00:00', ?, 'acct', ?, ?)",
                sid, status, owner, claimed_at,
            )

        def status(self, sid="m1"):
            return self.sql("SELECT status FROM scheduled_emails WHERE id=?", sid)[0][0]

        def smtp(self, **kwargs):
            server = _SmtpServer(**kwargs)
            request.addfinalizer(server.close)
            monkeypatch.setattr(pollers, "_get_email_config", lambda *a, **k: {
                "from_address": "alice@example.com", "smtp_host": "127.0.0.1",
                "smtp_port": server.port, "smtp_security": "none",
            })
            return server

        async def listed(self, owner="alice"):
            reply = await self.routes["GET", "/api/email/scheduled"](owner=owner)
            return [(m["id"], m["status"]) for m in reply["scheduled"]]

        async def remove(self, sid="m1", owner="alice"):
            return (await self.routes["DELETE", "/api/email/scheduled/{sid}"](sid, owner=owner))["success"]

        async def send_again(self, sid="m1", owner="alice"):
            url = "/api/email/scheduled/{sid}/send-again"
            return (await self.routes["POST", url](sid, owner=owner))["success"]

    return Mail()


def _end_during(mail, monkeypatch, name):
    def end(*args, **kwargs):
        raise _ProcessEnds

    with monkeypatch.context() as patch:
        patch.setattr(mail.pollers, name, end)
        with pytest.raises(_ProcessEnds):
            mail.poll()


async def test_interrupted_send_is_shown_and_only_sent_again_on_request(mail, monkeypatch):
    server = mail.smtp()
    mail.add()
    _end_during(mail, monkeypatch, "_send_smtp_message")

    # Another process could still be sending it, so it is shown but untouched.
    assert mail.poll() == {"sent": [], "failed": [], "unknown": []}
    assert await mail.listed() == [("m1", "sending")]
    assert not await mail.remove()
    assert not await mail.send_again()

    monkeypatch.setattr(mail.pollers, "_INTERRUPTED_SEND_SECONDS", -1)
    assert mail.poll()["unknown"] == ["m1"]
    assert mail.poll() == {"sent": [], "failed": [], "unknown": []}
    assert await mail.listed() == [("m1", "unknown")]
    assert server.messages == []

    assert not await mail.send_again(owner="mallory")
    assert await mail.send_again()
    assert mail.poll()["sent"] == ["m1"]
    assert len(server.messages) == 1
    assert await mail.listed() == []


async def test_row_stuck_before_the_upgrade_is_recovered(mail):
    mail.add(status="sending", claimed_at=None)
    assert mail.poll()["unknown"] == ["m1"]
    assert await mail.listed() == [("m1", "unknown")]
    assert not await mail.remove(owner="mallory")
    assert await mail.remove()
    assert await mail.listed() == []


def test_ending_after_delivery_leaves_the_message_sent(mail, monkeypatch):
    server = mail.smtp()
    mail.add()
    _end_during(mail, monkeypatch, "_imap_session")
    assert mail.status() == "sent"
    assert len(server.messages) == 1


def test_slow_sender_still_records_its_result(mail, monkeypatch):
    mail.smtp()
    mail.add()
    deliver = mail.pollers._send_smtp_message

    def slow(*args, **kwargs):
        monkeypatch.setattr(mail.pollers, "_INTERRUPTED_SEND_SECONDS", -1)
        assert mail.pollers._scheduled_poll_once()["unknown"] == ["m1"]
        deliver(*args, **kwargs)

    monkeypatch.setattr(mail.pollers, "_send_smtp_message", slow)
    assert mail.poll()["sent"] == ["m1"]
    assert mail.sql("SELECT status, error FROM scheduled_emails") == [("sent", None)]


def test_connection_lost_after_the_message_is_not_a_failure(mail):
    server = mail.smtp(after_data=None)
    mail.add()
    assert mail.poll() == {"sent": [], "failed": [], "unknown": ["m1"]}
    assert mail.status() == "unknown"
    mail.poll()
    assert len(server.messages) == 1


def test_refused_message_is_a_failure(mail):
    mail.smtp(after_data=b"554 rejected\r\n")
    mail.add()
    assert [f["id"] for f in mail.poll()["failed"]] == ["m1"]
    assert mail.status() == "failed"


def test_refused_quit_after_delivery_is_not_a_failure(mail):
    mail.smtp(on_quit=b"421 going away\r\n")
    mail.add()
    assert mail.poll()["sent"] == ["m1"]
    assert len(mail.imap.uids("Sent")) == 1


async def test_failed_message_can_be_removed(mail):
    mail.add(status="failed")
    assert await mail.remove()
    assert not await mail.remove()


def test_poller_starts_with_the_app_when_routes_were_set_up_without_a_loop(tmp_path, monkeypatch):
    """uvicorn imports the app before its event loop runs (#114)."""
    import routes.email.email_pollers as pollers
    from tests.helpers.app_import_state import bind_app_upload_handler, preserve_upload_handler

    started = []

    class _Started(Exception):
        """Skips the rest of the startup."""

    def start():
        started.append(asyncio.get_running_loop())
        raise _Started

    with preserve_upload_handler():
        import app

        bind_app_upload_handler(app)
        monkeypatch.setattr(app, "DATA_DIR", str(tmp_path))
        monkeypatch.setattr(pollers, "_start_poller", start)
        try:
            with pytest.raises(_Started):
                asyncio.run(app._startup_event())
        finally:
            asyncio.run(app._shutdown_event())  # Releases the writer lock.
    assert started
