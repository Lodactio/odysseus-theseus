"""Autosave coalescing never rewrites an explicit checkpoint or restore snapshot.

A plain PUT inside the coalesce window folds into the latest autosave
version, but a "Save version" checkpoint (force_version) or a
"Restored from vN" snapshot must keep its content even when an autosave
lands seconds later.
"""

import asyncio
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.helpers.database import disposable_database
from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import routes.document_routes as droutes
from core.database import Document, DocumentVersion
from routes.document_helpers import DocumentUpdate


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


def _put(doc_id, content, **kw):
    ep = _endpoint("PUT", "/api/document/{doc_id}")
    return asyncio.run(ep(_req(), doc_id, DocumentUpdate(content=content, **kw)))


def _restore(doc_id, num):
    ep = _endpoint("POST", "/api/document/{doc_id}/restore/{num}")
    return asyncio.run(ep(_req(), doc_id, num))


def _versions(doc_id):
    db = _TS()
    try:
        rows = (db.query(DocumentVersion).filter(DocumentVersion.document_id == doc_id)
                .order_by(DocumentVersion.version_number).all())
        return [(v.version_number, v.content, v.summary) for v in rows]
    finally:
        db.close()


def test_autosaves_within_the_window_fold_into_one_version():
    doc_id = _create_doc()
    _put(doc_id, "draft a")
    _put(doc_id, "draft b")
    assert _versions(doc_id) == [
        (1, "v1 text", "Initial version"),
        (2, "draft b", "Manual edit"),
    ]


def test_autosave_after_save_version_keeps_the_checkpoint():
    doc_id = _create_doc()
    _put(doc_id, "checkpoint text", force_version=True, summary="Saved version")
    _put(doc_id, "typed afterwards")
    versions = _versions(doc_id)
    assert (2, "checkpoint text", "Saved version") in versions
    assert versions[-1] == (3, "typed afterwards", "Manual edit")


def test_autosave_after_restore_keeps_the_restore_snapshot():
    doc_id = _create_doc()
    _put(doc_id, "second text", force_version=True, summary="Saved version")
    _restore(doc_id, 1)
    _put(doc_id, "edited after restore")
    versions = _versions(doc_id)
    assert (3, "v1 text", "Restored from v1") in versions
    assert versions[-1] == (4, "edited after restore", "Manual edit")
