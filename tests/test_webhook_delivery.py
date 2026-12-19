"""Outgoing webhook delivery: Standard Webhooks signatures, retries, delivery log.

Deliveries are sent through the ``_send_request`` seam (no sockets) and the
retry wait through ``_sleep`` (no real waiting), against a throwaway SQLite
database.
"""
import asyncio
import hashlib
import hmac
import json
import os
import sys
import types
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests.helpers.import_state import clear_module, preserve_import_state

with patch.dict(os.environ, {"DATABASE_URL": "sqlite:///:memory:"}), \
        preserve_import_state("src.database", "core.database"):
    clear_module("src.database")
    _core_database = sys.modules.get("core.database")
    if _core_database is not None and not getattr(_core_database, "__file__", None):
        clear_module("core.database")
    import src.webhook_manager as wm
    from core.database import Base, Webhook, WebhookDelivery

from src import webhook_signing as ws

PUBLIC_URL = "http://93.184.216.34/hook"


# --- Signing -----------------------------------------------------------------

def test_signature_matches_the_specifications_test_vector():
    # The reference vector used by the Standard Webhooks libraries.
    sig = ws.sign("whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw", "msg_p5jXN8AQM9LWM0D4loKWxJek",
                  1614265330, '{"test": 2432232314}')
    assert sig == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


def test_plain_secret_is_used_as_its_utf8_bytes():
    assert ws.signing_key("s3cret") == b"s3cret"
    # A whsec_ value that is not base64 falls back to the raw string too.
    assert ws.signing_key("whsec_not base64!") == b"whsec_not base64!"
    expected = hmac.new(b"s3cret", b"msg_1.100.{}", hashlib.sha256).digest()
    import base64
    assert ws.sign("s3cret", "msg_1", 100, "{}") == "v1," + base64.b64encode(expected).decode()


def test_verify_accepts_fresh_signature_and_rejects_replay_or_tamper():
    headers = ws.signature_headers("s3cret", "msg_1", 1000, '{"a":1}')
    assert ws.verify("s3cret", headers, '{"a":1}', now=1000 + 60)
    assert not ws.verify("s3cret", headers, '{"a":2}', now=1000)
    assert not ws.verify("other", headers, '{"a":1}', now=1000)
    assert not ws.verify("s3cret", headers, '{"a":1}', now=1000 + ws.DEFAULT_TOLERANCE_SECONDS + 1)


def test_no_secret_sends_id_and_timestamp_but_no_signature():
    headers = ws.signature_headers(None, "msg_1", 5, "{}")
    assert headers == {"webhook-id": "msg_1", "webhook-timestamp": "5"}


# --- Delivery ----------------------------------------------------------------

class _Resp:
    def __init__(self, status, headers=None):
        self.status_code = status
        self.headers = httpx.Headers(headers or {})


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'hooks.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(wm, "SessionLocal", factory)
    settings = {}
    monkeypatch.setattr(wm, "_load_settings", lambda: settings)
    with factory() as db:
        db.add(Webhook(id="h1", name="h1", url=PUBLIC_URL, events="chat.message",
                       is_active=True, owner="alice"))
        db.commit()

    manager = wm.WebhookManager()
    state = types.SimpleNamespace(responses=[], sent=[], sleeps=[], clock=1000)

    async def fake_send(url, body, headers, ip):
        state.sent.append({"body": body, "headers": dict(headers), "ip": str(ip)})
        nxt = state.responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    async def fake_sleep(seconds):
        state.sleeps.append(seconds)
        state.clock += int(seconds)

    monkeypatch.setattr(manager, "_send_request", fake_send)
    monkeypatch.setattr(manager, "_sleep", fake_sleep)
    monkeypatch.setattr(manager, "_now_unix", lambda: state.clock)

    def deliver(secret="s3cret", **kw):
        asyncio.run(manager._deliver("h1", PUBLIC_URL, secret, "chat.message", {"x": 1}, **kw))

    def log():
        with factory() as db:
            return db.query(WebhookDelivery).order_by(WebhookDelivery.id).all()

    def hook():
        with factory() as db:
            return db.query(Webhook).filter(Webhook.id == "h1").first()

    return types.SimpleNamespace(manager=manager, state=state, settings=settings,
                                 deliver=deliver, log=log, hook=hook, factory=factory)


