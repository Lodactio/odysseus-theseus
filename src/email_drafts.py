"""What the agent's mail tools add to mail: summaries that were made before,
the user's writing style, replies a model writes, and drafts as documents."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Optional

from src import constants
from src.email_reply_stream import email_reply_temperature
from src.execution.caller import Caller
from src.llm_timeouts import background_llm_timeout, first_candidate_url
from src.mail import interface as mail
from src.mail.contract import Account
from src.mail_workers import run_mail

# AI reply drafting: original-email excerpt at a 128,000-token window (scaled
# to the drafting model) and the call timeout. Output tokens come from the
# email_reply_max_tokens setting.
_AI_REPLY_ORIGINAL_MAX_CHARS = 6000
_AI_REPLY_TIMEOUT_SECONDS = 60


def saved_summaries() -> dict[str, dict]:
    """Summaries by subject, from a database that another program may keep."""
    path = os.environ.get("EMAIL_CACHE_DB", constants.EMAIL_CACHE_DB)
    if not os.path.exists(path):
        return {}
    try:
        conn = sqlite3.connect(path)
        try:
            rows = conn.execute("SELECT subject, sender, summary, suggested_reply FROM email_ai").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return {subject: {"sender": sender, "summary": summary, "reply": reply} for subject, sender, summary, reply in rows}


def writing_style(caller: Caller, account: Optional[str] = None) -> str:
    """The style the user set for their account, or "" when it is not theirs."""
    from src.document_writing_style import email_conventions, may_use_admin_style

    try:
        settings = json.loads((Path(constants.DATA_DIR) / "settings.json").read_text(encoding="utf-8"))
        if not caller.user and mail.needs_user():
            return ""
        found = mail.find_account(caller, account or "")
        return email_conventions(settings, found.id if found else None, allow_global=may_use_admin_style(caller.user))
    except Exception:
        return ""


def _reply_request(caller: Caller, account: Optional[str], subject: str, recipient: str, body: str):
    """``(models to try, messages)``. Reads settings and the database, and may
    ask a model server for its context size."""
    from routes.email_helpers import _build_email_reply_messages, email_context_tokens
    from src.endpoint_resolver import resolve_endpoint, resolve_utility_fallback_candidates

    candidates = []

    def add(url, model, headers):
        if url and model and (url, model) not in {found[:2] for found in candidates}:
            candidates.append((url, model, headers))

    for role in ("utility", "default"):
        try:
            add(*resolve_endpoint(role, owner=None))
        except Exception:
            pass
    for candidate in resolve_utility_fallback_candidates(owner=None) or []:
        add(*candidate)
    if not candidates:
        return [], []
    # The excerpt scales with the first candidate's context window.
    return candidates, _build_email_reply_messages(
        original_body=body, subject=subject, recipient=recipient, email_style=writing_style(caller, account),
        body_limit=_AI_REPLY_ORIGINAL_MAX_CHARS, context_tokens=email_context_tokens(*candidates[0][:2]))


async def write_reply(caller: Caller, account: Optional[str], *, subject: str, recipient: str, body: str) -> str:
    """A reply to a message, written by a model in the user's style. Raises
    ``ValueError`` with what to tell the user."""
    from routes.email_helpers import _extract_reply, email_reply_max_tokens
    from src.llm_core import llm_call_async_with_fallback

    if not body.strip():
        raise ValueError("No email body available for AI reply")
    try:
        candidates, messages = await run_mail(_reply_request, caller, account, subject, recipient, body)
        answer = await llm_call_async_with_fallback(
            candidates, messages=messages, temperature=email_reply_temperature(), max_tokens=email_reply_max_tokens(),
            timeout=background_llm_timeout(_AI_REPLY_TIMEOUT_SECONDS, first_candidate_url(candidates)),
        ) if candidates else None
    except Exception as exc:
        raise ValueError(f"AI reply generation failed: {exc}") from exc
    if not candidates:
        raise ValueError("No LLM endpoint configured for AI reply")
    reply = _extract_reply(answer or "")
    if not reply:
        raise ValueError("AI reply generation returned an empty response")
    return reply


# ── Drafts as documents ──


def _default_document_owner() -> str | None:
    """Best-effort owner for MCP-created documents.

    Used when a call carries no owner. The document library is owner-filtered,
    so stamp drafts to the configured single/default admin to keep
    assistant-created email drafts visible.
    """
    owner = os.environ.get("ODYSSEUS_DOCUMENT_OWNER", "").strip()
    if owner:
        return owner
    try:
        auth_path = Path(constants.DATA_DIR) / "auth.json"
        if not auth_path.exists():
            return None
        users = (json.loads(auth_path.read_text(encoding="utf-8")).get("users") or {})
        if not isinstance(users, dict) or not users:
            return None
        admins = [name for name, data in users.items() if isinstance(data, dict) and data.get("is_admin")]
        if len(admins) == 1:
            return admins[0]
        if len(users) == 1:
            return next(iter(users))
        return admins[0] if admins else next(iter(users))
    except Exception:
        return None


def _build_email_document_content(
    to,
    subject,
    body,
    *,
    cc=None,
    bcc=None,
    in_reply_to=None,
    references=None,
    source_uid=None,
    source_folder=None,
):
    header_lines = [f"To: {to or ''}"]
    if cc:
        header_lines.append(f"Cc: {cc}")
    if bcc:
        header_lines.append(f"Bcc: {bcc}")
    header_lines.append(f"Subject: {subject or ''}")
    if in_reply_to:
        header_lines.append(f"In-Reply-To: {in_reply_to}")
    if references:
        header_lines.append(f"References: {references}")
    if source_uid:
        header_lines.append(f"X-Source-UID: {source_uid}")
    if source_folder:
        header_lines.append(f"X-Source-Folder: {source_folder}")
    return "\n".join(header_lines) + "\n---\n" + (body or "")


def _merge_email_reply_body(existing_content: str, reply_body: str) -> str:
    """Preserve email headers and quoted chain while replacing the editable reply body."""
    if "\n---\n" not in (existing_content or ""):
        return reply_body or ""
    head, body = existing_content.split("\n---\n", 1)
    quote_markers = (
        "---------- Previous message ----------",
        "-----Original Message-----",
        "----- Original Message -----",
    )
    quote_index = -1
    for marker in quote_markers:
        idx = body.find(marker)
        if idx != -1 and (quote_index == -1 or idx < quote_index):
            quote_index = idx
    quote = body[quote_index:].strip() if quote_index != -1 else ""
    merged_body = (reply_body or "").strip()
    if quote:
        merged_body = f"{merged_body}\n\n{quote}" if merged_body else quote
    return f"{head}\n---\n{merged_body}"


def save_document(
    caller: Caller,
    account: Optional[Account],
    *,
    to,
    subject,
    body,
    title=None,
    cc=None,
    bcc=None,
    in_reply_to=None,
    references=None,
    source_uid=None,
    source_folder=None,
    source_message_id=None,
) -> dict:
    """Create an Odysseus email compose document for user review. Does not
    send. ``account`` is the one to send it from, None for the one account
    without a name."""
    from core.database import SessionLocal, Document, DocumentVersion
    try:
        from src.event_bus import fire_event
    except Exception:
        fire_event = None

    account_id, account_name = (account.id, account.name) if account else (None, None)
    content = _build_email_document_content(
        to,
        subject,
        body,
        cc=cc,
        bcc=bcc,
        in_reply_to=in_reply_to,
        references=references,
        source_uid=source_uid,
        source_folder=source_folder,
    )
    doc_id = str(uuid.uuid4())
    ver_id = str(uuid.uuid4())
    doc_title = (title or subject or "Email draft").strip() or "Email draft"
    doc_owner = caller.user or _default_document_owner()
    session_id = caller.chat_id or None

    db = SessionLocal()
    try:
        if source_uid and source_folder:
            existing = (
                db.query(Document)
                .filter(Document.is_active == True)
                .filter(Document.language == "email")
                .filter(Document.owner == doc_owner)
                .filter(Document.source_email_uid == str(source_uid))
                .filter(Document.source_email_folder == source_folder)
                .order_by(Document.updated_at.desc())
                .first()
            )
            if existing and "\n---\n" in (existing.current_content or ""):
                existing.current_content = _merge_email_reply_body(existing.current_content, body or "")
                if session_id:
                    existing.session_id = session_id
                from src.document_versions import append_document_version
                append_document_version(
                    db, existing,
                    content=existing.current_content,
                    summary="Updated by email MCP draft tool",
                    source="ai",
                    version_id=ver_id,
                )
                db.commit()
                try:
                    from src.agent_tools.document_tools import set_active_document
                    set_active_document(existing.id)
                except Exception:
                    pass
                if fire_event:
                    try:
                        fire_event("document_updated", doc_owner)
                    except Exception:
                        pass
                return {
                    "draft": True,
                    "updated": True,
                    "doc_id": existing.id,
                    "title": existing.title,
                    "language": existing.language,
                    "account": account_name,
                    "account_id": account_id,
                    "to": to,
                    "subject": subject,
                }

        doc = Document(
            id=doc_id,
            session_id=session_id,
            title=doc_title,
            language="email",
            current_content=content,
            version_count=1,
            is_active=True,
            owner=doc_owner,
            source_email_uid=source_uid,
            source_email_folder=source_folder,
            source_email_account_id=account_id,
            source_email_message_id=source_message_id,
        )
        ver = DocumentVersion(
            id=ver_id,
            document_id=doc_id,
            version_number=1,
            content=content,
            summary="Created by email MCP draft tool",
            source="ai",
        )
        db.add(doc)
        db.add(ver)
        db.commit()
        try:
            from src.agent_tools.document_tools import set_active_document
            set_active_document(doc_id)
        except Exception:
            pass
        if fire_event:
            try:
                fire_event("document_created", doc_owner)
            except Exception:
                pass
        return {
            "draft": True,
            "doc_id": doc_id,
            "title": doc_title,
            "language": "email",
            "account": account_name,
            "account_id": account_id,
            "to": to,
            "subject": subject,
        }
    finally:
        db.close()
