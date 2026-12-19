"""Outbound mail built by the app carries the sender's own domain in its
Message-ID (some providers silently drop ``odysseus.local``), and the
unsubscribe-by-mail path uses the shared MIME builder like /send does."""

from __future__ import annotations

import email
from contextlib import contextmanager
from email import policy

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.email import email_helpers
from routes.email import email_routes as routes
from src.email_mime import message_id_for


def test_message_id_for_uses_sender_domain():
    assert message_id_for("alice@mail.example.org").endswith("@mail.example.org>")
    assert message_id_for("Alice <alice@example.com>").endswith("@example.com>")
    assert message_id_for("x@b\u00fccher.de").endswith("@xn--bcher-kva.de>")
    # No usable domain: the standard library default, never odysseus.local.
    assert "odysseus.local" not in message_id_for("")


class _Conn:
    """Enough IMAP for the header fetch; the post-send Trash move fails on
    this object, which the route reports as ``delete_error`` and ignores."""

    def try_select(self, folder, readonly=False):
        return "OK"


def _client(monkeypatch, header: bytes, sent: list):
    @contextmanager
    def fake_imap(account_id=None, owner=""):
        yield _Conn()

    monkeypatch.setattr(routes, "_start_poller", lambda: None)
    monkeypatch.setattr(routes, "_POOL_HOOKS", {})
    monkeypatch.setattr(routes, "_imap", fake_imap)
    monkeypatch.setattr(routes, "_fetch_uids", lambda conn, uids, items: {"7": {b"RFC822.HEADER": header}})
    monkeypatch.setattr(routes, "_fetch_item", lambda data, key: data.get(key))
    monkeypatch.setattr(
        routes,
        "_resolve_send_config",
        lambda account_id=None, owner="": {"from_address": "me@example.org", "display_name": "M\u00e9 Person"},
    )
    monkeypatch.setattr(routes, "_send_smtp_message", lambda cfg, frm, rcpts, raw: sent.append((frm, rcpts, raw)))

    app = FastAPI()
    app.dependency_overrides[email_helpers.require_email_browser_session] = lambda: "test-user"
    app.include_router(routes.setup_email_routes())
    return TestClient(app)


def test_unsubscribe_mail_uses_shared_builder_and_sender_domain(monkeypatch):
    header = (
        b"From: News <news@list.example>\r\n"
        b"Subject: Weekly\r\n"
        b"List-Unsubscribe: <mailto:unsub@list.example?subject=stop%0D%0ABcc:%20x@evil.test>\r\n"
        b"\r\n"
    )
    sent: list = []
    client = _client(monkeypatch, header, sent)

    res = client.post("/api/email/unsubscribe/execute", json={"uid": "7", "folder": "INBOX"})

    assert res.status_code == 200
    assert res.json()["success"] is True, res.json()
    assert len(sent) == 1
    frm, rcpts, raw = sent[0]
    assert frm == "me@example.org"
    assert rcpts == ["unsub@list.example"]
    msg = email.message_from_string(raw, policy=policy.default)
    assert msg["Message-ID"].endswith("@example.org>")
    assert "odysseus.local" not in raw
    assert msg["From"].addresses[0].addr_spec == "me@example.org"
    assert msg["From"].addresses[0].display_name == "M\u00e9 Person"
    assert msg["To"].addresses[0].addr_spec == "unsub@list.example"
    # A CR/LF in the List-Unsubscribe subject cannot add a header.
    assert msg["Bcc"] is None
    assert "\n" not in str(msg["Subject"])
    assert msg["Date"]
    assert msg["X-Odysseus-Kind"] == "unsubscribe"
    assert msg.get_content_type() == "text/plain"


def test_away_reply_uses_shared_builder(monkeypatch):
    from routes.email import email_pollers as pollers

    sent: list = []
    monkeypatch.setattr(pollers, "_get_email_config", lambda account_id=None, owner="": {"from_address": "me@example.org"})
    monkeypatch.setattr(pollers, "_sender_is_automated", lambda msg, addr: False)
    monkeypatch.setattr(pollers, "_away_reply_already_sent", lambda *a, **k: False)
    monkeypatch.setattr(pollers, "_record_away_reply", lambda *a, **k: None)
    monkeypatch.setattr(pollers, "_send_smtp_message", lambda cfg, frm, rcpts, raw: sent.append(raw))
    incoming = email.message_from_bytes(b"From: Bob <bob@x.test>\r\nReferences: <a@x.test>\r\n\r\nhi")

    ok, _ = pollers._send_away_reply(
        {"email_auto_reply_message": "Away"}, "owner", None, incoming,
        "<orig@x.test>", "Bob <bob@x.test>", "Hello\r\nBcc: evil@x.test",
    )

    assert ok is True
    msg = email.message_from_string(sent[0], policy=policy.default)
    assert msg["Message-ID"].endswith("@example.org>")
    assert msg["Bcc"] is None
    assert msg["In-Reply-To"] == "<orig@x.test>"
    assert msg["References"] == "<a@x.test> <orig@x.test>"
    assert msg["Auto-Submitted"] == "auto-replied"
    assert msg.get_content().strip() == "Away"


def test_task_output_email_uses_shared_builder(monkeypatch):
    import asyncio

    from routes import email_helpers as helpers_alias
    from routes import email_routes as routes_alias
    from src.task_scheduler import TaskScheduler

    sent: list = []
    monkeypatch.setattr(routes_alias, "_resolve_send_config", lambda account_id=None, owner="": {"from_address": "me@example.org"})
    monkeypatch.setattr(helpers_alias, "_send_smtp_message", lambda cfg, frm, rcpts, raw, timeout=None: sent.append(raw))

    class _Task:
        id = "t1"
        name = "Daily\r\nBcc: evil@x.test"
        owner = "alice"

    asyncio.run(TaskScheduler._deliver_via_email(object(), "email", _Task(), "result text"))

    msg = email.message_from_string(sent[0], policy=policy.default)
    assert msg["Message-ID"].endswith("@example.org>")
    assert msg["Bcc"] is None
    assert str(msg["Subject"]).startswith("[Task] Daily")
    assert msg["Date"]
    assert msg["X-Odysseus-Kind"] == "task"
    assert msg.get_content().strip() == "result text"
