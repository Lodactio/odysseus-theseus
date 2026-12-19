"""DOCX import through python-mammoth: structure, images, style map, fallbacks.

The old import ran MarkItDown alone, which drops embedded images; the
LibreOffice conversion wall clock was a hardcoded 120 seconds.
"""

import base64
import subprocess
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

docx = pytest.importorskip("docx")
pytest.importorskip("mammoth")
pytest.importorskip("markitdown")

from src.office_doc import docx_to_markdown  # noqa: E402

# 1x1 transparent PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def _make_docx(path: Path) -> Path:
    document = docx.Document()
    document.add_paragraph("Quarterly report", style="Title")
    document.add_heading("Summary", level=1)
    document.add_paragraph("Revenue went up.", style="Quote")
    document.add_paragraph("first point", style="List Bullet")
    document.add_paragraph("second point", style="List Bullet")
    table = document.add_table(rows=2, cols=2)
    for r, row in enumerate([("Name", "Value"), ("alpha", "1")]):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    document.add_picture(BytesIO(_PNG))
    document.save(path)
    return path


def test_docx_import_keeps_structure_and_stores_images_as_upload_references(tmp_path):
    source = _make_docx(tmp_path / "report.docx")
    saved = []

    def save_image(data, filename):
        saved.append((data, filename))
        return "b" * 32 + ".png"

    markdown = docx_to_markdown(str(source), save_image=save_image)

    assert markdown.splitlines()[0] == "# Quarterly report"  # Title style map
    assert "# Summary" in markdown
    assert "> Revenue went up." in markdown  # Quote style map
    assert "* first point" in markdown or "- first point" in markdown
    assert "| Name | Value |" in markdown
    assert "| alpha | 1 |" in markdown
    assert saved == [(_PNG, "docx-image-1.png")]
    assert f"](/api/upload/{'b' * 32}.png)" in markdown
    assert "data:" not in markdown


def test_docx_import_drops_unstored_images_to_alt_text(tmp_path):
    source = _make_docx(tmp_path / "report.docx")

    markdown = docx_to_markdown(str(source), save_image=lambda data, name: None)

    assert "![" not in markdown and "/api/upload/" not in markdown
    assert "# Summary" in markdown


def test_docx_import_returns_none_for_unreadable_file_so_callers_fall_back(tmp_path):
    broken = tmp_path / "broken.docx"
    broken.write_bytes(b"not a zip")

    assert docx_to_markdown(str(broken)) is None


def _import_endpoint(monkeypatch, tmp_path, handler):
    import routes.document.document_routes as routes
    import src.auth_helpers as auth
    import src.office_doc as office_doc

    monkeypatch.setattr(auth, "require_privilege", lambda *a: "alice")
    created = {}

    def create(**kwargs):
        created.update(kwargs)
        return "doc-1"

    monkeypatch.setattr(office_doc, "create_office_document", create)
    doc = SimpleNamespace(owner="alice")
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = doc
    monkeypatch.setattr(routes, "SessionLocal", lambda: db)
    monkeypatch.setattr(routes, "_doc_to_dict", lambda d: {"id": "doc-1"})
    router = routes.setup_document_routes(MagicMock(), handler)
    endpoint = next(r.endpoint for r in router.routes if r.path == "/api/documents/import-docx")
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(auth_manager=None)),
        client=SimpleNamespace(host="127.0.0.1"),
        state=SimpleNamespace(),
    )
    return endpoint, request, created


def _handler(source: Path, image_error=None):
    handler = MagicMock()
    handler.upload_dir = source.parent
    uploads = []

    def save_upload(upload, client_ip, owner=None):
        uploads.append((upload.filename, upload.file.read(), owner))
        if upload.filename.startswith("docx-image-"):
            if image_error:
                raise image_error
            return {"id": "c" * 32 + ".png"}
        return {"id": "a" * 32 + ".docx", "original_name": "report.docx"}

    handler.save_upload.side_effect = save_upload
    handler.resolve_upload.return_value = {"path": str(source)}
    return handler, uploads


@pytest.mark.asyncio
async def test_import_route_saves_docx_images_through_upload_handler(monkeypatch, tmp_path):
    from fastapi import HTTPException

    source = _make_docx(tmp_path / "report.docx")
    handler, uploads = _handler(source)
    endpoint, request, created = _import_endpoint(monkeypatch, tmp_path, handler)

    await endpoint(request, SimpleNamespace(filename="report.docx", file=BytesIO(b"docx")), None)

    assert [(name, owner) for name, _, owner in uploads[1:]] == [("docx-image-1.png", "alice")]
    assert uploads[1][1] == _PNG
    body = created["body_text"]
    assert body.startswith(f'<!-- docx_source upload_id="{"a" * 32}.docx" -->\n# Quarterly report')
    assert f"(/api/upload/{'c' * 32}.png)" in body
    assert created["language"] == "docx" and created["owner"] == "alice"

    # A rate-limited image keeps the import going without the picture.
    handler, uploads = _handler(source, image_error=HTTPException(429, "slow down"))
    endpoint, request, created = _import_endpoint(monkeypatch, tmp_path, handler)
    await endpoint(request, SimpleNamespace(filename="report.docx", file=BytesIO(b"docx")), None)
    assert "/api/upload/" not in created["body_text"]
    assert "| alpha | 1 |" in created["body_text"]


@pytest.mark.asyncio
async def test_import_route_falls_back_to_markitdown_when_mammoth_fails(monkeypatch, tmp_path):
    import src.office_doc as office_doc
    import src.markitdown_runtime as runtime

    source = _make_docx(tmp_path / "report.docx")
    handler, _ = _handler(source)
    endpoint, request, created = _import_endpoint(monkeypatch, tmp_path, handler)
    monkeypatch.setattr(office_doc, "docx_to_markdown", lambda *a, **k: None)
    monkeypatch.setattr(runtime, "convert_to_markdown", lambda path: "fallback text")

    await endpoint(request, SimpleNamespace(filename="report.docx", file=BytesIO(b"docx")), None)

    assert created["body_text"].endswith("\nfallback text")


@pytest.mark.asyncio
@pytest.mark.parametrize("configured, expected", [(300, 300), (1, 5), (10**9, 3600), ("junk", 120)])
async def test_libreoffice_conversion_timeout_comes_from_settings(monkeypatch, tmp_path, configured, expected):
    import routes.document.document_routes as routes
    import src.auth_helpers as auth
    import src.settings as settings

    monkeypatch.setattr(auth, "require_privilege", lambda *a: "alice")
    monkeypatch.setattr(
        settings, "get_setting",
        lambda key, default=None: configured if key == "document_conversion_timeout_seconds" else default,
    )
    doc = SimpleNamespace(owner="alice", session_id=None, current_content='<!-- docx_source upload_id="' + "a" * 32 + '" -->')
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = doc
    monkeypatch.setattr(routes, "SessionLocal", lambda: db)
    source = tmp_path / "original.docx"
    source.write_bytes(b"original-file")
    handler = MagicMock()
    handler.upload_dir = tmp_path
    handler.resolve_upload.return_value = {"path": str(source)}
    monkeypatch.setattr("shutil.which", lambda executable: "/fake/soffice")
    seen = []

    def run(command, **kwargs):
        seen.append(kwargs["timeout"])
        (Path(command[command.index("--outdir") + 1]) / "original.pdf").write_bytes(b"%PDF")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    router = routes.setup_document_routes(MagicMock(), handler)
    endpoint = next(r.endpoint for r in router.routes if r.path.endswith("/convert-original/{target}"))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(auth_manager=None)))

    await endpoint("doc", "pdf", request)

    assert seen == [expected]
