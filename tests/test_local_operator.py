"""With login off, only a request that proves it is the person's gets in."""
import json
import os
import stat
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from src import local_operator

ROOT = Path(__file__).resolve().parents[1]
FORWARDED = {"X-Forwarded-For": "203.0.113.7", "X-Real-IP": "203.0.113.7", "Forwarded": "for=203.0.113.7"}
SPOOFED = {"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1", "Host": "localhost"}


@pytest.fixture
def key(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr("src.constants.DATA_DIR", str(tmp_path))
    local_operator.ensure_key()
    yield (tmp_path / local_operator.KEY_FILE).read_text().strip()
    local_operator._read_key.cache_clear()


@pytest.fixture
def client(key):
    from routes.auth_routes import setup_auth_routes

    app = FastAPI()
    app.include_router(setup_auth_routes(object()))

    @app.post("/api/email/send")
    async def act(request: Request):
        return {"acted": True}

    @app.get("/{path:path}")
    async def page(path: str):
        return {"path": path}

    app.add_middleware(local_operator.LocalOperatorMiddleware)
    return TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False)


@pytest.mark.parametrize("headers", [
    {}, FORWARDED, SPOOFED, {"Authorization": "Bearer wrong"}, {"Authorization": "Bearer "},
    {"Cookie": f"{local_operator.COOKIE}=wrong"}, {INTERNAL_TOOL_HEADER: "wrong"}, {INTERNAL_TOOL_HEADER: ""},
])
def test_a_local_address_and_headers_prove_nothing(client, headers):
    assert client.post("/api/email/send", headers=headers).status_code == 401
    assert client.get("/api/auth/settings", headers=headers).status_code == 401


def open_link(client, headers=None, link=None):
    address, _, code = (link or local_operator.sign_in_link("http://testserver")).partition("#code=")
    assert address == "http://testserver/local-sign-in"
    return client.post(local_operator.SIGN_IN_API, json={"code": code}, headers=headers)


@pytest.mark.parametrize("arrival", [{}, FORWARDED])
def test_a_browser_that_opened_the_link_works_on_every_route(client, key, arrival):
    answer = open_link(client, arrival)
    assert answer.status_code == 200
    cookie = answer.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and key not in cookie
    assert client.post("/api/email/send", headers=arrival).json() == {"acted": True}
    assert client.get("/", headers=arrival).status_code == 200


def test_only_a_current_link_signs_in(client, key):
    code = local_operator.sign_in_link("").partition("#code=")[2]
    later = f"{int(code.split('.')[0]) + 999}.{code.split('.', 1)[1]}"
    for wrong in ("", "wrong", "\ud800", key, later, code[:-1], code + "0", local_operator.cookie_value()):
        answer = client.post(local_operator.SIGN_IN_API, content=json.dumps({"code": wrong}),
                             headers={"Content-Type": "application/json"})
        assert answer.status_code == 401 and "set-cookie" not in answer.headers


def test_a_link_from_the_history_signs_nobody_else_in(client, monkeypatch):
    link = local_operator.sign_in_link("http://testserver")
    unused = local_operator.sign_in_link("http://testserver")
    assert open_link(client, link=link).status_code == 200
    assert open_link(client, link=link).status_code == 200  # the same browser is signed in already
    client.cookies.clear()
    assert open_link(client, link=link).status_code == 401
    now = local_operator.time.time()
    monkeypatch.setattr(local_operator.time, "time", lambda: now + local_operator._LINK_SECONDS + 2)
    assert open_link(client, link=unused).status_code == 401


def test_a_code_does_not_outlive_a_restart_or_a_wrong_clock(client, monkeypatch):
    link = local_operator.sign_in_link("http://testserver")
    now = local_operator.time.time()
    monkeypatch.setattr(local_operator, "_STARTED", int(now) + 2)
    assert open_link(client, link=link).status_code == 401
    monkeypatch.setattr(local_operator, "_STARTED", 0)
    monkeypatch.setattr(local_operator.time, "time", lambda: now - 60)
    assert open_link(client, link=link).status_code == 401


def test_a_session_ends_and_cannot_extend_itself(client, monkeypatch):
    open_link(client)
    session = client.cookies[local_operator.COOKIE]
    again = client.post(local_operator.SIGN_IN_API, json={"code": "junk"})
    assert again.status_code == 200 and "set-cookie" not in again.headers
    now = local_operator.time.time()
    monkeypatch.setattr(local_operator.time, "time", lambda: now + local_operator.COOKIE_MAX_AGE_SECONDS + 2)
    assert not local_operator.is_proven({local_operator.COOKIE: session})
    assert client.post(local_operator.SIGN_IN_API, json={"code": "junk"}).status_code == 401


