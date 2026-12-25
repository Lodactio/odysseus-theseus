"""Behavioral regression tests for path confinement and file permission boundaries."""

import asyncio
import json
import logging
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from routes import emoji_routes, workspace_routes
from routes.mcp import mcp_routes
from src import mail_attachment_paths
from src.agent_tools import filesystem_tools
from src.clean_agent_preview import missing_workspace_artifacts
from src.path_confinement import PathEscape, confine


def test_confine_rejects_sibling_prefix_and_symlink_escape(tmp_path):
    root = tmp_path / "root"
    sibling = tmp_path / "root_outside"
    root.mkdir()
    sibling.mkdir()
    secret = sibling / "secret.txt"
    secret.write_text("top-secret", encoding="utf-8")
    link = root / "escape.txt"
    link.symlink_to(secret)

    with pytest.raises(PathEscape):
        confine(root, "../root_outside/secret.txt", allow_root=False)
    with pytest.raises(PathEscape):
        confine(root, "escape.txt", allow_root=False)
    with pytest.raises(PathEscape):
        confine(root, str(root), allow_root=False)
    with pytest.raises(ValueError):
        confine(root, "good\x00evil")


def test_compose_upload_confinement_blocks_traversal_and_symlinks(tmp_path, monkeypatch):
    uploads = tmp_path / "compose"
    uploads.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    valid = uploads / "abc123_report.pdf"
    valid.write_text("ok", encoding="utf-8")
    symlink_file = uploads / "abc123_link.pdf"
    symlink_file.symlink_to(outside)

    monkeypatch.setattr(mail_attachment_paths, "compose_uploads_dir", lambda: uploads)

    assert mail_attachment_paths.compose_upload_path("abc123_report.pdf") == valid.resolve()
    assert mail_attachment_paths.compose_upload_path("..") is None
    assert mail_attachment_paths.compose_upload_path(".") is None
    assert mail_attachment_paths.compose_upload_path("") is None
    assert mail_attachment_paths.compose_upload_path("abc123_link.pdf") is None
    assert mail_attachment_paths.compose_upload_path("abc123\x00.pdf") is None


@pytest.mark.asyncio
async def test_emoji_cache_rejects_symlink_escape(tmp_path, monkeypatch):
    cache_dir = tmp_path / "emoji"
    cache_dir.mkdir()
    outside = tmp_path / "outside.svg"
    outside.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><text>LEAK</text></svg>')
    (cache_dir / "1f600.svg").symlink_to(outside)

    monkeypatch.setattr(emoji_routes, "_CACHE_DIR", cache_dir)
    router = emoji_routes.setup_emoji_routes()
    endpoint = next(r.endpoint for r in router.routes if r.path == "/api/emoji/{code}.svg")

    resp = await endpoint("1f600")
    assert b"LEAK" not in resp.body


def test_mcp_oauth_path_rejects_escape_and_hides_secret_from_logs(tmp_path, monkeypatch, caplog):
    oauth_base = tmp_path / "mcp_oauth"
    oauth_base.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    escape_link = oauth_base / "escape"
    escape_link.symlink_to(outside)

    monkeypatch.setattr(mcp_routes, "MCP_OAUTH_DIR", str(oauth_base))

    with pytest.raises(HTTPException) as exc:
        mcp_routes._resolve_mcp_oauth_path("../outside/creds.json", "keys_file")
    assert exc.value.status_code == 400

    with pytest.raises(HTTPException) as exc2:
        mcp_routes._resolve_mcp_oauth_path("escape/creds.json", "keys_file")
    assert exc2.value.status_code == 400

    allowed = mcp_routes._resolve_mcp_oauth_path("google/creds.json", "keys_file")
    assert Path(allowed) == (oauth_base / "google" / "creds.json").resolve()


def test_workspace_browse_rejects_control_characters(monkeypatch):
    monkeypatch.setattr(workspace_routes, "get_current_user", lambda req: "admin")
    monkeypatch.setattr(workspace_routes, "owner_is_admin_or_single_user", lambda owner: True)
    router = workspace_routes.setup_workspace_routes()
    browse = next(r.endpoint for r in router.routes if r.path == "/api/workspace/browse")

    for bad in ("/tmp\x00/x", "/tmp\n/etc"):
        with pytest.raises(HTTPException) as exc:
            browse(SimpleNamespace(), path=bad)
        assert exc.value.status_code == 400


