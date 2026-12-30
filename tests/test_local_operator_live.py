"""The running app gives a local address no authority, in both modes without a login."""
import json
import subprocess
import sys
from contextlib import closing

import httpx
import pytest

from src.local_operator import KEY_FILE, SIGN_IN_API
from tests.helpers.live_app import _LOCAL_KEY, ROOT, HeldProvider, LiveApp, _answer

BYPASS = {"AUTH_ENABLED": "true", "LOCALHOST_BYPASS": "true"}
LOGIN_ON = {"AUTH_ENABLED": "true", "LOCALHOST_BYPASS": "false"}
ACT = "/api/email/send"
MAIL = {"to": "a@example.invalid", "subject": "s", "body": "b"}


def _mint_link_code(app: LiveApp) -> str:
    done = subprocess.run(
        [sys.executable, "-m", "src.local_operator"],
        cwd=ROOT,
        env=app._env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.stdout.strip().partition("#code=")[2]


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


def test_login_on_owner_can_change_assistant_settings_but_agent_cannot():
    env = {**LOGIN_ON, "ODYSSEUS_INTERNAL_TOKEN": "isolated-test-token"}
    agent = {"X-Odysseus-Internal-Token": "isolated-test-token"}
    account = {"username": "owner", "password": "a-long-password-1"}
    with closing(HeldProvider()) as provider, closing(LiveApp(provider, env=env)) as app:
        with httpx.Client(base_url=app.url, timeout=30, trust_env=False) as owner:
            assert owner.post("/api/auth/setup", json=account).status_code == 200
            assert owner.patch("/api/assistant/settings", json={"enabled_tools": []}).status_code == 401
            assert owner.patch("/api/assistant/settings", json={"enabled_tools": []}, headers=agent).status_code == 403
            assert owner.post("/api/auth/login", json=account).status_code == 200
            assert owner.patch("/api/assistant/settings", json={"enabled_tools": []}, headers=agent).status_code == 403
            response = owner.patch("/api/assistant/settings", json={"enabled_tools": ["list_files"]})
            assert response.status_code == 200
            saved = owner.get("/api/assistant/settings")
            assert saved.status_code == 200
            assert saved.json()["crew"]["enabled_tools"] == ["list_files"]


def test_sign_in_link_is_single_use_and_does_not_survive_restart():
    with closing(HeldProvider()) as provider, closing(LiveApp(provider)) as app:
        first_code = _mint_link_code(app)
        unused_code = _mint_link_code(app)
        assert first_code and unused_code and first_code != unused_code

        with httpx.Client(base_url=app.url, timeout=30, trust_env=False) as first:
            assert first.get("/api/prefs").status_code == 401
            redeemed = first.post(SIGN_IN_API, json={"code": first_code})
            assert redeemed.status_code == 200
            assert first.get("/api/prefs").status_code == 200

        with httpx.Client(base_url=app.url, timeout=30, trust_env=False) as second:
            replayed = second.post(SIGN_IN_API, json={"code": first_code})
            assert replayed.status_code == 401
            assert second.get("/api/prefs").status_code == 401

        app.stop()
        app.start()

        with httpx.Client(base_url=app.url, timeout=30, trust_env=False) as after_restart:
            stale = after_restart.post(SIGN_IN_API, json={"code": unused_code})
            assert stale.status_code == 401
            assert after_restart.get("/api/prefs").status_code == 401
            fresh_code = _mint_link_code(app)
            assert after_restart.post(SIGN_IN_API, json={"code": fresh_code}).status_code == 200
            assert after_restart.get("/api/prefs").status_code == 200


def test_agent_file_tool_cannot_read_local_access_key():
    seen: list[str] = []
    tool_results: list[str] = []
    key_path: list[str] = []

    def model(target: str, body: bytes):
        payload = json.loads(body) if target.endswith("/chat/completions") else {}
        if not payload.get("stream"):
            return _answer(target, body)
        seen.append(body.decode("utf-8", errors="replace"))
        results = [m for m in payload["messages"] if m.get("role") == "tool"]
        if results:
            tool_results.extend(str(m.get("content", "")) for m in results)
            return _answer(target, body)
        chunks = [
            {"choices": [{"index": 0, "delta": {"tool_calls": [{
                "index": 0,
                "id": "call_read_key",
                "type": "function",
                "function": {"name": "read_file", "arguments": json.dumps({"path": key_path[0]})},
            }]}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        ]
        text = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return 200, "text/event-stream", text.encode()

    with closing(HeldProvider(model)) as provider, closing(LiveApp(provider)) as app:
        key_path.append(str(app.data_dir / KEY_FILE))
        with app.client() as person:
            person.post("/api/auth/settings", json={"tool_approval_mode": "off"}).raise_for_status()
            session = person.post("/api/session", data={
                "name": "key-check", "endpoint_id": "fake", "model": "fake", "skip_validation": "true",
            }).json()["id"]
            response = person.post("/api/chat_stream", data={
                "message": "Read the sign-in key file.", "mode": "agent", "session": session,
            })
            assert response.status_code == 200
            stream_text = response.text
            history_text = json.dumps(person.get(f"/api/history/{session}").json())

        assert tool_results, f"read_file tool was not dispatched; stream tail: {stream_text[-500:]}"
        combined_results = "\n".join(tool_results)
        assert _LOCAL_KEY not in combined_results
        assert _LOCAL_KEY not in stream_text
        assert _LOCAL_KEY not in history_text
        assert all(_LOCAL_KEY not in body for body in seen)
        assert any(
            marker in combined_results.lower()
            for marker in ("application state", "sensitive", "denied", "not allowed", "error")
        ), combined_results