def test_success_sends_standard_and_legacy_signatures(env):
    env.state.responses = [_Resp(204)]
    env.deliver()
    [sent] = env.state.sent
    h, body = sent["headers"], sent["body"]
    assert h["webhook-id"].startswith("msg_")
    assert h["webhook-timestamp"] == "1000"
    assert ws.verify("s3cret", h, body, now=1000)
    # Legacy header unchanged: hex HMAC-SHA256 of the body alone.
    assert h["X-Odysseus-Signature"] == hmac.new(b"s3cret", body.encode(), hashlib.sha256).hexdigest()
    [row] = env.log()
    assert (row.attempt, row.status_code, row.will_retry, row.event) == (1, 204, False, "chat.message")
    assert row.message_id == h["webhook-id"]
    assert row.duration_ms is not None
    assert env.hook().last_status_code == 204


def test_5xx_then_success_retries_with_same_id_fresh_timestamp_and_backoff(env):
    env.settings.update(webhook_retry_base_seconds=5, webhook_retry_max_seconds=300)
    env.state.responses = [_Resp(503), _Resp(502), _Resp(200)]
    env.deliver()
    sent = env.state.sent
    assert len(sent) == 3
    assert len({s["headers"]["webhook-id"] for s in sent}) == 1
    assert len({s["body"] for s in sent}) == 1
    assert [s["headers"]["webhook-timestamp"] for s in sent] != [sent[0]["headers"]["webhook-timestamp"]] * 3
    for s in sent:
        assert ws.verify("s3cret", s["headers"], s["body"], now=int(s["headers"]["webhook-timestamp"]))
    # Doubling from 5 s, +/- 25 % jitter.
    assert 3.75 <= env.state.sleeps[0] <= 6.25
    assert 7.5 <= env.state.sleeps[1] <= 12.5
    rows = env.log()
    assert [(r.attempt, r.status_code, r.will_retry) for r in rows] == [
        (1, 503, True), (2, 502, True), (3, 200, False)]
    assert env.hook().last_status_code == 200


def test_timeout_and_connection_errors_are_retried_until_attempts_run_out(env):
    env.settings.update(webhook_retry_max_attempts=2)
    env.state.responses = [httpx.ReadTimeout("slow"), httpx.ConnectError("refused"),
                           httpx.ConnectError("refused")]
    env.deliver()
    assert len(env.state.sent) == 3
    rows = env.log()
    assert [r.will_retry for r in rows] == [True, True, False]
    assert all(r.status_code is None and r.error for r in rows)
    assert env.hook().last_error


def test_429_honours_numeric_retry_after_within_the_cap(env):
    env.settings.update(webhook_retry_base_seconds=1, webhook_retry_max_seconds=60)
    env.state.responses = [_Resp(429, {"Retry-After": "30"}), _Resp(200)]
    env.deliver()
    assert env.state.sleeps == [30.0]
    env.state.sent.clear()
    env.state.sleeps.clear()
    env.state.responses = [_Resp(429, {"Retry-After": "9999"}), _Resp(200)]
    env.deliver()
    assert env.state.sleeps == [60.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 422])
def test_other_4xx_is_never_retried(env, status):
    env.state.responses = [_Resp(status)]
    env.deliver()
    assert len(env.state.sent) == 1
    assert env.state.sleeps == []
    [row] = env.log()
    assert row.status_code == status and row.will_retry is False


def test_zero_attempts_turns_retries_off_and_test_pings_are_not_retried(env):
    env.settings.update(webhook_retry_max_attempts=0)
    env.state.responses = [_Resp(500)]
    env.deliver()
    assert len(env.state.sent) == 1
    env.settings.clear()
    env.state.sent.clear()
    env.state.responses = [_Resp(500)]
    env.deliver(retry=False)
    assert len(env.state.sent) == 1


def test_retries_stop_when_the_hook_is_turned_off(env):
    env.state.responses = [_Resp(500), _Resp(200)]

    async def sleep_and_disable(seconds):
        env.state.sleeps.append(seconds)
        with env.factory() as db:
            db.query(Webhook).filter(Webhook.id == "h1").update({"is_active": False})
            db.commit()

    env.manager._sleep = sleep_and_disable
    env.deliver()
    assert len(env.state.sent) == 1


def test_every_attempt_repeats_the_ssrf_check(env, monkeypatch):
    checks = []
    real_validate = wm.validate_webhook_url

    def counting_validate(url):
        checks.append(url)
        if len(checks) > 1:
            raise ValueError("URL must not point to private/internal addresses")
        return real_validate(url)

    monkeypatch.setattr(wm, "validate_webhook_url", counting_validate)
    env.state.responses = [_Resp(503), _Resp(200)]
    env.deliver()
    assert len(checks) == 2
    assert len(env.state.sent) == 1  # the retry was refused before sending
    rows = env.log()
    assert rows[-1].status_code is None and rows[-1].error.startswith("URL rejected")


