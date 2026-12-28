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


@pytest.mark.parametrize("settings", [{}, BYPASS], ids=["login off", "localhost bypass"])
def test_local_person_can_change_assistant_settings_but_agent_cannot(settings):
    env = {**settings, "ODYSSEUS_INTERNAL_TOKEN": "isolated-test-token"}
    with closing(HeldProvider()) as provider, closing(LiveApp(provider, env=env)) as app:
        with httpx.Client(base_url=app.url, timeout=30, trust_env=False) as stranger:
            if settings:
                account = {"username": "owner", "password": "a-long-password-1"}
                assert stranger.post("/api/auth/setup", json=account).status_code == 200
            assert stranger.patch("/api/assistant/settings", json={"enabled_tools": []}).status_code == 401
            agent = {"X-Odysseus-Internal-Token": "isolated-test-token"}
            assert stranger.patch("/api/assistant/settings", json={"enabled_tools": []}, headers=agent).status_code == 403
        with app.client() as person:
            assert person.patch("/api/assistant/settings", json={"enabled_tools": []}, headers=agent).status_code == 403
            response = person.patch("/api/assistant/settings", json={"enabled_tools": ["list_files"]})
            assert response.status_code == 200
            saved = person.get("/api/assistant/settings")
            assert saved.status_code == 200
            assert saved.json()["crew"]["enabled_tools"] == ["list_files"]
