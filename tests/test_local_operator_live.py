"""The running app gives a local address no authority, in both modes without a login."""
from contextlib import closing

import httpx
import pytest

from tests.helpers.live_app import HeldProvider, LiveApp

BYPASS = {"AUTH_ENABLED": "true", "LOCALHOST_BYPASS": "true"}
ACT = "/api/email/send"
MAIL = {"to": "a@example.invalid", "subject": "s", "body": "b"}


@pytest.mark.parametrize("env", [{}, BYPASS], ids=["login off", "localhost bypass"])
def test_only_a_proven_request_acts_as_the_person(env):
    with closing(HeldProvider()) as provider, closing(LiveApp(provider, env=env)) as app:
        with httpx.Client(base_url=app.url, timeout=30, trust_env=False) as stranger:
            if env:
                account = {"username": "owner", "password": "a-long-password-1"}
                assert stranger.post("/api/auth/setup", json=account).status_code == 200
            for headers in ({}, {"X-Forwarded-For": "127.0.0.1"}, {"Authorization": "Bearer x"}):
                assert stranger.get("/api/prefs", headers=headers).status_code == 401
                assert stranger.post(ACT, json=MAIL, headers=headers).status_code == 401
                assert stranger.post("/api/shell/exec", json={"command": "true"}, headers=headers).status_code == 401
        with app.client() as person:
            assert person.get("/api/prefs").status_code == 200
