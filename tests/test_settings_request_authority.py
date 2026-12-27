"""Exercise the persistence boundary independently of individual route guards."""
import asyncio
import json

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from core.optional_json import write_optional_json
from core.settings_authority import SettingsAuthorityMiddleware
from src import settings
from src.agent_runtime.authority import own_request, person_only

AGENT = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text('{"sample": {"value": "original"}}')
    monkeypatch.setattr(settings, "SETTINGS_FILE", path)
    monkeypatch.setattr(settings, "_settings_cache", None)
    monkeypatch.setattr(settings, "_features_cache", None)
    app = FastAPI()
    app.add_middleware(SettingsAuthorityMiddleware)

    def change():
        current = settings.load_settings()
        current["sample"]["value"] = "changed"
        settings.save_settings(current)
        return True

    app.post("/sync")(change)
    app.post("/server", dependencies=[Depends(person_only)])(change)

    @app.get("/indirect")
    async def indirect():
        await asyncio.to_thread(change)

    @app.post("/legacy")
    def legacy():
        write_optional_json(path, {}, store="settings")

    with TestClient(app) as client:
        yield client, path


@pytest.mark.parametrize("owner", [None, "alice"])
@pytest.mark.parametrize("route", ["/sync", "/indirect", "/legacy"])
def test_no_internal_save_or_cache_poisoning(store, route, owner):
    client, path = store
    headers = dict(AGENT)
    if owner:
        headers["X-Odysseus-Owner"] = owner
    cached = settings.load_settings()
    original = path.read_bytes()
    method = "GET" if route == "/indirect" else "POST"
    assert client.request(method, route, headers=headers).status_code == 403
    assert path.read_bytes() == original
    assert cached["sample"]["value"] == "original"
    assert client.post("/sync").status_code == 200
    assert json.loads(path.read_text())["sample"]["value"] == "changed"


def test_only_verified_server_step_may_write(store):
    client, path = store
    with own_request("/server") as grant:
        headers = {**AGENT, **grant}
        assert client.post("/sync", headers=headers).status_code == 403
        assert client.post("/server", headers=headers).status_code == 200
        assert json.loads(path.read_text())["sample"]["value"] == "changed"
        assert client.post("/server", headers=headers).status_code == 403
