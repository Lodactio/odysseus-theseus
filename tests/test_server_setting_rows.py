"""Settings rows for the formerly API-only settings match the server.

The rows' bounds and defaults live in
frontend/src/features/settings/domain/serverSettingRows.js. These tests read
them through Node and check each against the real POST /api/auth/settings
handler (clamping, booleans, choices) and DEFAULT_SETTINGS, so a server range
change cannot leave a row offering different bounds.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException

import routes.auth_routes as auth_routes
from src import settings as settings_mod
from tests.test_retired_settings_interfaces import _AuthManager, _Request, _route

ROOT = Path(__file__).resolve().parents[1]

_DUMP = (
    "import('./frontend/src/features/settings/domain/serverSettingRows.js')"
    ".then(m => process.stdout.write(JSON.stringify(m.allServerSettingFields())))"
)


def _node(args):
    return subprocess.run(
        ["node", *args],
        cwd=ROOT,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.fixture(scope="module")
def specs():
    result = _node(["--input-type=module", "-e", _DUMP])
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def post_settings(monkeypatch):
    store = dict(settings_mod.DEFAULT_SETTINGS)
    monkeypatch.setattr(auth_routes, "migrate_from_settings", lambda: None)
    monkeypatch.setattr(auth_routes, "_load_settings", lambda: dict(store))
    monkeypatch.setattr(auth_routes, "_save_settings", lambda updated: store.update(updated))
    handler = _route(auth_routes.setup_auth_routes(_AuthManager()), "/api/auth/settings", "POST")

    async def post(body, admin=True):
        await handler(_Request(body, admin=admin))
        return store

    return post


def test_node_domain_tests_pass():
    result = _node(["--test", "tests/serverSettingRows.test.mjs"])
    assert result.returncode == 0, result.stdout + result.stderr


def test_every_row_names_a_real_setting_with_the_same_default(specs):
    assert len(specs) == 71
    for spec in specs:
        assert spec["key"] in settings_mod.DEFAULT_SETTINGS, spec["key"]
        assert spec["default"] == settings_mod.DEFAULT_SETTINGS[spec["key"]], spec["key"]


@pytest.mark.asyncio
async def test_row_bounds_are_the_server_clamp_range(specs, post_settings):
    numeric = [s for s in specs if s["kind"] in ("int", "float")]
    step = {"int": 1, "float": 0.25}
    low = {s["key"]: s["min"] - step[s["kind"]] for s in numeric}
    high = {s["key"]: s["max"] * 10 + 1 for s in numeric}
    store = await post_settings(low)
    for spec in numeric:
        assert store[spec["key"]] == spec["min"], spec["key"]
    store = await post_settings(high)
    for spec in numeric:
        assert store[spec["key"]] == spec["max"], spec["key"]


@pytest.mark.asyncio
async def test_the_certificate_exception_list_takes_single_servers_from_an_admin(post_settings):
    key = "tls_legacy_certificate_servers"
    store = await post_settings({key: ["Mail.Home.lan:993", "mail.home.lan:993", "[::1]:465"]})
    assert store[key] == ["mail.home.lan:993", "[::1]:465"]
    for bad in (["*.home.lan:993"], ["mail.home.lan"], "mail.home.lan:993"):
        with pytest.raises(HTTPException) as refused:
            await post_settings({key: bad})
        assert refused.value.status_code == 400
    with pytest.raises(HTTPException) as refused:
        await post_settings({key: ["mail.home.lan:993"]}, admin=False)
    assert refused.value.status_code == 403


@pytest.mark.asyncio
async def test_switches_and_choices_are_validated(specs, post_settings):
    for spec in specs:
        if spec["kind"] == "bool":
            store = await post_settings({spec["key"]: not spec["default"]})
            assert store[spec["key"]] is (not spec["default"])
            with pytest.raises(HTTPException) as exc:
                await post_settings({spec["key"]: "false"})
            assert exc.value.status_code == 400, spec["key"]
        elif spec["kind"] == "choice":
            for choice in spec["choices"]:
                store = await post_settings({spec["key"]: choice["value"]})
                assert store[spec["key"]] == choice["value"]
            with pytest.raises(HTTPException):
                await post_settings({spec["key"]: "bogus"})


@pytest.mark.asyncio
async def test_rows_are_admin_only_like_the_server(specs, post_settings):
    with pytest.raises(HTTPException) as exc:
        await post_settings({specs[0]["key"]: specs[0]["default"]}, admin=False)
    assert exc.value.status_code in (401, 403)
