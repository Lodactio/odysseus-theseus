"""Allocate document version numbers in one place.

Every writer that snapshots a document (user saves, restores, AI edits, the
email draft tool, OCR re-extraction) goes through ``append_document_version``.
The unique ``(document_id, version_number)`` index makes a lost race fail
loudly instead of writing two rows with the same number; this helper turns
that failure into a retry with the next free number.
"""

from __future__ import annotations

import logging
import uuid
from typing import Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from core.database import Document, DocumentVersion

logger = logging.getLogger(__name__)

# Bounded so a persistent integrity failure (not a race) surfaces as an error
# instead of looping. Each retry re-reads the highest stored number.
_MAX_ALLOCATION_ATTEMPTS = 5


def _next_version_number(db, doc: Document) -> int:
    stored_max = (
        db.query(func.max(DocumentVersion.version_number))
        .filter(DocumentVersion.document_id == doc.id)
        .scalar()
    )
    return max(int(doc.version_count or 0), int(stored_max or 0)) + 1


def append_document_version(
    db,
    doc: Document,
    *,
    content: str,
    summary: Optional[str],
    source: str,
    version_id: Optional[str] = None,
) -> DocumentVersion:
    """Add the next version row for ``doc`` and bump ``doc.version_count``.

    The row is flushed inside a savepoint, so a unique-index collision with a
    concurrent writer rolls back only this insert and is retried with a fresh
    number. The caller still owns the surrounding transaction and commits it.
    """
    last_error: Optional[IntegrityError] = None
    for _attempt in range(_MAX_ALLOCATION_ATTEMPTS):
        number = _next_version_number(db, doc)
        ver = DocumentVersion(
            id=version_id or str(uuid.uuid4()),
            document_id=doc.id,
            version_number=number,
            content=content,
            summary=summary,
            source=source,
        )
        try:
            with db.begin_nested():
                db.add(ver)
                db.flush()
        except IntegrityError as exc:
            last_error = exc
            logger.info(
                "Version number %s for document %s was taken concurrently; retrying",
                number, doc.id,
            )
            continue
        doc.version_count = number
        return ver
    raise last_error  # type: ignore[misc]