def test_an_api_token_needs_an_account(client):
    """Without a login its scopes would not be checked, so none is made or accepted."""
    from src.api_tokens import LoginNeededForTokens, mint_api_token

    with pytest.raises(LoginNeededForTokens):
        mint_api_token()
    answer = client.get("/api/codex/todos", headers={"Authorization": "Bearer ody_" + "x" * 43})
    assert answer.status_code == 401 and answer.json()["detail"] == LoginNeededForTokens.MESSAGE


def test_the_key_itself_opens_nothing(client, key):
    """A program that holds it must not act, or grant permissions, as the person."""
    for headers in ({"Authorization": f"Bearer {key}"}, {"Cookie": f"{local_operator.COOKIE}={key}"}):
        assert client.post("/api/email/send", headers=headers).status_code == 401


def test_theseus_itself_can_prove_who_it_is(client):
    assert client.post("/api/email/send", headers={INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}).status_code == 200


def test_a_page_leads_to_the_sign_in_and_keeps_its_destination(client):
    answer = client.get("/calendar?day=1&x=2")
    assert answer.status_code == 302
    assert answer.headers["location"] == "/local-sign-in?next=%2Fcalendar%3Fday%3D1%26x%3D2"
    returned = client.get("/api/oauth/callback?code=1", headers={"Sec-Fetch-Mode": "navigate"})
    assert returned.headers["location"].startswith("/local-sign-in?next=%2Fapi%2Foauth")


@pytest.mark.parametrize("path", ["/api/health", "/api/version", "/static/app.js", "/local-sign-in", "/api/tasks/1/webhook/secret"])
def test_what_carries_no_authority_stays_open(client, path):
    assert client.get(path).status_code == 200


def test_the_key_is_private_kept_and_replaced_when_deleted(key, tmp_path):
    path = tmp_path / local_operator.KEY_FILE
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    cookie = local_operator.cookie_value()
    local_operator.ensure_key()
    assert local_operator.is_proven({local_operator.COOKIE: cookie})
    path.unlink()
    local_operator.ensure_key()
    assert not local_operator.is_proven({local_operator.COOKIE: cookie})


def test_without_a_key_nobody_gets_in(client, key, tmp_path):
    cookie = local_operator.cookie_value()
    (tmp_path / local_operator.KEY_FILE).unlink()
    local_operator._read_key.cache_clear()
    assert client.post("/api/email/send", cookies={local_operator.COOKIE: cookie}).status_code == 401


def test_an_agent_cannot_read_the_key(key, tmp_path, monkeypatch):
    from src import tool_execution
    from src.agent_runtime.path_policy import _is_sensitive_path

    monkeypatch.setattr(tool_execution, "DATA_DIR", str(tmp_path))
    assert tool_execution._is_app_state_path(os.path.realpath(tmp_path / local_operator.KEY_FILE))
    # A copy, such as the folder that a restored backup replaced.
    assert _is_sensitive_path(str(tmp_path / "data.before-restore-1" / local_operator.KEY_FILE))


@pytest.mark.parametrize("compose", sorted(p.name for p in ROOT.glob("docker-compose*.yml")))
def test_the_link_from_a_container_has_the_port_of_the_host(key, monkeypatch, capsys, compose):
    environment = yaml.safe_load((ROOT / compose).read_text(encoding="utf-8"))["services"]["odysseus"]["environment"]
    given = dict(item.split("=", 1) for item in environment)
    monkeypatch.setattr("dotenv.load_dotenv", lambda **_: None)
    monkeypatch.setenv("APP_PORT", given["APP_PORT"])
    monkeypatch.setenv("APP_HOST_PORT", given["APP_HOST_PORT"].replace("${APP_PORT:-7011}", "8123"))
    assert local_operator.main([]) == 0
    assert capsys.readouterr().out.startswith("http://localhost:8123/local-sign-in#code=")
    assert "docker compose exec odysseus python -m src.local_operator" in local_operator.startup_hint()
    assert local_operator.main(["--url", "https://theseus.example.com"]) == 0
    assert capsys.readouterr().out.startswith("https://theseus.example.com/local-sign-in#code=")


def test_a_program_is_told_that_login_is_off(client):
    assert client.get("/api/auth/status").json()["detail"] == local_operator.NOT_SIGNED_IN


def test_no_way_in_goes_to_a_log(key, monkeypatch):
    class Stream:
        def __init__(self, terminal):
            self.isatty = lambda: terminal

    monkeypatch.setattr(local_operator.sys, "stderr", Stream(False))
    hint = local_operator.startup_hint()
    assert key not in hint and "#code=" not in hint
    monkeypatch.setattr(local_operator.sys, "stderr", Stream(True))
    hint = local_operator.startup_hint()
    assert "http://127.0.0.1:7011/local-sign-in#code=" in hint and key not in hint


def test_with_login_on_the_link_does_nothing(client, key, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("LOCALHOST_BYPASS", "false")
    assert open_link(client).status_code == 404