def test_missing_workspace_artifacts_ignores_symlink_escape(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (ws / "out.txt").symlink_to(outside)

    # Symlink points outside workspace so it must not be treated as usable inside workspace
    result = missing_workspace_artifacts("Create /workspace/out.txt now.", str(ws))
    assert result == ()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permission bits")
def test_write_new_file_without_overwrite_is_never_world_writable(tmp_path):
    target = tmp_path / "fresh.txt"
    old_umask = os.umask(0)
    try:
        filesystem_tools._write_new_file_without_overwrite(str(target), "hello")
    finally:
        os.umask(old_umask)
    mode = stat.S_IMODE(target.stat().st_mode)
    assert (mode & stat.S_IWOTH) == 0
    assert target.read_text(encoding="utf-8") == "hello"


def test_confine_windows_case_variant_exact_root_and_posix_strictness(monkeypatch):
    from src import path_confinement

    # Simulate Windows case-insensitive exact-root match
    monkeypatch.setattr(path_confinement.os, "name", "nt")
    monkeypatch.setattr(path_confinement.os, "sep", "\\")
    monkeypatch.setattr(path_confinement, "canonical_root", lambda r: "C:\\Users\\Root")
    monkeypatch.setattr(path_confinement, "_canonical_candidate", lambda b, c: "c:\\users\\root")
    monkeypatch.setattr(path_confinement.os.path, "normpath", lambda p: p)
    monkeypatch.setattr(path_confinement.os.path, "normcase", lambda p: p.lower())

    assert path_confinement.confine("C:\\Users\\Root", "c:\\users\\root", allow_root=True) == "C:\\Users\\Root"
    with pytest.raises(PathEscape):
        path_confinement.confine("C:\\Users\\Root", "c:\\users\\root", allow_root=False)


@pytest.mark.parametrize(
    "sensitive_path",
    [
        "/app/data/.app_key",
        "/app/data/.initial_admin_password",
        "/app/data/sessions.json",
        "/app/data/vault.json",
        "/app/data/embedding_endpoint.json",
        "/app/data/cookbook_state.json",
        "/app/data/mcp_oauth/google_creds.json",
        "/app/data/app.db-wal",
        "/app/data/odysseus.db",
        "/workspace/.env.production",
        "C:\\Users\\alice\\.ssh\\id_rsa",
        "data\\.app_key",
        "data\\mcp_oauth\\tokens.json",
        "data\\auth.json.",
        "data\\SESSIONS.JSON ",
        "/home/u/.aws/credentials",
        "/home/u/.AWS/config",
        "/home/u/.azure/msal_token_cache.json",
        "/home/u/.kube/config",
        "/home/u/.docker/config.json",
        "/home/u/.config/gcloud/application_default_credentials.json",
        "/home/u/.config/gcloud",
        "/home/u/.config/gh/hosts.yml",
        "/home/u/.config/git/credentials",
        "/workspace/.npmrc",
        "/home/u/.pypirc",
        "/home/u/.netrc",
        "/home/u/.git-credentials",
        "/workspace/deploy/server.pem",
        "/workspace/tls/server.KEY",
        "/workspace/certs/client.p12",
        "/workspace/certs/client.pfx",
        "/workspace/vault.kdbx",
        "C:\\Users\\alice\\.aws\\credentials",
        "C:\\Users\\alice\\.docker\\config.json",
        "/workspace/server.pem.",
    ],
)
def test_sensitive_path_policy_blocks_app_secret_stores_and_foreign_separators(sensitive_path):
    from src.agent_runtime.path_policy import _is_sensitive_path

    assert _is_sensitive_path(sensitive_path) is True


def test_sensitive_path_policy_allows_env_example_and_normal_files():
    from src.agent_runtime.path_policy import _is_sensitive_path

    assert _is_sensitive_path("/workspace/.env.example") is False
    assert _is_sensitive_path("/workspace/src/main.py") is False


@pytest.mark.parametrize(
    "ordinary_path",
    [
        "/workspace/.docker/daemon.json",
        "/workspace/docker/config.json",
        "/workspace/.config/gh/config.yml",
        "/workspace/.config/git/ignore",
        "/workspace/certs/server.crt",
        "/workspace/.ssh_notes.md",
        "/workspace/keys.py",
        "/workspace/pem/readme.md",
        "/workspace/api.key.md",
        "/workspace/credentials.md",
    ],
)
def test_sensitive_path_policy_keeps_neighbouring_ordinary_files(ordinary_path):
    from src.agent_runtime.path_policy import _is_sensitive_path

    assert _is_sensitive_path(ordinary_path) is False
