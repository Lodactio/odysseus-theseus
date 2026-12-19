"""Auto-create a Document row from an Office attachment.

When a .docx (and friends) lands in chat, the full extracted text is stored
as a Document so the agent can page through it with `manage_documents
action=read offset=…` even after the inline chat payload was capped. Mirrors
the PDF auto-doc pattern in `src.pdf_form_doc`.
"""

import io
import logging
import re
import uuid
from typing import Callable, Optional

logger = logging.getLogger(__name__)


def create_office_document(
    session_id: str,
    upload_id: str,
    title: str,
    body_text: Optional[str] = None,
    language: str = "markdown",
    *,
    owner: Optional[str] = None,
) -> Optional[str]:
    """Create a Document for an Office attachment and set it active.

    Returns the new doc_id, or None on failure / empty body. The full
    extracted body lives in `current_content`, so the agent can fetch
    arbitrary windows via `manage_documents action=read` even when the
    inline chat copy was truncated.
    """
    from src.database import (
        SessionLocal,
        Document,
        DocumentVersion,
        Session as DbSession,
    )
    from src.agent_tools.document_tools import set_active_document

    if not body_text or not body_text.strip():
        return None

    db = SessionLocal()
    try:
        doc_id = str(uuid.uuid4())
        ver_id = str(uuid.uuid4())
        sess = db.query(DbSession).filter(DbSession.id == session_id).first()
        if owner and sess and sess.owner != owner:
            raise ValueError("Office document session belongs to a different owner")
        doc = Document(
            id=doc_id,
            session_id=session_id,
            title=title,
            language=language or "markdown",
            current_content=body_text,
            version_count=1,
            is_active=True,
            owner=owner or (sess.owner if sess else None),
        )
        ver = DocumentVersion(
            id=ver_id,
            document_id=doc_id,
            version_number=1,
            content=body_text,
            summary="Imported from Office attachment",
            source="upload",
        )
        db.add(doc)
        db.add(ver)
        db.commit()
        set_active_document(doc_id)
        return doc_id
    except Exception as e:
        db.rollback()
        logger.error("Failed to create office document: %s", e)
        return None
    finally:
        db.close()


# Word paragraph styles Mammoth's default map leaves as plain paragraphs.
# Unmatched styles still fall back to Mammoth's defaults (headings, lists,
# tables, bold/italic, links, footnotes).
DOCX_IMPORT_STYLE_MAP = "\n".join((
    "p[style-name='Title'] => h1:fresh",
    "p[style-name='Subtitle'] => h2:fresh",
    "p[style-name='Quote'] => blockquote > p:fresh",
    "p[style-name='Intense Quote'] => blockquote > p:fresh",
    "p[style-name='Block Text'] => blockquote > p:fresh",
    "p[style-name='HTML Preformatted'] => pre:separator('\\n')",
    "p[style-name='Code'] => pre:separator('\\n')",
    "r[style-name='HTML Code'] => code",
    "r[style-name='Code Char'] => code",
))

# Raster types a browser shows. EMF/WMF/TIFF and SVG are left as alt text.
_DOCX_IMPORT_IMAGE_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}
# Security guard: one import cannot create more than this many uploads.
DOCX_IMPORT_MAX_IMAGES = 40
_EMPTY_IMAGE_RE = re.compile(r"!\[([^\]\n]*)\]\(\s*\)")


def docx_to_markdown(path: str, save_image: Optional[Callable[[bytes, str], Optional[str]]] = None) -> Optional[str]:
    """Convert a .docx to Markdown with Mammoth, keeping embedded images.

    ``save_image(data, filename)`` stores one image and returns its upload id
    (or None); each stored image becomes ``![alt](/api/upload/<id>)``, the same
    reference the document editor writes for a pasted image. Images that are
    not stored keep only their alt text.

    Mammoth's HTML is turned into Markdown by MarkItDown's HTML converter,
    which drops non-http(s) links. The Markdown is then shown through the
    app's sanitized Markdown renderer like any other document. Returns None
    when Mammoth or MarkItDown is missing or the file cannot be read, so the
    caller can fall back to plain MarkItDown or the native extractor.
    """
    try:
        import mammoth
        from markitdown import MarkItDown, StreamInfo
    except ImportError:
        return None

    stored = [0]

    def convert_image(image):
        alt = (getattr(image, "alt_text", None) or "").strip()
        content_type = (getattr(image, "content_type", None) or "").lower()
        ext = _DOCX_IMPORT_IMAGE_TYPES.get(content_type)
        if save_image is None or ext is None or stored[0] >= DOCX_IMPORT_MAX_IMAGES:
            return {"src": "", "alt": alt}
        try:
            with image.open() as stream:
                data = stream.read()
            upload_id = save_image(data, f"docx-image-{stored[0] + 1}{ext}") if data else None
        except Exception as exc:  # one bad image must not fail the import
            logger.warning("DOCX image import skipped: %s", exc)
            upload_id = None
        if not upload_id:
            return {"src": "", "alt": alt}
        stored[0] += 1
        return {"src": f"/api/upload/{upload_id}", "alt": alt}

    try:
        with open(path, "rb") as source:
            result = mammoth.convert_to_html(
                source,
                style_map=DOCX_IMPORT_STYLE_MAP,
                convert_image=mammoth.images.img_element(convert_image),
            )
        html = result.value or ""
        converted = MarkItDown().convert_stream(
            io.BytesIO(html.encode("utf-8")),
            stream_info=StreamInfo(mimetype="text/html", extension=".html", charset="utf-8"),
        )
    except Exception as exc:
        logger.warning("Mammoth DOCX import failed for %s: %s", path, exc)
        return None
    text = getattr(converted, "markdown", None) or getattr(converted, "text_content", None) or ""
    return _EMPTY_IMAGE_RE.sub(lambda m: m.group(1), text).strip() or None