def test_delivery_log_is_pruned_to_the_setting(env):
    env.settings.update(webhook_delivery_log_max=3)
    for _ in range(5):
        env.state.responses = [_Resp(200)]
        env.deliver()
    assert len(env.log()) == 3
    env.settings.update(webhook_delivery_log_max=0)
    env.state.responses = [_Resp(200)]
    env.deliver()
    assert len(env.log()) == 3


def test_settings_are_clamped():
    p = wm.delivery_policy({"webhook_delivery_timeout_seconds": 0, "webhook_retry_max_attempts": 99,
                            "webhook_retry_base_seconds": "x", "webhook_delivery_log_max": -5})
    assert p.timeout_seconds == 1
    assert p.retry.max_attempts == 10
    assert p.retry.base_seconds == 5
    assert p.log_max == 0
    d = wm.delivery_policy({})
    assert (d.timeout_seconds, d.retry.max_attempts, d.retry.base_seconds,
            d.retry.max_seconds, d.log_max) == (10, 3, 5, 300, 20)


def test_fire_returns_while_a_retry_is_waiting(env, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    release = None

    async def run():
        nonlocal release
        release = asyncio.Event()

        async def blocked_sleep(seconds):
            await release.wait()

        env.manager._sleep = blocked_sleep
        env.state.responses = [_Resp(503), _Resp(200)]
        env.manager.fire_and_forget("chat.message", {"x": 1}, owner="alice")
        for _ in range(50):
            await asyncio.sleep(0)
            if env.state.sent:
                break
        # The caller already returned; the delivery is parked in its retry wait.
        assert len(env.state.sent) == 1
        assert env.manager._bg_tasks
        release.set()
        await asyncio.gather(*list(env.manager._bg_tasks))
        assert len(env.state.sent) == 2

    asyncio.run(run())


# --- Delivery log route -------------------------------------------------------

class _Auth:
    is_configured = True

    def is_admin(self, user):
        return user in ("admin", "bob")


def _request(user):
    return types.SimpleNamespace(
        headers={}, state=types.SimpleNamespace(current_user=user),
        app=types.SimpleNamespace(state=types.SimpleNamespace(auth_manager=_Auth())),
    )


@pytest.fixture
def deliveries_route(env, monkeypatch):
    import routes.webhook.webhook_routes as webhook_routes
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(webhook_routes, "SessionLocal", env.factory)
    monkeypatch.setattr(wm, "_primary_admin", lambda: "admin")
    with env.factory() as db:
        db.query(Webhook).filter(Webhook.id == "h1").update({"owner": "admin"})
        db.commit()
    env.state.responses = [_Resp(500), _Resp(201)]
    env.deliver()
    router = webhook_routes.setup_webhook_routes(env.manager, auth_manager=None)
    for route in router.routes:
        if route.path == "/api/webhooks/{webhook_id}/deliveries" and "GET" in route.methods:
            return webhook_routes, route.endpoint
    raise AssertionError("deliveries route not found")


def test_route_lists_the_owners_deliveries_newest_first(deliveries_route):
    _routes, endpoint = deliveries_route
    rows = endpoint(_request("admin"), "h1")
    assert [(r["attempt"], r["status_code"], r["will_retry"]) for r in rows] == [
        (2, 201, False), (1, 500, True)]
    assert rows[0]["message_id"] == rows[1]["message_id"]
    assert json.dumps(rows)  # serialisable


def test_route_hides_another_accounts_hook_and_requires_admin(deliveries_route):
    routes_mod, endpoint = deliveries_route
    with pytest.raises(routes_mod.HTTPException) as exc:
        endpoint(_request("bob"), "h1")  # another admin, not the owner
    assert exc.value.status_code == 404
    with pytest.raises(routes_mod.HTTPException) as exc:
        endpoint(_request("alice"), "h1")  # not an admin
    assert exc.value.status_code == 403
    with pytest.raises(routes_mod.HTTPException) as exc:
        endpoint(_request("admin"), "missing")
    assert exc.value.status_code == 404


def test_migration_creates_the_delivery_log_table_on_an_old_database(tmp_path, monkeypatch):
    import core.database as cdb
    from sqlalchemy import inspect
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Webhook.__table__.create(engine)  # a database from before the log existed
    monkeypatch.setattr(cdb, "engine", engine)
    cdb._migrate_add_webhook_deliveries_table()
    cdb._migrate_add_webhook_deliveries_table()  # idempotent
    assert "webhook_deliveries" in inspect(engine).get_table_names()
