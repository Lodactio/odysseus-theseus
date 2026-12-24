"""Renewing a ChatGPT sign-in must not hold up the event loop.

``resolve_runtime_credentials`` is called from ``async`` code all over the app,
so these tests call it on the loop while OpenAI's sign-in server (a local
stand-in) stays silent.
"""
import asyncio
import base64
import json
import time

import pytest

from src import chatgpt_sign_in_renewal as renewal
from src import chatgpt_subscription as cs
from tests.helpers.live_app import HeldProvider

HOUR = 3600


def _token(expires_in, lifetime=240 * HOUR):
    now = int(time.time())
    claims = {"exp": now + expires_in, "iat": now + expires_in - lifetime}
    return "e30." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".sig"


@pytest.fixture
def provider(monkeypatch):
    server = HeldProvider()
    server.replies["/oauth/token"] = (200, {"access_token": _token(240 * HOUR), "refresh_token": "next"})
    monkeypatch.setattr(cs, "CHATGPT_OAUTH_TOKEN_URL", server.url + "/oauth/token")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    yield server
    server.close()


@pytest.fixture
def sign_in(monkeypatch, tmp_path):
    """Store one ChatGPT sign-in; returns a function that sets its token."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import core.database as cdb

    engine = create_engine(f"sqlite:///{tmp_path / 'auth.db'}")
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(cs, "_database_handles", lambda: (cdb.ProviderAuthSession, factory, cdb.utcnow_naive))
    monkeypatch.setattr(cs, "_RENEWAL_FAILURES", {})

    def store(access_token):
        with factory() as db:
            db.merge(cdb.ProviderAuthSession(
                id="auth", provider=cs.CHATGPT_SUBSCRIPTION_PROVIDER, owner="alice",
                base_url=cs.DEFAULT_CHATGPT_SUBSCRIPTION_BASE_URL,
                access_token=access_token, refresh_token="first"))
            db.commit()
        return access_token

    yield store
    engine.dispose()


def _key():
    return cs.resolve_runtime_credentials("auth", owner="alice")["api_key"]


async def _held_request(provider):
    return await asyncio.to_thread(provider.next_request, "/oauth/token")


async def test_a_token_about_to_expire_is_used_without_waiting(provider, sign_in):
    current = sign_in(_token(60))
    provider.holding = True
    started = time.monotonic()
    assert _key() == current
    assert time.monotonic() - started < 1
    assert provider.arrivals.empty()


async def test_the_background_renewal_does_not_block_the_event_loop(provider, sign_in):
    current = sign_in(_token(60))
    provider.holding = True
    renewing = asyncio.create_task(renewal.renew_due_sign_ins())
    held = await _held_request(provider)
    # The sign-in server is silent, and both the loop and the sign-in work.
    assert _key() == current
    assert not renewing.done()
    held.release()
    await asyncio.wait_for(renewing, 10)
    assert _key() == provider.replies["/oauth/token"][1]["access_token"]


async def test_only_sign_ins_that_end_soon_are_renewed(provider, sign_in):
    provider.holding = True
    for token in (_token(48 * HOUR), _token(50 * 60, lifetime=HOUR), "not-a-jwt", None):
        sign_in(token)
        await asyncio.wait_for(renewal.renew_due_sign_ins(), 5)
    assert provider.arrivals.empty()


async def test_an_expired_token_does_not_wait_again_after_a_failure(provider, sign_in):
    sign_in(_token(-10))
    provider.replies["/oauth/token"] = (503, {})
    await renewal.renew_due_sign_ins()
    provider.holding = True
    started = time.monotonic()
    with pytest.raises(cs.ChatGPTSubscriptionError):
        _key()
    assert time.monotonic() - started < 1
    assert provider.arrivals.empty()


async def test_an_expired_token_is_still_renewed_on_first_use(provider, sign_in):
    sign_in(_token(-10))
    assert _key() == provider.replies["/oauth/token"][1]["access_token"]


async def test_a_failing_renewal_is_retried_less_often(provider, sign_in, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cs, "_monotonic", lambda: now[0])
    sign_in(_token(60))
    provider.replies["/oauth/token"] = (503, {})
    attempts = []
    for _minute in range(30):
        before = provider.served.count("/oauth/token")
        await renewal.renew_due_sign_ins()
        attempts.append(provider.served.count("/oauth/token") - before)
        now[0] += 60
    assert attempts[0] == 1
    assert 3 <= sum(attempts) <= 7
    # Signing in again ends the wait.
    sign_in(_token(60))
    with cs._database_handles()[1]() as db:
        row = db.get(cs._database_handles()[0], "auth")
        row.refresh_token = "signed-in-again"
        db.commit()
    before = provider.served.count("/oauth/token")
    await renewal.renew_due_sign_ins()
    assert provider.served.count("/oauth/token") == before + 1
