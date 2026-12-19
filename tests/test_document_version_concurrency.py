"""Document saves cannot clobber newer versions or reuse a version number.

- PUT with a stale ``base_version`` is refused with 409 and the current
  document, so a late autosave cannot silently overwrite an AI edit.
  Omitting ``base_version`` keeps the old last-write-wins behaviour.
- ``(document_id, version_number)`` is unique, and the shared allocator
  retries with the next free number when it loses a race.
- The startup migration renumbers legacy duplicates before adding the index.
"""

import asyncio
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from tests.helpers.database import disposable_database
from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as database
import routes.document_routes as droutes
import src.document_versions as document_versions
from core.database import Document, DocumentVersion
from routes.document_helpers import DocumentUpdate
from src.document_versions import append_document_version


@pytest.fixture(autouse=True)
def _document_database(tmp_path):
    with disposable_database(tmp_path) as factory:
        with pytest.MonkeyPatch.context() as patcher:
            patcher.setattr(sys.modules[__name__], "_TS", factory, raising=False)
            patcher.setattr(droutes, "SessionLocal", factory)
            yield


def _req(user="alice"):
    return SimpleNamespace(state=SimpleNamespace(current_user=user))


def _endpoint(method, path):
    router = droutes.setup_document_routes(MagicMock(), None)
    for route in router.routes:
        if getattr(route, "path", None) == path and method in getattr(route, "methods", set()):
            return route.endpoint
    raise RuntimeError(f"{method} {path} not found")


def _create_doc(content="v1 text"):
    doc_id = str(uuid.uuid4())
    db = _TS()
    try:
        db.add(Document(id=doc_id, owner="alice", title="Doc", current_content=content,
                        version_count=1, is_active=True))
        db.add(DocumentVersion(id=str(uuid.uuid4()), document_id=doc_id, version_number=1,
                               content=content, summary="Initial version", source="user"))
        db.commit()
    finally:
        db.close()
    return doc_id


def _ai_edit(doc_id, content):
    db = _TS()
    try:
        doc = db.query(Document).filter(Document.id == doc_id).one()
        doc.current_content = content
        append_document_version(db, doc, content=content, summary="Edited by AI", source="ai")
        db.commit()
    finally:
        db.close()


def _put(doc_id, content, **kw):
    ep = _endpoint("PUT", "/api/document/{doc_id}")
    return asyncio.run(ep(_req(), doc_id, DocumentUpdate(content=content, **kw)))


def _versions(doc_id):
    db = _TS()
    try:
        rows = (db.query(DocumentVersion).filter(DocumentVersion.document_id == doc_id)
                .order_by(DocumentVersion.version_number).all())
        return [(v.version_number, v.content) for v in rows]
    finally:
        db.close()


def test_stale_autosave_after_ai_edit_is_refused_with_current_document():
    doc_id = _create_doc()
    _ai_edit(doc_id, "ai text")

    with pytest.raises(HTTPException) as exc:
        _put(doc_id, "stale user text", base_version=1)

    assert exc.value.status_code == 409
    assert exc.value.detail["error"] == "stale_base_version"
    assert exc.value.detail["current"]["current_content"] == "ai text"
    assert exc.value.detail["current"]["version_count"] == 2
    assert _versions(doc_id) == [(1, "v1 text"), (2, "ai text")]


def test_save_based_on_current_version_succeeds():
    doc_id = _create_doc()
    _ai_edit(doc_id, "ai text")

    saved = _put(doc_id, "user text on top", base_version=2)

    assert saved["current_content"] == "user text on top"
    assert saved["version_count"] == 3


def test_save_without_base_version_keeps_last_write_wins():
    doc_id = _create_doc()
    _ai_edit(doc_id, "ai text")

    saved = _put(doc_id, "legacy client text")

    assert saved["current_content"] == "legacy client text"
    assert _versions(doc_id)[-1] == (3, "legacy client text")


