"""A scheduled message whose sender stops mid-delivery stays visible, is never
sent again by itself, and can be sent again or removed by the user (#113)."""
import asyncio
import sqlite3
import threading

import pytest

from src.mail.contract import MessageRef, OutgoingMessage
from src.mail.server import connections, outbox, sending
from tests.helpers.fake_imap_server import FakeImapServer, simple_message
from tests.helpers.mail_accounts import account_row, finish_refreshes, install
from tests.helpers.smtp_server import SmtpServer


class _ProcessEnds(BaseException):
    """Stands in for the process ending: nothing in the poller catches it."""


@pytest.fixture
def mail(tmp_path, monkeypatch, request):
    import routes.email_pollers as pollers
    import routes.email_routes as routes

    imap = FakeImapServer()
    request.addfinalizer(imap.close)
    imap.add_folder("Sent", flags=("\\Sent",))
    imap.add_folder("Drafts", flags=("\\Drafts",))
    accounts = [account_row(imap)]
    db = install(monkeypatch, tmp_path, *accounts)
    monkeypatch.setattr("src.mail.server.accounts.enabled_rows", lambda: [dict(row) for row in accounts])
    request.addfinalizer(finish_refreshes)

    class Mail:
        poll = staticmethod(pollers._scheduled_poll_once)

        def __init__(self):
            self.imap, self.accounts = imap, accounts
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

        def add(self, sid="m1", status="pending", claimed_at=None, owner="alice", account_id="acct"):
            self.sql(
                "INSERT INTO scheduled_emails (id, to_addr, subject, body, attachments, send_at, created_at,"
                " status, account_id, owner, claimed_at) VALUES (?, 'bob@example.com', 'Hi', 'Body', '[]',"
                " '2000-01-01T00:00:00', '1999-12-31T00:00:00', ?, ?, ?, ?)",
                sid, status, account_id, owner, claimed_at,
            )

        def status(self, sid="m1"):
            return self.sql("SELECT status FROM scheduled_emails WHERE id=?", sid)[0][0]

        def smtp(self, **kwargs):
            server = SmtpServer(**kwargs)
            request.addfinalizer(server.close)
            accounts[0].update(server.account)
            return server

        def later(self):
            """Long enough for a claim to count as interrupted."""
            monkeypatch.setattr(outbox, "_INTERRUPTED_SECONDS", -1)

        async def listed(self, owner="alice"):
            reply = await self.routes["GET", "/api/email/scheduled"](owner=owner)
            return [(m["id"], m["status"]) for m in reply["scheduled"]]

        async def remove(self, sid="m1", owner="alice"):
            return (await self.routes["DELETE", "/api/email/scheduled/{sid}"](sid, owner=owner))["success"]

        async def send_again(self, sid="m1", owner="alice"):
            url = "/api/email/scheduled/{sid}/send-again"
            return (await self.routes["POST", url](sid, owner=owner))["success"]

    return Mail()


def _end_at(monkeypatch, module, name, work):
    """Stop Theseus at the moment ``work`` calls ``module.name``."""
    def end(*args, **kwargs):
        raise _ProcessEnds

    with monkeypatch.context() as patch:
        patch.setattr(module, name, end)
        with pytest.raises(_ProcessEnds):
            work()


async def test_interrupted_send_is_shown_and_only_sent_again_on_request(mail, monkeypatch):
    server = mail.smtp()
    mail.add()
    _end_at(monkeypatch, connections, "open_smtp", mail.poll)

    # Another process could still be sending it, so it is shown but untouched.
    assert mail.poll() == {"sent": [], "failed": [], "unknown": []}
    assert await mail.listed() == [("m1", "sending")]
    assert not await mail.remove()
    assert not await mail.send_again()

    mail.later()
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


# Where a send can be cut off, and what must be true once Theseus runs again.
STAGES = {
    "before it is claimed": (outbox, "claim", "sent"),
    "while the message is built": (sending, "build", "unknown"),
    "before the mail server is reached": (connections, "open_smtp", "unknown"),
    "after delivery, before the Sent copy": (sending, "_keep_copy", "sent"),
    "after the Sent copy": (sending, "_mark_answered", "sent"),
    "before the draft is removed": (sending, "_remove_draft", "sent"),
}


@pytest.mark.parametrize("stage", STAGES)
def test_stopping_at_any_stage_neither_loses_nor_repeats_a_message(mail, monkeypatch, stage):
    module, name, outcome = STAGES[stage]
    server = mail.smtp()
    original = mail.imap.add_message("INBOX", simple_message("hello", message_id="<original@x>"))
    draft = mail.imap.add_message("Drafts", simple_message("Re: hello"))
    message = OutgoingMessage(
        to="bob@example.com", subject="Re: hello", body="ok", in_reply_to="<original@x>",
        answers=MessageRef(str(original), "<original@x>"), draft_uid=str(draft), draft_folder="Drafts")
    outbox.add("alice", "acct", message, "pending")
    _end_at(monkeypatch, module, name, mail.poll)

    mail.later()
    for _ in range(3):
        mail.poll()
    assert mail.sql("SELECT status FROM scheduled_emails") == [(outcome,)]
    if outcome == "unknown":
        assert server.messages == []
        assert mail.sql("SELECT body FROM scheduled_emails") == [("ok",)]
        return
    assert len(server.messages) == 1
    [copy] = mail.imap.folders["Sent"].messages.values()
    assert server.messages[0].message["Message-ID"].encode() in copy.raw
    assert "\\Answered" in mail.imap.flags("INBOX", original)
    assert mail.imap.uids("Drafts") == []


def test_a_sent_message_is_not_kept_in_the_outbox(mail):
    mail.smtp()
    mail.add()
    assert mail.poll()["sent"] == ["m1"]
    assert mail.sql("SELECT body, filed FROM scheduled_emails") == [("", 1)]


def test_slow_sender_still_records_its_result(mail, monkeypatch):
    mail.smtp()
    mail.add()
    open_smtp = connections.open_smtp

    def slow(*args, **kwargs):
        mail.later()
        assert mail.poll()["unknown"] == ["m1"]
        return open_smtp(*args, **kwargs)

    monkeypatch.setattr(connections, "open_smtp", slow)
    assert mail.poll()["sent"] == ["m1"]
    assert mail.sql("SELECT status, error FROM scheduled_emails") == [("sent", None)]


def test_a_mail_server_that_hangs_holds_up_only_its_own_mail(mail):
    server, other = mail.smtp(), SmtpServer()
    server.gate = threading.Event()
    mail.accounts.append({**mail.accounts[0], "id": "other", "is_default": False, "imap_host": "", **other.account})
    mail.add("m1")
    mail.add("m2", account_id="other")
    try:
        poll = threading.Thread(target=mail.poll)
        poll.start()
        assert other.receiving.wait(10) and server.receiving.wait(10)
    finally:
        server.gate.set()
        poll.join()
        other.close()
    assert mail.sql("SELECT DISTINCT status FROM scheduled_emails") == [("sent",)]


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
