"""Campaign #278 C3: model control and catalog reads cannot edit settings."""
from unittest.mock import AsyncMock

import httpx
import pytest

from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from tests.test_cookbook_endpoint_registration import (
    _endpoint,
    _launch_llm,
    endpoint_db,
    endpoint_http_api,
)

_AGENT = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN, "X-Odysseus-Owner": "alice"}


@pytest.mark.asyncio
async def test_internal_delete_cannot_clear_defaults_even_with_matching_session(endpoint_db, endpoint_http_api):
    ep = _launch_llm("org/model", 8001, "current")
    settings = endpoint_http_api["settings"]
    settings["default_endpoint_id"] = ep
    async with httpx.AsyncClient(base_url="http://testserver") as client:
        path = f"/api/model-endpoints/{ep}"
        response = await client.delete(path, headers=_AGENT, params={"expected_cookbook_serve_session_id": "current"})
        assert response.status_code == 403
        assert _endpoint(endpoint_db, ep) is not None
        assert settings["default_endpoint_id"] == ep
        assert (await client.delete(path)).status_code == 200
        assert _endpoint(endpoint_db, ep) is None
        assert settings["default_endpoint_id"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "/api/model-endpoints", "/api/model-endpoints/probe-local", "/api/models?refresh=true&wait_refresh=true",
])
async def test_internal_reads_do_not_reconcile_stale_defaults(path, endpoint_db, endpoint_http_api, monkeypatch):
    from routes import model_routes

    ep = _launch_llm("org/model", 8001, "stale")
    settings = endpoint_http_api["settings"]
    settings["default_endpoint_id"] = ep
    monkeypatch.setattr(model_routes, "_active_cookbook_endpoint_ids", lambda: {"local-other"})
    monkeypatch.setattr(model_routes, "effective_user", lambda request: "alice")
    monkeypatch.setattr(model_routes, "_classify_endpoint", lambda *args, **kwargs: "remote")
    async with httpx.AsyncClient(base_url="http://testserver") as client:
        assert (await client.get(path, headers=_AGENT)).status_code == 200
        assert _endpoint(endpoint_db, ep).is_enabled
        assert settings["default_endpoint_id"] == ep
        assert (await client.get("/api/model-endpoints")).status_code == 200
        assert not _endpoint(endpoint_db, ep).is_enabled
        assert settings["default_endpoint_id"] == ""


@pytest.mark.asyncio
async def test_delegated_image_launch_registers_without_changing_settings(endpoint_db, monkeypatch, tmp_path):
    from starlette.requests import Request
    from routes import cookbook_routes
    from routes.cookbook_helpers import ServeRequest
    from src import settings

    saved = []
    monkeypatch.setattr(settings, "load_settings", lambda: {})
    monkeypatch.setattr(settings, "save_settings", saved.append)
    monkeypatch.setattr(cookbook_routes, "TMUX_LOG_DIR", tmp_path)
    monkeypatch.setattr(cookbook_routes, "require_admin", lambda request: None)
    monkeypatch.setattr(cookbook_routes, "_binary_available", AsyncMock(return_value=True))
    monkeypatch.setattr(cookbook_routes, "load_stored_hf_token", lambda **kwargs: "")
    monkeypatch.setattr(cookbook_routes, "run_scp_async", AsyncMock(return_value=(0, b"", b"")))
    monkeypatch.setattr(cookbook_routes, "run_ssh_command_async", AsyncMock(return_value=(0, b"", b"")))
    serve = next(route.endpoint for route in cookbook_routes.setup_cookbook_routes().routes
                 if route.path == "/api/model/serve")
    request = Request({"type": "http", "headers": [], "state": {"current_user": "internal-tool"}})
    cmd = "python scripts/diffusion_server.py --port 8100"
    for _ in range(2):
        result = await serve(request, ServeRequest(repo_id="org/model", cmd=cmd, remote_host="gpu-box"))
        assert _endpoint(endpoint_db, result["endpoint_id"]).model_type == "image"
        assert saved == []
    await serve(Request({"type": "http", "headers": []}),
                ServeRequest(repo_id="org/model", cmd=cmd, remote_host="gpu-box"))
    assert saved == [{"image_gen_enabled": True}]
