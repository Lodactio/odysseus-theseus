"""B1: one native APP_PORT default, and the container tells the app its port."""
from pathlib import Path

import yaml

from src import constants
from src.constants import DEFAULT_APP_PORT, internal_api_base

ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILES = ("docker-compose.yml", "docker-compose.gpu-nvidia.yml", "docker-compose.gpu-amd.yml")


def test_default_app_port_matches_native_bind_default():
    assert DEFAULT_APP_PORT == 7011
    for name in ("app.py", "launcher.py"):
        assert 'os.getenv("APP_PORT", str(DEFAULT_APP_PORT))' in (ROOT / name).read_text(encoding="utf-8")


def test_fallbacks_share_the_default(monkeypatch):
    monkeypatch.delenv("APP_PORT", raising=False)
    monkeypatch.delenv("ODYSSEUS_INTERNAL_BASE", raising=False)
    monkeypatch.delenv("OAUTH_REDIRECT_BASE_URL", raising=False)
    monkeypatch.delenv("APP_PUBLIC_URL", raising=False)
    from companion import pairing
    from src import mcp_oauth

    assert internal_api_base() == f"http://127.0.0.1:{DEFAULT_APP_PORT}"
    assert mcp_oauth._resolve_redirect_base() == f"http://localhost:{DEFAULT_APP_PORT}"
    assert pairing.default_port() == DEFAULT_APP_PORT


def _uvicorn_port_from_cmd():
    for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines():
        if line.startswith("CMD [") and "uvicorn" in line:
            parts = [p.strip().strip('"') for p in line[len("CMD ["):-1].split(",")]
            return parts[parts.index("--port") + 1]
    raise AssertionError("Dockerfile has no uvicorn CMD")


def test_dockerfile_sets_app_port_to_the_uvicorn_port():
    port = _uvicorn_port_from_cmd()
    assert f"ENV APP_PORT={port}" in (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_compose_passes_the_container_port(monkeypatch):
    port = _uvicorn_port_from_cmd()
    for name in COMPOSE_FILES:
        compose = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
        env = compose["services"]["odysseus"]["environment"]
        assert f"APP_PORT={port}" in env, name
        monkeypatch.setenv("APP_PORT", port)
        monkeypatch.delenv("ODYSSEUS_INTERNAL_BASE", raising=False)
        assert constants.internal_api_base() == f"http://127.0.0.1:{port}"
