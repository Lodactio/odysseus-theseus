"""Long text pasted into the chat box travels as an attachment, in full."""

import io
import json
import os
import subprocess
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import Headers, UploadFile

import routes.upload_routes as upload_routes
from src import settings as settings_mod
from src.document_processor import MAX_INLINE_ATTACHMENT_CHARS, build_user_content
from src.settings_scrub import project_user_settings
from src.upload_handler import UploadHandler

ROOT = Path(__file__).resolve().parents[1]


def _node(*args):
    return subprocess.run(
        ["node", *args], cwd=ROOT, env=os.environ.copy(),
        capture_output=True, text=True, timeout=60,
    )


def _handler(tmp_path):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    return UploadHandler(str(tmp_path), str(uploads))


def _file(text, name="pasted-text.txt"):
    return UploadFile(io.BytesIO(text.encode()), filename=name, headers=Headers({"content-type": "text/plain"}))


def _content(handler, tmp_path, ids):
    return build_user_content("Summarize this", ids, str(tmp_path / "uploads"), handler, owner="ada")


def test_node_domain_tests_pass():
    result = _node("--test", "tests/pastedText.test.mjs")
    assert result.returncode == 0, result.stdout + result.stderr


def test_browser_default_matches_the_server_and_every_user_can_read_it():
    result = _node(
        "--input-type=module", "-e",
        "import('./frontend/src/features/composer/index.js')"
        ".then(m => process.stdout.write(JSON.stringify(m.DEFAULT_PASTE_TO_DOCUMENT_CHARS)))",
    )
    assert json.loads(result.stdout) == settings_mod.DEFAULT_SETTINGS["paste_to_document_chars"]
    assert "paste_to_document_chars" in project_user_settings(dict(settings_mod.DEFAULT_SETTINGS))


def test_model_gets_all_of_a_pasted_text_but_a_file_keeps_its_budget(tmp_path):
    handler = _handler(tmp_path)
    body = "line of text\n" * (MAX_INLINE_ATTACHMENT_CHARS // 4) + "THE END"
    pasted = handler.save_upload(_file(body), "1.1.1.1", owner="ada", pasted=True)
    content = _content(handler, tmp_path, [pasted["id"]])
    assert content.startswith("Summarize this\n\n=== File: pasted-text.txt ===\n[Type: ")
    assert body in content

    attached = handler.save_upload(_file(body + "\n", "notes.txt"), "1.1.1.1", owner="ada")
    content = _content(handler, tmp_path, [attached["id"]])
    assert "THE END" not in content
    assert "truncated" in content.lower()


def test_pasting_text_that_was_uploaded_before_still_sends_all_of_it(tmp_path):
    handler = _handler(tmp_path)
    body = "x" * (MAX_INLINE_ATTACHMENT_CHARS * 2)
    first = handler.save_upload(_file(body, "notes.txt"), "1.1.1.1", owner="ada")
    again = handler.save_upload(_file(body), "1.1.1.1", owner="ada", pasted=True)
    assert again["id"] == first["id"]
    assert body in _content(handler, tmp_path, [again["id"]])


def test_upload_route_marks_only_the_pasted_files(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    # The module adds its routes to one shared router; start from a clean one.
    monkeypatch.setattr(upload_routes, "router", APIRouter(prefix="/api/upload"))
    handler = _handler(tmp_path)
    app = FastAPI()
    router, _cleanup = upload_routes.setup_upload_routes(handler)
    app.include_router(router)
    response = TestClient(app).post(
        "/api/upload",
        files=[("files", ("a.txt", b"attached", "text/plain")), ("files", ("pasted-text.txt", b"pasted", "text/plain"))],
        data={"pasted": ["false", "true"]},
    )
    assert response.status_code == 200, response.text
    attached, pasted = response.json()["files"]
    rows = {row["id"]: row for row in json.loads((tmp_path / "uploads" / "uploads.json").read_text()).values()}
    assert "pasted" not in rows[attached["id"]]
    assert rows[pasted["id"]]["pasted"] is True
