"""Email settings require a person before any mail, model, or persistence work."""
import json
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from core import middleware
from routes.email import email_helpers, email_routes
from src import settings, tool_security


@pytest.mark.parametrize("login", [True, False])
def test_email_settings_require_person_and_refresh_cache(tmp_path, monkeypatch, login):
    path = tmp_path / "settings.json"
    original = {"email_writing_style": "original", "other": True}
    path.write_text(json.dumps(original))
    monkeypatch.setenv("AUTH_ENABLED", str(login).lower())
    monkeypatch.setattr(settings, "SETTINGS_FILE", str(path))
    monkeypatch.setattr(settings, "_settings_cache", None)
    monkeypatch.setattr(settings, "_CACHE_TTL", float("inf"))
    monkeypatch.setattr(settings, "_features_cache", None)
    monkeypatch.setattr(email_helpers, "SETTINGS_FILE", path)
    monkeypatch.setattr(email_routes, "_start_poller", lambda: None)
    monkeypatch.setattr(tool_security, "owner_is_admin_or_single_user", lambda user: user == "alice")
    fetch = AsyncMock()
    monkeypatch.setattr(email_routes.mail, "list_messages", fetch)
    app = FastAPI()

    @app.middleware("http")
    async def signed_in(request: Request, call_next):
        request.state.current_user = "alice" if login else ""
        return await call_next(request)

    app.include_router(email_routes.setup_email_routes())
    headers = {middleware.INTERNAL_TOOL_HEADER: middleware.INTERNAL_TOOL_TOKEN}
    if login:
        headers["X-Odysseus-Owner"] = "alice"
    with TestClient(app) as client:
        assert settings.get_setting("email_writing_style") == "original"
        response = client.post("/api/email/extract-style", headers=headers, json={})
        assert response.status_code == 403
        fetch.assert_not_called()
        for route in ("style", "config"):
            response = client.put(f"/api/email/{route}", headers=headers, json={"style": "agent"})
            assert response.status_code == 403
        assert json.loads(path.read_text()) == original
        assert client.put("/api/email/style", json={"style": "human"}).json() == {"success": True}
        assert json.loads(path.read_text()) == {**original, "email_writing_style": "human"}
        assert settings.get_setting("email_writing_style") == "human"