def test_unchanged_content_with_stale_base_is_not_a_conflict():
    doc_id = _create_doc()
    _ai_edit(doc_id, "ai text")

    assert _put(doc_id, "ai text", base_version=1)["version_count"] == 2


def test_duplicate_version_number_is_rejected_by_the_database():
    doc_id = _create_doc()
    db = _TS()
    try:
        db.add(DocumentVersion(id=str(uuid.uuid4()), document_id=doc_id, version_number=1,
                               content="dupe", source="user"))
        with pytest.raises(IntegrityError):
            db.commit()
    finally:
        db.close()


def test_allocator_skips_numbers_taken_behind_a_stale_version_count():
    doc_id = _create_doc()
    db = _TS()
    try:
        db.add(DocumentVersion(id=str(uuid.uuid4()), document_id=doc_id, version_number=2,
                               content="written by another writer", source="ai"))
        db.commit()
        doc = db.query(Document).filter(Document.id == doc_id).one()
        assert doc.version_count == 1
        ver = append_document_version(db, doc, content="next", summary=None, source="user")
        db.commit()
        assert ver.version_number == 3
        assert doc.version_count == 3
    finally:
        db.close()


def test_allocator_retries_after_losing_a_race(monkeypatch):
    doc_id = _create_doc()
    _ai_edit(doc_id, "v2")
    real_next = document_versions._next_version_number
    calls = []

    def racing_next(db, doc):
        calls.append(1)
        # First attempt reads before a concurrent writer committed v2.
        return 2 if len(calls) == 1 else real_next(db, doc)

    monkeypatch.setattr(document_versions, "_next_version_number", racing_next)
    db = _TS()
    try:
        doc = db.query(Document).filter(Document.id == doc_id).one()
        doc.current_content = "v3"
        number = append_document_version(db, doc, content="v3", summary=None, source="user").version_number
        db.commit()
    finally:
        db.close()

    assert len(calls) == 2
    assert number == 3
    db = _TS()
    try:
        doc = db.query(Document).filter(Document.id == doc_id).one()
        assert (doc.current_content, doc.version_count) == ("v3", 3)
    finally:
        db.close()
    assert _versions(doc_id) == [(1, "v1 text"), (2, "v2"), (3, "v3")]


def test_migration_renumbers_legacy_duplicates_then_adds_unique_index(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    engine = create_engine(f"sqlite:///{tmp_path}/legacy.db", poolclass=NullPool)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE documents (id TEXT PRIMARY KEY, version_count INTEGER)"))
        conn.execute(text(
            "CREATE TABLE document_versions (id TEXT PRIMARY KEY, document_id TEXT, "
            "version_number INTEGER, created_at DATETIME)"
        ))
        conn.execute(text("INSERT INTO documents VALUES ('d', 3), ('clean', 2)"))
        conn.execute(text(
            "INSERT INTO document_versions VALUES "
            "('a', 'd', 1, '2026-01-01'), ('b', 'd', 2, '2026-01-02'), "
            "('c', 'd', 2, '2026-01-03'), ('e', 'd', 3, '2026-01-04'), "
            "('x', 'clean', 1, '2026-01-01'), ('y', 'clean', 2, '2026-01-02')"
        ))
    monkeypatch.setattr(database, "engine", engine)

    database._migrate_document_version_number_unique()
    database._migrate_document_version_number_unique()  # idempotent

    with engine.connect() as conn:
        numbers = dict(conn.execute(text("SELECT id, version_number FROM document_versions")).fetchall())
        counts = dict(conn.execute(text("SELECT id, version_count FROM documents")).fetchall())
    assert numbers == {"a": 1, "b": 2, "c": 3, "e": 4, "x": 1, "y": 2}
    assert counts == {"d": 4, "clean": 2}
    names = {ix["name"]: ix["unique"] for ix in inspect(engine).get_indexes("document_versions")}
    assert names.get("ux_document_versions_document_number")
    engine.dispose()
