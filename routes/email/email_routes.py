"""
email_routes.py

FastAPI route handlers for the email feature. All non-route logic
(IMAP connection helpers, message parsing, account config, the
auto-summarize + scheduled-email pollers, Pydantic models) lives in:

    routes/email_helpers.py   — synchronous helpers + models + constants
    routes/email_pollers.py   — background loops, started by `_start_poller`

Importing from the helpers module brings in everything those route
handlers need. The split is mechanical — no behavior change.
"""

import asyncio
import os
import sqlite3 as _sql3
import time
import email as email_mod
import email.header
import email.utils
import smtplib
import ssl
import json
import re
import html
import imaplib
import io
import tempfile
import zipfile
from urllib.parse import parse_qs, quote, unquote, urlparse
import nh3
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from email.message import EmailMessage
from email import policy as email_policy

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Query, UploadFile, File, BackgroundTasks, HTTPException, Depends, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from src.llm_timeouts import background_llm_timeout, first_candidate_url
from src.constants import DATA_DIR, DEFAULT_IMAP_PORT, DEFAULT_SMTP_PORT
from src import shutdown as _shutdown
from src.path_confinement import confine

from src.llm_core import llm_call_async
from src.email_action_prompts import style_messages, translation_messages
from src.email_reply_stream import email_reply_temperature
from src.email_mime import (
    attachment_content_id as _mime_attachment_content_id,
    attachment_parts as _mime_attachment_parts,
    attachment_payload as _mime_attachment_payload,
    build_outbound as _mime_build_outbound,
    message_id_for as _mime_message_id_for,
    write_attachment,
)
from src import email_imap as _email_imap
from src.fixture_email import one_writer as _one_fixture_writer
from src.mail_workers import CACHE_HOOKS, on_mail_thread, run_mail
from src.email_folder_names import FOLDER_ROLE_CANDIDATES, FOLDER_ROLE_FLAGS
from src.email_limits import (
    SUMMARY_TIMEOUT_SECONDS, style_max_tokens,
    UNSUBSCRIBE_DEFAULT_LIMIT as _UNSUBSCRIBE_DEFAULT_LIMIT,
    UNSUBSCRIBE_MAX_LIMIT as _UNSUBSCRIBE_MAX_LIMIT,
    UNSUBSCRIBE_MAX_SCAN as _UNSUBSCRIBE_MAX_SCAN,
)
from src.upload_limits import read_upload_limited, EMAIL_COMPOSE_UPLOAD_MAX_BYTES

from .email_helpers import (
    _strip_think, _extract_reply, require_owner, require_user,
    require_email_browser_session, require_email_browser_session_owner,
    require_email_read, require_email_draft, require_email_send,
    _assert_owns_account,
    _account_visible_to_owner,
    _confine_compose_upload_path, _compose_upload_attachments, _cleanup_compose_uploads,
    _load_settings, _save_settings, _get_email_config, _find_uid_by_message_id,
    _send_smtp_message, _smtp_security_mode,
    _IMAP_TIMEOUT_SECONDS, _open_imap_connection,
    _OAUTH_TIMEOUT_SECONDS, _DEFAULT_TOKEN_LIFETIME_SECONDS,
    _get_valid_google_token, _xoauth2_raw,
    make_oauth_state, verify_oauth_state,
    EmailNotConfiguredError,
    _imap_session, _imap, _decode_header, _detect_sent_folder, _detect_drafts_folder,
    _extract_attachment_text, _list_attachments_from_msg, _has_visible_attachments, _is_likely_signature_image_attachment,
    _extract_attachment_to_disk, _extract_html, _extract_text,
    _fetch_sender_thread_context, _pre_retrieve_context,
    _build_email_reply_messages, _POOL_HOOKS,
    email_summary_max_tokens, email_reply_max_tokens, email_context_tokens, email_input_chars,
    _CONTEXT_MAX_CHARS_PER_EMAIL, _CONTEXT_MAX_ATTACHMENT_CHARS,
    _friendly_email_auth_error, _email_summary_failure_log_detail,
    _mail_connection_test_error, _mail_private_blocked, _PolicySMTP, _PolicySMTP_SSL,
    _generate_email_summary, EMAIL_SUMMARY_ERROR_CODE, EMAIL_SUMMARY_ERROR_MESSAGE,
    SendEmailRequest, ExtractStyleRequest,
    ATTACHMENTS_DIR, COMPOSE_UPLOADS_DIR, SCHEDULED_DB,
    attachment_extract_dir, _email_cache_owner_clause, email_translation_body_hash,
    email_folder_uidvalidity_changed, email_folder_sync_state_get, email_folder_sync_state_put,
)
from src import email_folder_sync as _folder_sync
from src import email_bodystructure as _bs
from .email_pollers import _start_poller

logger = logging.getLogger(__name__)

ODYSSEUS_MAIL_ORIGIN = "odysseus-ui"
EMAIL_READ_ATTACHMENT_VERSION = 2
_GOOGLE_OAUTH_IMAP_HOST = "imap.gmail.com"
_GOOGLE_OAUTH_SMTP_HOST = "smtp.gmail.com"
_SERVER_OWNED_OAUTH_FIELDS = {
    "oauth_provider",
    "oauth_access_token",
    "oauth_refresh_token",
    "oauth_token_expiry",
}
# Shared with the agent's mail tools and the scheduled-send poller. This side's
# hooks are None until setup_email_routes() has run.
_CACHE_HOOKS = CACHE_HOOKS


# Ports Google OAuth IMAP accepts: implicit TLS or STARTTLS.
_IMAPS_PORT = 993
_IMAP_STARTTLS_PORT = 143
# Gmail server ports filled in after Google OAuth.
_GMAIL_IMAP_PORT = 993
_GMAIL_SMTP_PORT = 587
_MAX_EVENTS_LOGGED = 50
_MAX_EVENTS_PROCESSED = 5
# A sender needs at least this score (and an unsubscribe header) to be listed.
_UNSUBSCRIBE_SCORE_THRESHOLD = 45
# Email index listing and search: default and maximum page sizes.
_DEFAULT_PAGE_LIMIT = 50
_MAX_PAGE_LIMIT = 200
# In-memory cache caps: size that triggers pruning, and entries kept.
_LIST_STALE_CACHE_MAX = 96
_LIST_STALE_CACHE_KEEP = 48
_LIST_CACHE_MAX = 64
_LIST_CACHE_KEEP = 32
_FOLDER_CACHE_MAX = 32
_FOLDER_CACHE_KEEP = 16
_READ_CACHE_KEEP = 128
# Window used for IMAP SINCE/BEFORE when listing by date.
_FALLBACK_SEARCH_DAYS = 30
_MIN_SCAN_WINDOW = 400
_SCAN_WINDOW_MULTIPLIER = 8
# Related-thread attachments: result cap, thread ids checked, UIDs per id.
_RELATED_ATTACHMENTS_LIMIT = 12
_RELATED_THREAD_IDS_CHECKED = 10
_RELATED_UIDS_PER_ID = 3
_SLOW_LIST_LOG_MS = 1500
# Unsubscribe scan (same values as mcp_servers/email_server.py, which runs
# as a separate process).
_UNSUBSCRIBE_FETCH_BATCH = 100
_UNSUBSCRIBE_UID_BATCH = 200
_CONTACTS_PAGE_SIZE = 20
_MIN_SEARCH_CHARS = 2
# Security guard: bytes fetched from IMAP for a preview, independent of the model.
_PREVIEW_BYTES = 384 * 1024
_SLOW_READ_LOG_SECONDS = 2.0
_WARM_FIRST_DELAY_SECONDS = 0.25
_WARM_NEXT_DELAY_SECONDS = 0.35
# Bulk downloads: batch sizes and byte limits (security guards against
# memory and disk exhaustion, independent of the model).
_BULK_ATTACHMENT_BATCH = 20
_BULK_MAX_TOTAL_BYTES = 512 * 1024 * 1024
_BULK_MAX_MESSAGE_BYTES = 64 * 1024 * 1024
_BULK_SPOOL_THRESHOLD_BYTES = 32 * 1024 * 1024
_BULK_MAX_BATCH_BYTES = 10 * 1024 * 1024
_SPOOL_CHUNK_BYTES = 64 * 1024
_CONVERT_TIMEOUT_SECONDS = 60
_CONVERT_ERROR_TAIL_CHARS = 500
_LIST_FOLDERS_TIMEOUT_SECONDS = 8.0
_CONTACT_RESOLVE_SCAN = 200
_CONTACT_RESOLVE_MAX_MATCHES = 10
# Writing-style extraction: minimum body length, minimum samples.
_STYLE_MIN_BODY_CHARS = 20
_STYLE_MIN_SAMPLES = 3
# Attachment text at a 128,000-token window; scales with the summary model's
# window (src/context_share.py).
_ATTACHMENT_TEXT_MAX_CHARS = 6000
# Translation call.
_TRANSLATE_TEMPERATURE = 0.2
# AI reply: replies under 4 words are retried unless the original is 3 words or fewer.
_MIN_REPLY_WORDS = 4
_SHORT_ORIGINAL_MAX_WORDS = 3
_REPLY_CONTEXT_ATTEMPTS = 3
_REPLY_CONTEXT_LIMIT = 3
# Body characters at a 128,000-token window; scaled to the reply model.
_REPLY_BODY_LIMIT = 6000
# Translation input at a 128,000-token window; scaled to the first candidate.
_TRANSLATE_BODY_MAX_CHARS = 16000
# AI reply generation (fast and full) and its retry. Output budgets come from
# the email_reply_max_tokens setting (email_helpers.email_reply_max_tokens).
_FAST_REPLY_TIMEOUT_SECONDS = 120
_FULL_REPLY_TIMEOUT_SECONDS = 180
_RETRY_TEMPERATURE = 0.3
# A fast retry gets a third of the full budget (2048 at the default), never
# less than the first attempt; a full retry gets the full budget.
_FAST_RETRY_SHARE = 3
_FAST_RETRY_TIMEOUT_SECONDS = 90
_FULL_RETRY_TIMEOUT_SECONDS = 120
_MAIL_TEST_TIMEOUT_SECONDS = 10


def _translate_body(body: str, candidates) -> str:
    """Email body for translation: hidden content stripped, sized to the
    first candidate model's context window."""
    from src.email_content_sanitizer import sanitize_text_for_model

    url, model = (candidates[0][0], candidates[0][1]) if candidates else (None, None)
    limit = email_input_chars(_TRANSLATE_BODY_MAX_CHARS, email_context_tokens(url, model))
    return sanitize_text_for_model(body)[:limit]


def _retry_reply_max_tokens(fast_reply: bool) -> int:
    """Output budget for the AI reply retry: never smaller than the first try."""
    full = email_reply_max_tokens()
    if not fast_reply:
        return full
    return max(email_reply_max_tokens(fast=True), full // _FAST_RETRY_SHARE)


def _check_mail_host(host, owner: str, label: str) -> str | None:
    """Reject unsafe or unresolved mail hosts before saving or testing them."""
    from src.url_safety import check_outbound_host
    ok, reason = check_outbound_host(host, block_private=_mail_private_blocked(owner))
    if ok:
        return None
    logger.warning("Rejected %s mail host for owner=%r: %s", label, owner, reason)
    # Resolver and exception details belong in server logs, never the response.
    return f"Rejected {label} host: server address is not allowed or does not resolve"


def _normalized_mail_host(value) -> str:
    """Normalize a mail hostname for exact provider-bound comparisons."""
    return str(value or "").strip().lower().rstrip(".")


def _google_oauth_imap_transport_allowed(port: int, starttls: bool) -> bool:
    return (port == _IMAPS_PORT and not starttls) or (port == _IMAP_STARTTLS_PORT and starttls)


def _google_oauth_smtp_transport_allowed(port: int, security: str) -> bool:
    return (port == 465 and security == "ssl") or (port == 587 and security == "starttls")

def _email_style_key(account_id: str | None) -> str:
    return str(account_id or "").strip()


def _get_email_writing_style_for_account(settings: dict, account_id: str | None, owner: str) -> str:
    from src.document_writing_style import email_style_for_owner
    return email_style_for_owner(settings, _email_style_key(account_id), owner)


def _require_style_write_scope(account_id: str | None, owner: str) -> None:
    from src.document_writing_style import may_use_admin_style, require_email_style_account

    require_email_style_account(account_id, owner)
    if not account_id and not may_use_admin_style(owner):
        raise HTTPException(400, "Select an owned email account to configure its writing style")


def _set_email_writing_style_for_account(settings: dict, style: str, account_id: str | None = None) -> None:
    key = _email_style_key(account_id)
    style = str(style or "")
    if key:
        by_account = settings.get("email_writing_styles_by_account")
        if not isinstance(by_account, dict):
            by_account = {}
        by_account[key] = style
        settings["email_writing_styles_by_account"] = by_account
        return
    settings["email_writing_style"] = style


def _get_email_view_inline_images(settings: dict, account_id: str | None = None) -> bool:
    """Return the mailbox preference for automatically showing embedded images."""
    key = _email_style_key(account_id)
    by_account = settings.get("email_view_inline_images_by_account") or {}
    if key and isinstance(by_account, dict) and key in by_account:
        return bool(by_account[key])
    # Keep a possible legacy/global value useful during the transition. A
    # missing preference deliberately defaults to enabled.
    return bool(settings.get("email_view_inline_images", True))


def _set_email_view_inline_images(settings: dict, enabled: bool, account_id: str | None = None) -> None:
    key = _email_style_key(account_id)
    if key:
        by_account = settings.get("email_view_inline_images_by_account")
        if not isinstance(by_account, dict):
            by_account = {}
        by_account[key] = bool(enabled)
        settings["email_view_inline_images_by_account"] = by_account
    else:
        settings["email_view_inline_images"] = bool(enabled)


_AUTO_REPLY_BOOL_KEYS = {
    "email_auto_reply",
    "email_auto_reply_exclude_automated",
    "email_auto_reply_pause_notifications",
}
_AUTO_REPLY_TEXT_KEYS = {
    "email_auto_reply_start",
    "email_auto_reply_end",
    "email_auto_reply_subject",
    "email_auto_reply_message",
    "email_auto_reply_cooldown",
    "email_auto_reply_scope",
    "email_auto_reply_account_id",
    "email_auto_reply_enabled_at",
}
_AUTO_REPLY_KEYS = _AUTO_REPLY_BOOL_KEYS | _AUTO_REPLY_TEXT_KEYS


def _get_auto_reply_settings_for_account(settings: dict, account_id: str | None = None) -> dict:
    key = _email_style_key(account_id)
    out = {k: settings.get(k) for k in _AUTO_REPLY_KEYS if k in settings}
    by_account = settings.get("email_auto_reply_by_account") or {}
    if key and isinstance(by_account, dict) and isinstance(by_account.get(key), dict):
        out.update({k: v for k, v in by_account[key].items() if k in _AUTO_REPLY_KEYS})
    return out


def _set_auto_reply_settings_for_account(settings: dict, data: dict, account_id: str | None = None) -> tuple[bool, bool]:
    key = _email_style_key(account_id)
    target = _get_auto_reply_settings_for_account(settings, account_id) if key else settings
    prev_auto_reply = bool(target.get("email_auto_reply", False))
    for name in _AUTO_REPLY_BOOL_KEYS:
        if name in data:
            target[name] = bool(data[name])
    for name in _AUTO_REPLY_TEXT_KEYS - {"email_auto_reply_enabled_at"}:
        if name in data:
            target[name] = str(data.get(name) or "").strip()
    if "email_auto_reply" in data:
        next_auto_reply = bool(target.get("email_auto_reply", False))
        if next_auto_reply and (not prev_auto_reply or not str(target.get("email_auto_reply_enabled_at") or "").strip()):
            target["email_auto_reply_enabled_at"] = datetime.utcnow().isoformat()
        elif not next_auto_reply:
            target.pop("email_auto_reply_enabled_at", None)
    if key:
        by_account = settings.get("email_auto_reply_by_account")
        if not isinstance(by_account, dict):
            by_account = {}
        by_account[key] = {k: target.get(k) for k in _AUTO_REPLY_KEYS if k in target}
        by_account[key]["email_auto_reply_account_id"] = key
        by_account[key]["email_auto_reply_scope"] = "account"
        settings["email_auto_reply_by_account"] = by_account
    return prev_auto_reply, bool(target.get("email_auto_reply", False))


def _safe_attachment_zip_name(name: str, fallback: str) -> str:
    """Return a zip entry filename without path traversal or empty names."""
    base = Path(str(name or "")).name.strip() or fallback
    base = re.sub(r"[\x00-\x1f\x7f]+", "_", base)
    base = base.replace("/", "_").replace("\\", "_").strip(". ") or fallback
    return base[:180] or fallback


def _coerce_port(value, default):
    """Coerce a user-supplied port to int.

    Returns ``(port, error)``. A missing or blank value yields ``default``; a
    non-numeric value yields ``(None, message)`` so callers can return a clean
    error instead of letting ``int()`` raise and surface as an HTTP 500.
    """
    if value in (None, ""):
        return default, None
    try:
        return int(value), None
    except (TypeError, ValueError):
        return None, f"Invalid port {value!r}; must be a whole number"


def _lock_email_account_owner_mutation(db, *owners: str) -> None:
    """Delegate account/default serialization to the shared DB primitive."""
    from core.database import lock_email_account_owner_mutations

    lock_email_account_owner_mutations(db, *owners)


def _email_account_owner_scope(query, owner: str):
    """Restrict a query to one normalized EmailAccount owner partition."""
    from core.database import EmailAccount
    from sqlalchemy import or_

    if owner:
        return query.filter(EmailAccount.owner == owner)
    return query.filter(or_(EmailAccount.owner == None, EmailAccount.owner == ""))  # noqa: E711


def _discover_email_account_mutation_scope(account_id: str, owner: str) -> str:
    """Read the initial lock key and fail closed before a mutation session."""
    from core.database import EmailAccount, SessionLocal

    db = SessionLocal()
    try:
        row = db.get(EmailAccount, account_id)
        if row is None or (owner and not _account_visible_to_owner(row, owner)):
            raise HTTPException(404, "Account not found")
        return row.owner or ""
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Account-owner mutation check failed: %s", exc)
        raise HTTPException(503, "Account check failed")
    finally:
        db.close()


def _lock_and_reload_email_account(db, account_id: str, owner: str, scope: str):
    """Lock, reload, and revalidate an account, retrying if its owner moved."""
    from core.database import EmailAccount

    owner_scopes = {scope or ""}
    while True:
        _lock_email_account_owner_mutation(db, *owner_scopes)
        row = db.get(EmailAccount, account_id, populate_existing=True)
        if row is None or (owner and not _account_visible_to_owner(row, owner)):
            raise HTTPException(404, "Account not found")

        current_scope = row.owner or ""
        if current_scope in owner_scopes or db.get_bind().dialect.name == "sqlite":
            return row

        # The account changed owner after discovery but before lock acquisition.
        # Release the partial lock set and reacquire all observed scopes in the
        # shared helper's canonical order, then validate from the database again.
        db.rollback()
        owner_scopes.add(current_scope)


def _email_tag_owner_aliases(account_id: str | None, owner: str = "") -> list[str]:
    # An address is not evidence that an old cache partition belongs to this user.
    if owner:
        return [owner]
    aliases = [""]
    try:
        from core.database import SessionLocal as _SL, EmailAccount as _EA
        db = _SL()
        try:
            resolved_account_id = account_id
            if not resolved_account_id:
                try:
                    cfg = _get_email_config(None, owner=owner)
                    resolved_account_id = cfg.get("account_id") or None
                    aliases.extend([
                        cfg.get("imap_user") or "",
                        cfg.get("smtp_user") or "",
                        cfg.get("from_address") or "",
                    ])
                except Exception as _e:
                    logger.warning("Failed to resolve email account alias", exc_info=_e)
                    resolved_account_id = None
            row = db.get(_EA, resolved_account_id) if resolved_account_id else None
            if row:
                aliases.extend([row.owner or "", row.imap_user or "", row.from_address or ""])
        finally:
            db.close()
    except Exception as _e:
        logger.warning("Failed to load email aliases", exc_info=_e)
    out = []
    for a in aliases:
        a = (a or "").strip()
        if a not in out:
            out.append(a)
    return out or [""]


def _email_tag_owner_clause(account_id: str | None, owner: str = "") -> tuple[str, list[str]]:
    aliases = _email_tag_owner_aliases(account_id, owner)
    placeholders = ",".join("?" * len(aliases))
    # In configured multi-user mode, do not treat legacy owner='' rows as
    # visible to everyone. Single-user/unconfigured mode keeps legacy rows.
    if owner:
        return f"owner IN ({placeholders})", aliases
    return f"(owner IN ({placeholders}) OR owner IS NULL)", aliases


def _email_tag_account_clause(account_id: str | None) -> tuple[str, list[str]]:
    account = (account_id or "").strip()
    if account:
        return "(account_id=? OR account_id='' OR account_id IS NULL)", [account]
    # No explicit account means the caller is using the default/all-account
    # view. Keep the owner clause as the boundary, but do not hide tags that
    # were written under a concrete account id for the same message.
    return "1=1", []


_VISIBLE_EMAIL_TAGS = {"urgent", "reply-soon", "action-needed", "calendar", "bills", "receipt", "travel"}
_DONE_RESPONSE_TAGS = {"urgent", "reply-soon", "action-needed"}


def _sanitize_visible_email_tags(tags, *, is_answered: bool = False) -> list[str]:
    out = []
    for tag in tags if isinstance(tags, list) else []:
        tag = str(tag or "").strip().lower().replace("_", "-")
        if tag == "promo":
            tag = "marketing"
        if tag not in _VISIBLE_EMAIL_TAGS:
            continue
        if is_answered and tag in _DONE_RESPONSE_TAGS:
            continue
        if tag not in out:
            out.append(tag)
    return out


def _hide_unlinked_calendar_tags(emails: list[dict]) -> None:
    for e in emails or []:
        if not isinstance(e.get("tags"), list):
            continue
        if "calendar" in e.get("tags", []) and not e.get("calendar_event_uids"):
            e["tags"] = [t for t in e.get("tags", []) if t != "calendar"]


def _clear_done_response_tags(owner: str, account_id: str | None, folder: str, uid: str) -> None:
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        owner_clause, owner_params = _email_tag_owner_clause(account_id, owner)
        account_clause, account_params = _email_tag_account_clause(account_id)
        rows = conn.execute(
            f"SELECT rowid, tags FROM email_tags WHERE folder=? AND uid=? AND {owner_clause} AND {account_clause}",
            [folder, str(uid), *owner_params, *account_params],
        ).fetchall()
        for rowid, tags_raw in rows:
            try:
                tags = json.loads(tags_raw or "[]")
            except Exception:
                tags = []
            if not isinstance(tags, list):
                tags = []
            kept = [
                t for t in tags
                if str(t).strip().lower().replace("_", "-") not in _DONE_RESPONSE_TAGS
            ]
            if kept != tags:
                conn.execute("UPDATE email_tags SET tags=? WHERE rowid=?", (json.dumps(kept), rowid))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.debug(f"clear done response tags skipped: {e}")


def _record_email_received_events(owner: str, account_id: str | None, folder: str, emails: list[dict]):
    """Baseline inbox messages, then fire `email_received` for new arrivals."""
    # AUTH_ENABLED=false single-user deployments intentionally have no owner;
    # the concrete mailbox account still provides the required scope.
    if not account_id or (folder or "INBOX").upper() != "INBOX" or not emails:
        return
    try:
        from src.event_bus import fire_event
        account_key = (account_id or "default").strip() or "default"
        now = datetime.utcnow().isoformat() + "Z"
        keys = []
        for e in emails:
            key = (e.get("message_id") or e.get("uid") or "").strip()
            if key and key not in keys:
                keys.append(key)
        if not keys:
            return

        conn = _sql3.connect(SCHEDULED_DB)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS email_event_seen ("
                "owner TEXT NOT NULL, account_key TEXT NOT NULL, folder TEXT NOT NULL, "
                "message_key TEXT NOT NULL, first_seen_at TEXT NOT NULL, "
                "PRIMARY KEY (owner, account_key, folder, message_key))"
            )
            count = conn.execute(
                "SELECT COUNT(*) FROM email_event_seen WHERE owner=? AND account_key=? AND folder=?",
                (owner, account_key, folder),
            ).fetchone()[0]
            existing = set()
            if count:
                placeholders = ",".join("?" * len(keys))
                rows = conn.execute(
                    f"SELECT message_key FROM email_event_seen "
                    f"WHERE owner=? AND account_key=? AND folder=? AND message_key IN ({placeholders})",
                    (owner, account_key, folder, *keys),
                ).fetchall()
                existing = {r[0] for r in rows}
            new_keys = [k for k in keys if k not in existing]
            conn.executemany(
                "INSERT OR IGNORE INTO email_event_seen "
                "(owner, account_key, folder, message_key, first_seen_at) VALUES (?, ?, ?, ?, ?)",
                [(owner, account_key, folder, k, now) for k in keys],
            )
            conn.commit()
        finally:
            conn.close()

        if count and new_keys:
            for _ in new_keys[:50]:
                fire_event("email_received", owner)
            logger.info("Fired email_received for %d new message(s)", min(len(new_keys), _MAX_EVENTS_LOGGED))
            try:
                loop = asyncio.get_running_loop()

                async def _run_away_reply_check():
                    try:
                        from .email_pollers import _auto_summarize_pass
                        result = await _auto_summarize_pass(
                            days_back=1,
                            account_id=account_id,
                            max_process=min(max(len(new_keys), 1), _MAX_EVENTS_PROCESSED),
                            away_only=True,
                            owner=owner,
                        )
                        logger.info("Auto away-reply pass after email_received account=%s: %s", account_id, result)
                    except Exception:
                        logger.warning("Auto away-reply pass after email_received failed", exc_info=True)

                loop.create_task(_run_away_reply_check())
            except RuntimeError:
                logger.debug("No running event loop for immediate away-reply check")
    except Exception:
        logger.debug("email_received event detection skipped", exc_info=True)


def _list_imap_folders(conn) -> tuple[list, list[str]]:
    """``([(flags, name)], [name])`` from LIST; empty when LIST fails."""
    try:
        folders = conn.folders()
    except Exception:
        return [], []
    return folders, [name for _flags, name in folders if name]


def _resolve_mail_folder(conn, preferred: str, role: str = "") -> str:
    """Resolve provider-specific names such as Gmail's [Gmail]/Bin/Spam."""
    folders, names = _list_imap_folders(conn)
    if preferred and preferred in names:
        return preferred
    role_flags = FOLDER_ROLE_FLAGS.get(role, ())
    for flags, name in folders:
        flag_text = " ".join(flags)
        if name and any(flag in flag_text for flag in role_flags):
            return name
    candidates = FOLDER_ROLE_CANDIDATES.get(role, ())
    lower_map = {n.lower(): n for n in names}
    for candidate in candidates:
        found = lower_map.get(candidate.lower())
        if found:
            return found
    return preferred


def _mail_folder_role_hint(name: str) -> str:
    lower = (name or "").strip().lower()
    if lower in {"archive", "archives", "all mail", "archive / all mail"}:
        return "archive"
    if lower in {"sent", "sent mail", "sent items", "outbox"}:
        return "sent"
    if lower in {"draft", "drafts"}:
        return "drafts"
    if lower in {"starred", "favorites", "flagged"}:
        return "starred"
    if lower in {"junk", "spam", "junk email", "junk e-mail", "bulk mail"}:
        return "junk"
    if lower in {"trash", "bin", "deleted", "deleted items", "deleted messages"}:
        return "trash"
    return ""


_PROVIDER_FOLDER_PREFIXES = ("[gmail]/", "[google mail]/", "inbox.", "inbox/")


def _folder_role_from_name(name: str) -> str:
    """The Trash/Junk/Archive role a move destination names, or "".

    Only a whole conventional name counts, optionally under a provider prefix
    (``[Gmail]/Bin``, ``INBOX.Trash``). A substring test sent mail for a
    missing "Cabinet" or "Robin" to Trash (#80)."""
    lower = (name or "").strip().lower()
    for prefix in _PROVIDER_FOLDER_PREFIXES:
        if lower.startswith(prefix):
            lower = lower[len(prefix):]
            break
    role = _mail_folder_role_hint(lower)
    return role if role in {"trash", "junk", "archive"} else ""


class _MessageMissing(LookupError):
    """``UID FETCH`` succeeded but the message was not in the answer (the
    UID does not exist in the selected folder). Route handlers treat it like
    any other failed mail operation, as they did before the IMAPClient
    migration."""


def _uid_key(uid) -> str:
    """A UID as the text the routes use (``b"12"`` / ``12`` → ``"12"``)."""
    return uid.decode(errors="ignore") if isinstance(uid, (bytes, bytearray)) else str(uid)


def _search_uids(conn, criteria) -> list[str] | None:
    """``UID SEARCH`` on an ImapSession; UIDs as text in server order, or
    None when the server refuses the search."""
    found = conn.try_search(criteria)
    return None if found is None else [str(uid) for uid in found]


def _search_uids_from(conn, criteria: str, from_addr: str | None) -> list[str] | None:
    """``UID SEARCH`` for ``criteria`` (may be empty), narrowed to a sender
    when ``from_addr`` is given. A non-ASCII sender goes out as a UTF-8
    literal, which a plain criteria string cannot carry (#85)."""
    if not from_addr:
        return _search_uids(conn, f"({criteria})" if criteria else "ALL")

    def _ascii_criteria(terms: list[str]) -> str:
        senders = " ".join(f"FROM {_imap_search_quote(term)}" for term in terms)
        return f"({criteria} {senders})" if criteria else f"({senders})"

    if from_addr.isascii():
        return _search_uids(conn, _ascii_criteria([from_addr]))
    found = conn.search_terms(
        [from_addr],
        keys=("FROM",),
        ascii_criteria=_ascii_criteria,
        extra_criteria=(criteria,) if criteria else (),
    )
    return None if found is None else [str(uid) for uid in found]


def _fetch_uids(conn, uids, items) -> dict[str, dict] | None:
    """``UID FETCH`` on an ImapSession: ``{uid_text: {item: value}}`` in the
    server's response order, or None when the server refuses the fetch."""
    found = conn.try_fetch(uids, list(items))
    return None if found is None else {str(uid): data for uid, data in found.items()}


def _fetch_item(data: dict | None, *keys: bytes):
    """The first of ``keys`` present in one message's fetch data."""
    for key in keys:
        if data and key in data:
            return data[key]
    return None


def _fetch_flags_text(data: dict | None) -> str:
    """FLAGS as the space-separated text the index and list rows store."""
    flags = _fetch_item(data, b"FLAGS") or ()
    return " ".join(f.decode(errors="replace") if isinstance(f, bytes) else str(f) for f in flags)


def _fetch_message_bytes(conn, uid, item: str = "RFC822") -> bytes | None:
    """Fetch one whole message. None when the server refuses the fetch;
    raises _MessageMissing when the UID is not in the folder."""
    found = _fetch_uids(conn, [uid], [item])
    if found is None:
        return None
    raw = _fetch_item(found.get(_uid_key(uid)), b"RFC822", b"BODY[]")
    if not isinstance(raw, bytes):
        raise _MessageMissing(f"Email UID {uid} not in folder")
    return raw


def _structure_tree(conn, uid, bodystructure=None, known_headers: dict | None = None):
    """The bound part tree of one message (src/email_bodystructure.py):
    ``BODYSTRUCTURE`` (unless given), then every part's MIME header in one
    ``UID FETCH``. Raises ``Unsupported`` when it cannot be mapped or a fetch
    is refused."""
    if bodystructure is None:
        found = conn.try_fetch([uid], ["BODYSTRUCTURE"])
        bodystructure = _fetch_item((found or {}).get(_email_imap._uid_int(uid)), b"BODYSTRUCTURE")
        if bodystructure is None:
            raise _bs.Unsupported("no BODYSTRUCTURE")
    root = _bs.parse_structure(bodystructure)
    headers = {k.upper(): v for k, v in (known_headers or {}).items()}
    missing = {ref: None for ref in dict.fromkeys(_bs.header_refs(root)) if ref.upper() not in headers}
    if missing:
        fetched = conn.fetch_sections(uid, missing)
        if fetched is None:
            raise _bs.Unsupported("MIME header fetch refused")
        headers.update(fetched)
    _bs.bind_headers(root, headers)
    return root


def _pruned_attachment_message(conn, uid, *, index: int | None = None, content_id: str | None = None) -> bytes | None:
    """The message with real headers and boundaries but only the content of
    the wanted attachment (by ``attachment_parts`` index, or the first one
    with ``content_id``), so attachment routes do not download the rest.
    Raises ``Unsupported`` when the caller must fetch the whole message."""
    root = _structure_tree(conn, uid)
    nodes = _bs.attachment_nodes(root)
    if index is not None:
        wanted = [nodes[index]] if isinstance(index, int) and 0 <= index < len(nodes) else []
    else:
        wanted = [n for n in nodes if _mime_attachment_content_id(n.parsed) == content_id][:1]
    bodies: dict = {}
    if wanted:
        fetched = conn.fetch_sections(uid, {n.section: None for n in wanted})
        if fetched is None or any(n.section.upper() not in fetched for n in wanted):
            raise _bs.Unsupported("attachment section fetch failed")
        bodies = {n.section: fetched[n.section.upper()] for n in wanted}
    return _bs.assemble(root, bodies)


def _message_for_attachment(conn, uid, *, index: int | None = None, content_id: str | None = None):
    """Parsed message for an attachment route. Fetches only the wanted part
    when the structure maps (attachment indexes are those of
    ``src.email_mime.attachment_parts``), else the whole message as before.
    None when the whole-message fetch is refused."""
    try:
        return email_mod.message_from_bytes(
            _pruned_attachment_message(conn, uid, index=index, content_id=content_id)
        )
    except (imaplib.IMAP4.abort, OSError):
        raise
    except Exception as exc:  # Unsupported, a refused fetch, an odd server reply
        logger.debug("attachment part fetch falls back to the whole message: %s", exc)
    raw = _fetch_message_bytes(conn, uid)
    return None if raw is None else email_mod.message_from_bytes(raw)


def _reader_message_from_structure(conn, uid, bodystructure, header: bytes) -> tuple[bytes, bool]:
    """Raw bytes for the reader holding every part the body is extracted
    from (and nothing else), within the security size guard; and whether a
    part had to be cut. Raises ``Unsupported`` to keep the preview."""
    root = _structure_tree(conn, uid, bodystructure, {"HEADER": header})
    plan, cut = _bs.body_fetch_plan(_bs.display_nodes(root))
    bodies: dict = {}
    if plan:
        fetched = conn.fetch_sections(uid, plan)
        if fetched is None:
            raise _bs.Unsupported("body section fetch refused")
        for section, limit in plan.items():
            data = fetched.get(section.upper())
            if data is None:
                raise _bs.Unsupported(f"section {section} missing")
            bodies[section] = _bs.trim_partial(data) if limit is not None else data
    return _bs.assemble(root, bodies), cut


def _uid_exists(conn, uid: str, *, strict: bool = False) -> bool:
    try:
        key = _uid_key(uid)
        found = conn.existing_uids([uid])
        if found and key.isdigit() and int(key) in found:
            return True
        # A few IMAP servers do not return UID metadata for a FETCH probe,
        # while their UID SEARCH implementation is reliable.
        matches = _search_uids(conn, f"UID {uid}")
        if strict and matches is None:
            raise RuntimeError("Email UID lookup failed")
        return matches is not None and _uid_key(uid) in matches
    except Exception:
        if strict:
            raise
        return False


def _uid_has_deleted_flag(conn, uid: str) -> bool:
    r"""Return True if message already carries \Deleted flag."""
    try:
        found = _fetch_uids(conn, [uid], ["FLAGS"])
        for data in (found or {}).values():
            if "\\Deleted" in _fetch_flags_text(data).split():
                return True
    except Exception:
        pass
    return False


def _resolve_current_email_uid(conn, uid: str, message_id: str | None = None) -> str:
    """Resolve a stale cached UID by the message's stable RFC Message-ID."""
    uid = str(uid or "").strip()
    if uid and _uid_exists(conn, uid, strict=True):
        return uid
    message_id = str(message_id or "").strip()
    if not message_id:
        return ""
    try:
        matches = _search_uids(conn, f"(HEADER Message-ID {_imap_search_quote(message_id)})")
        if matches is None:
            raise RuntimeError("Email Message-ID lookup failed")
        if matches:
            return matches[-1]
    except Exception:
        logger.debug("Could not resolve stale email UID by Message-ID", exc_info=True)
        raise
    return ""


def _imap_search_quote(value: str) -> str:
    return '"' + str(value or "").replace("\\", "\\\\").replace('"', '\\"') + '"'


def _message_id_chain(*values: str) -> list[str]:
    seen = set()
    out = []
    for value in values:
        for mid in re.findall(r"<[^>]+>", value or ""):
            if mid not in seen:
                seen.add(mid)
                out.append(mid)
    return out


def _parse_list_unsubscribe_header(value: str | None) -> list[dict]:
    """Parse RFC List-Unsubscribe entries into safe reviewable actions.

    We return mailto/http entries but only the mailto kind is executable by the
    first-pass Odysseus flow. HTTP unsubscribe links are useful evidence but
    often contain tracking tokens and should be opened manually unless/until we
    add a browser-confirmed flow.
    """
    raw = str(value or "").strip()
    if not raw:
        return []
    pieces = re.findall(r"<([^>]+)>", raw)
    if not pieces:
        pieces = [p.strip() for p in raw.split(",") if p.strip()]
    out: list[dict] = []
    seen = set()
    for piece in pieces:
        target = piece.strip().strip("<>").strip()
        if not target:
            continue
        parsed = urlparse(target)
        scheme = parsed.scheme.lower()
        key = target.lower()
        if key in seen:
            continue
        seen.add(key)
        if scheme == "mailto":
            addr = unquote(parsed.path or "").strip()
            if not addr or "\r" in addr or "\n" in addr:
                continue
            query = parse_qs(parsed.query or "", keep_blank_values=True)
            subject = unquote((query.get("subject") or ["unsubscribe"])[0] or "unsubscribe")
            body = unquote((query.get("body") or ["unsubscribe"])[0] or "unsubscribe")
            subject = re.sub(r"[\r\n]+", " ", subject).strip() or "unsubscribe"
            body = re.sub(r"[\r\n]+", "\n", body).strip() or "unsubscribe"
            out.append({
                "kind": "mailto",
                "target": addr,
                "subject": subject[:200],
                "body": body[:1000],
                "executable": True,
            })
        elif scheme in {"http", "https"}:
            out.append({
                "kind": "url",
                "target": target,
                "executable": False,
            })
    return out


def _email_unsubscribe_candidate_from_msg(msg, uid: str, folder: str, *, spam_cached: dict | None = None) -> dict | None:
    sender = _decode_header(msg.get("From", ""))
    sender_name, sender_addr = email.utils.parseaddr(sender)
    subject = _decode_header(msg.get("Subject", "(no subject)"))
    list_id = _decode_header(msg.get("List-Id", ""))
    precedence = (msg.get("Precedence") or "").strip().lower()
    auto_submitted = (msg.get("Auto-Submitted") or "").strip().lower()
    methods = _parse_list_unsubscribe_header(msg.get("List-Unsubscribe"))
    has_unsub = bool(methods)
    reasons: list[str] = []
    score = 0
    if has_unsub:
        score += 45
        reasons.append("has unsubscribe header")
    if list_id:
        score += 20
        reasons.append("mailing-list header")
    if precedence in {"bulk", "junk", "list"}:
        score += 20
        reasons.append(f"precedence={precedence}")
    if auto_submitted and auto_submitted != "no":
        score += 10
        reasons.append(f"auto-submitted={auto_submitted}")
    if spam_cached and spam_cached.get("spam"):
        score += 35
        if spam_cached.get("reason"):
            reasons.append(str(spam_cached.get("reason")))
        else:
            reasons.append("previously classified as spam")
    subj_l = (subject or "").lower()
    if re.search(r"\b(unsubscribe|newsletter|sale|discount|offer|promo|limited time)\b", subj_l):
        score += 10
        reasons.append("promotional subject")
    executable = [m for m in methods if m.get("executable")]
    if score < _UNSUBSCRIBE_SCORE_THRESHOLD or not has_unsub:
        return None
    return {
        "uid": str(uid),
        "folder": folder,
        "message_id": (msg.get("Message-ID") or "").strip(),
        "subject": subject,
        "from_name": sender_name or sender_addr,
        "from_address": sender_addr,
        "list_id": list_id,
        "score": min(score, 100),
        "reasons": reasons[:5],
        "methods": methods,
        "can_execute": bool(executable),
        "recommended_method": executable[0] if executable else (methods[0] if methods else None),
        "spam_reason": (spam_cached or {}).get("reason") or "",
    }


def _unsubscribe_candidate_dedupe_key(candidate: dict) -> tuple[str, str, str]:
    list_id = str(candidate.get("list_id") or "").strip().lower()
    method = candidate.get("recommended_method") or {}
    method_kind = str(method.get("kind") or "").strip().lower()
    method_target = str(method.get("target") or "").strip().lower()
    sender = str(candidate.get("from_address") or "").strip().lower()
    # A sender address is the actionable identity here. Newsletter links are
    # often tokenized per message, so list/url keys would show the same sender
    # repeatedly and cause repeated unsubscribe attempts.
    if sender:
        return ("sender", sender, "")
    if list_id:
        return ("list", list_id, method_target)
    if method_target:
        return ("method", method_kind, method_target)
    return ("sender", "", str(candidate.get("subject") or "").strip().lower())


def _dedupe_unsubscribe_candidates(candidates: list[dict]) -> list[dict]:
    deduped: dict[tuple[str, str, str], dict] = {}
    for candidate in candidates or []:
        key = _unsubscribe_candidate_dedupe_key(candidate)
        existing = deduped.get(key)
        if not existing:
            copy = dict(candidate)
            copy["duplicate_count"] = 1
            copy["duplicate_uids"] = [str(candidate.get("uid") or "")]
            deduped[key] = copy
            continue
        existing["duplicate_count"] = int(existing.get("duplicate_count") or 1) + 1
        uid = str(candidate.get("uid") or "")
        if uid:
            existing.setdefault("duplicate_uids", []).append(uid)
        if int(candidate.get("score") or 0) > int(existing.get("score") or 0):
            keep_count = existing.get("duplicate_count")
            keep_uids = existing.get("duplicate_uids")
            replacement = dict(candidate)
            replacement["duplicate_count"] = keep_count
            replacement["duplicate_uids"] = keep_uids
            deduped[key] = replacement
    return list(deduped.values())


def _account_cache_key(account_id: str | None, owner: str = "") -> str:
    return (account_id or "default").strip() or f"default:{owner or ''}"


def _parse_email_list_record(uid, data: dict | None) -> dict | None:
    """A list/index row from one message's ``UID FETCH (UID FLAGS
    RFC822.HEADER RFC822.SIZE)`` data (IMAPClient's parsed form, which keeps
    FLAGS wherever the server put it relative to the header literal)."""
    try:
        uid_num = _uid_key(uid) if uid is not None else ""
        raw_header = _fetch_item(data, b"RFC822.HEADER", b"BODY[HEADER]")
        if not uid_num or not raw_header:
            return None
        flags = _fetch_flags_text(data)
        size_value = _fetch_item(data, b"RFC822.SIZE")
        size = int(size_value) if isinstance(size_value, int) else 0
        msg = email_mod.message_from_bytes(raw_header)
        subject = _decode_header(msg.get("Subject", "(no subject)"))
        sender = _decode_header(msg.get("From", "unknown"))
        date_str = msg.get("Date", "")
        message_id = (msg.get("Message-ID", "") or "").strip()
        sender_name, sender_addr = email.utils.parseaddr(sender)
        to_str = _decode_header(msg.get("To", ""))
        cc_str = _decode_header(msg.get("Cc", ""))
        parsed_date = email.utils.parsedate_to_datetime(date_str) if date_str else None
        if parsed_date and parsed_date.tzinfo is None:
            from datetime import timezone as _tz
            parsed_date = parsed_date.replace(tzinfo=_tz.utc)
        iso_date = parsed_date.isoformat() if parsed_date else ""
        date_epoch = parsed_date.timestamp() if parsed_date else 0.0
        ct = msg.get("Content-Type", "")
        # multipart/related usually means HTML + inline signature/logo assets,
        # not a user attachment. Real file attachments conventionally use a
        # multipart/mixed top-level container. A later MIME metadata fetch
        # replaces this conservative header-only estimate with an exact value.
        has_attachments = "multipart/mixed" in ct.lower()
        return {
            "uid": uid_num,
            "message_id": message_id,
            "subject": subject,
            "from_name": sender_name or sender_addr,
            "from_address": sender_addr,
            "to": to_str,
            "cc": cc_str,
            "date": iso_date,
            "date_display": date_str,
            "date_epoch": date_epoch,
            "size": size,
            "is_read": "\\Seen" in flags,
            "is_answered": "\\Answered" in flags,
            "is_flagged": "\\Flagged" in flags,
            "flags": flags,
            "has_attachments": has_attachments,
            # Threading input for _email_index_upsert; popped before the
            # list response by _email_attach_thread_fields.
            "in_reply_to": str(msg.get("In-Reply-To", "") or ""),
            "references": str(msg.get("References", "") or ""),
        }
    except Exception as e:
        logger.warning(f"Error parsing email index entry: {e}")
        return None


def _email_thread_payload(owner: str, account_key: str, thread_id: str, message_id: str, limit: int) -> dict:
    from src import email_threading as _et
    rows: list = []
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            if not thread_id:
                thread_id = _et.thread_id_for(conn, owner or "", account_key, message_id) or ""
            if thread_id:
                rows = _et.thread_member_rows(conn, owner or "", account_key, thread_id, limit)
        finally:
            conn.close()
    except Exception:
        logger.debug("email thread read skipped", exc_info=True)
    emails = []
    for (uid, mid, subject, from_name, from_address, to_text, cc_text, date_iso, date_display,
         date_epoch, size, flags, has_attachments, folder, in_reply_to) in rows:
        flags = flags or ""
        emails.append({
            "uid": str(uid),
            "message_id": (mid or "").strip(),
            "in_reply_to": in_reply_to or "",
            "subject": subject or "(no subject)",
            "from_name": from_name or from_address or "",
            "from_address": from_address or "",
            "to": to_text or "",
            "cc": cc_text or "",
            "date": date_iso or "",
            "date_display": date_display or "",
            "date_epoch": float(date_epoch or 0),
            "size": int(size or 0),
            "is_read": "\\Seen" in flags,
            "is_answered": "\\Answered" in flags,
            "is_flagged": "\\Flagged" in flags,
            "flags": flags,
            "has_attachments": bool(has_attachments),
            "folder": folder,
            "thread_id": thread_id,
        })
    return {"thread_id": thread_id or None, "emails": emails, "total": len(emails)}


def _email_thread_context_members(owner: str, account_id: str | None, message_id: str, limit: int) -> list[tuple[str, str]]:
    """(folder, uid) of the other messages in ``message_id``'s thread, newest
    first, one per Message-ID, for the AI reply context."""
    mid = (message_id or "").strip()
    if not mid or limit <= 0:
        return []
    payload = _email_thread_payload(owner, _account_cache_key(account_id, owner), "", mid, _MAX_PAGE_LIMIT)
    out: list[tuple[str, str]] = []
    seen = {mid}
    for e in reversed(payload.get("emails") or []):
        key = e.get("message_id") or f"{e.get('folder')}/{e.get('uid')}"
        if key in seen:
            continue
        seen.add(key)
        out.append((e["folder"], e["uid"]))
        if len(out) >= limit:
            break
    return out


def _drop_unthreaded_index_rows(owner: str, account_id: str | None, rows: list) -> list:
    """Leave out cached rows (``row[1]`` = Message-ID) that were indexed before
    threading existed, so the caller refetches their headers once and links
    them. Keeps every row if the thread table cannot be read."""
    mids = [str(r[1] or "").strip() for r in rows if str(r[1] or "").strip()]
    if not mids:
        return rows
    from src import email_threading as _et
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            known = _et.linked_message_ids(conn, owner or "", _account_cache_key(account_id, owner), mids)
        finally:
            conn.close()
    except Exception:
        logger.debug("email thread backfill check skipped", exc_info=True)
        return rows
    return [r for r in rows if not str(r[1] or "").strip() or str(r[1]).strip() in known]


def _email_index_rows(owner: str, account_id: str | None, folder: str, uids: list[str]) -> dict[str, dict]:
    if not uids:
        return {}
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            placeholders = ",".join("?" * len(uids))
            rows = conn.execute(
                f"""
                SELECT uid, message_id, subject, from_name, from_address, to_text, cc_text,
                       date_iso, date_display, date_epoch, size, flags, has_attachments
                FROM email_message_index
                WHERE owner=? AND account_key=? AND folder=? AND uid IN ({placeholders})
                """,
                [owner or "", _account_cache_key(account_id, owner), folder, *uids],
            ).fetchall()
        finally:
            conn.close()
    except Exception as e:
        logger.debug(f"email index read skipped: {e}")
        return {}
    rows = _drop_unthreaded_index_rows(owner, account_id, rows)
    out: dict[str, dict] = {}
    for row in rows:
        uid, message_id, subject, from_name, from_address, to_text, cc_text, date_iso, date_display, date_epoch, size, flags, has_attachments = row
        flags = flags or ""
        out[str(uid)] = {
            "uid": str(uid),
            "message_id": (message_id or "").strip(),
            "subject": subject or "(no subject)",
            "from_name": from_name or from_address or "",
            "from_address": from_address or "",
            "to": to_text or "",
            "cc": cc_text or "",
            "date": date_iso or "",
            "date_display": date_display or "",
            "date_epoch": float(date_epoch or 0),
            "size": int(size or 0),
            "is_read": "\\Seen" in flags,
            "is_answered": "\\Answered" in flags,
            "is_flagged": "\\Flagged" in flags,
            "flags": flags,
            "has_attachments": bool(has_attachments),
        }
    return out


def _email_index_list(owner: str, account_id: str | None, folder: str, filter_: str, limit: int, offset: int, has_attachments: bool = False) -> tuple[list[dict], int, str | None]:
    """Return a newest-first page from the durable local email index.

    This is intentionally a paint-fast cache path for the UI, not the source of
    truth. The normal IMAP list still runs after this in the browser to refresh
    flags/new mail.
    """
    limit = max(1, min(int(limit or _DEFAULT_PAGE_LIMIT), _MAX_PAGE_LIMIT))
    offset = max(0, int(offset or 0))
    account_key = _account_cache_key(account_id, owner)
    clauses = ["owner=?", "account_key=?", "folder=?"]
    params: list = [owner or "", account_key, folder]
    if filter_ == "unread":
        clauses.append("(flags IS NULL OR instr(flags, '\\Seen') = 0)")
    elif filter_ in {"unanswered", "undone"}:
        clauses.append("(flags IS NULL OR instr(flags, '\\Answered') = 0)")
    elif filter_ == "favorites":
        clauses.append("instr(COALESCE(flags, ''), '\\Flagged') > 0")
    elif filter_ not in {"all", "", None}:
        return [], 0, None
    if has_attachments:
        clauses.append("has_attachments=1")
    where = " AND ".join(clauses)
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            total_row = conn.execute(
                f"SELECT COUNT(*), MAX(updated_at) FROM email_message_index WHERE {where}",
                params,
            ).fetchone()
            total = int((total_row or [0])[0] or 0)
            if not total:
                return [], 0, (total_row or [None, None])[1]
            rows = conn.execute(
                f"""
                SELECT uid, message_id, subject, from_name, from_address, to_text, cc_text,
                       date_iso, date_display, date_epoch, size, flags, has_attachments
                FROM email_message_index
                WHERE {where}
                ORDER BY date_epoch DESC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        logger.debug("email index list skipped", exc_info=True)
        return [], 0, None

    emails: list[dict] = []
    for row in rows:
        uid, message_id, subject, from_name, from_address, to_text, cc_text, date_iso, date_display, date_epoch, size, flags, has_attachments_raw = row
        flags = flags or ""
        emails.append({
            "uid": str(uid),
            "message_id": (message_id or "").strip(),
            "subject": subject or "(no subject)",
            "from_name": from_name or from_address or "",
            "from_address": from_address or "",
            "to": to_text or "",
            "cc": cc_text or "",
            "date": date_iso or "",
            "date_display": date_display or "",
            "date_epoch": float(date_epoch or 0),
            "size": int(size or 0),
            "is_read": "\\Seen" in flags,
            "is_answered": "\\Answered" in flags,
            "is_flagged": "\\Flagged" in flags,
            "flags": flags,
            "has_attachments": bool(has_attachments_raw),
            "folder": folder,
        })
    _email_attach_thread_fields(owner, account_id, emails)
    return emails, total, (total_row or [None, None])[1]


def _email_index_search(owner: str, account_id: str | None, folder: str, query: str, limit: int, global_search: bool = True) -> tuple[list[dict], int, str | None]:
    q = (query or "").strip()
    if not q:
        return [], 0, None
    limit = max(1, min(int(limit or _DEFAULT_PAGE_LIMIT), _MAX_PAGE_LIMIT))
    account_key = _account_cache_key(account_id, owner)
    folder_clause = ""
    params: list = [owner or "", account_key]
    # Searching from INBOX should feel global for Gmail-style accounts,
    # because users expect archived/labelled mail to show up too. The
    # local index only contains folders that have been warmed/listed, so
    # this remains a best-effort fast path; IMAP is still the fallback.
    if not global_search or (folder or "").upper() != "INBOX":
        folder_clause = "AND folder=?"
        params.append(folder)
    terms = _email_search_terms(q)
    if not terms:
        return [], 0, None
    term_clause = " AND ".join([
        """(
                    subject LIKE ? ESCAPE '\\' OR
                    from_name LIKE ? ESCAPE '\\' OR
                    from_address LIKE ? ESCAPE '\\' OR
                    to_text LIKE ? ESCAPE '\\' OR
                    cc_text LIKE ? ESCAPE '\\' OR
                    attachment_names LIKE ? ESCAPE '\\'
                  )"""
        for _ in terms
    ])
    for term in terms:
        like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        params.extend([like, like, like, like, like, like])
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            total_row = conn.execute(
                f"""
                SELECT COUNT(*), MAX(updated_at)
                FROM email_message_index
                WHERE owner=? AND account_key=? {folder_clause}
                  AND {term_clause}
                """,
                params,
            ).fetchone()
            total = int((total_row or [0])[0] or 0)
            if not total:
                return [], 0, (total_row or [None, None])[1]
            rows = conn.execute(
                f"""
                SELECT uid, message_id, subject, from_name, from_address, to_text, cc_text,
                       date_iso, date_display, date_epoch, size, flags, has_attachments,
                       folder
                FROM email_message_index
                WHERE owner=? AND account_key=? {folder_clause}
                  AND {term_clause}
                ORDER BY date_epoch DESC
                LIMIT ?
                """,
                [*params, limit],
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        logger.debug("email index search skipped", exc_info=True)
        return [], 0, None

    emails: list[dict] = []
    for row in rows:
        uid, message_id, subject, from_name, from_address, to_text, cc_text, date_iso, date_display, date_epoch, size, flags, has_attachments, row_folder = row
        flags = flags or ""
        emails.append({
            "uid": str(uid),
            "message_id": (message_id or "").strip(),
            "subject": subject or "(no subject)",
            "from_name": from_name or from_address or "",
            "from_address": from_address or "",
            "to": to_text or "",
            "cc": cc_text or "",
            "date": date_iso or "",
            "date_display": date_display or "",
            "date_epoch": float(date_epoch or 0),
            "size": int(size or 0),
            "is_read": "\\Seen" in flags,
            "is_answered": "\\Answered" in flags,
            "is_flagged": "\\Flagged" in flags,
            "flags": flags,
            "has_attachments": bool(has_attachments),
            "folder": row_folder or folder,
        })
    _email_attach_thread_fields(owner, account_id, emails)
    return emails, total, (total_row or [None, None])[1]


def _email_search_terms(query: str) -> list[str]:
    q = (query or "").strip()
    if not q:
        return []
    # Preserve quoted phrases, then split the rest. This makes:
    #   honda insurance -> honda AND insurance
    #   "Yoko Honda" insurance -> "Yoko Honda" AND insurance
    # The cap avoids creating huge IMAP expressions from pasted paragraphs.
    parts = []
    consumed = []
    for m in re.finditer(r'"([^"]{1,120})"', q):
        phrase = m.group(1).strip()
        if phrase:
            parts.append(phrase)
        consumed.append((m.start(), m.end()))
    remainder = q
    for start, end in reversed(consumed):
        remainder = remainder[:start] + " " + remainder[end:]
    parts.extend(re.findall(r"[^\s,;]+", remainder))
    out = []
    seen = set()
    for p in parts:
        p = p.strip().strip('"').strip()
        if len(p) < 2:
            continue
        key = p.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
        if len(out) >= 6:
            break
    return out


def _imap_or_many(keys: list[str]) -> str:
    if not keys:
        return "ALL"
    expr = keys[0]
    for key in keys[1:]:
        expr = f"OR ({expr}) ({key})"
    return expr


# Search both sides of the conversation, plus subject and body. The older
# route only searched FROM/SUBJECT/TEXT, so recipient searches and many
# sent-message searches felt broken. Some providers do not include MIME part
# headers in TEXT searches. Explicitly search both standard filename-bearing
# MIME headers so attachment-name lookup works even when the body does not
# mention it.
_EMAIL_IMAP_SEARCH_KEYS = (
    "FROM", "TO", "CC", "SUBJECT", "TEXT",
    "HEADER Content-Disposition", "HEADER Content-Type",
)


def _email_imap_criteria_for_terms(terms: list[str]) -> str:
    if not terms:
        return "ALL"
    term_exprs = []
    for term in terms:
        q = _imap_search_quote(term)
        term_exprs.append(f"({_imap_or_many([f'{key} {q}' for key in _EMAIL_IMAP_SEARCH_KEYS])})")
    return "(" + " ".join(term_exprs) + ")"


def _email_imap_search_criteria(query: str) -> str:
    return _email_imap_criteria_for_terms(_email_search_terms(query))


def _email_imap_search(conn, query: str) -> list[str] | None:
    """UID SEARCH for the reader's search box on an ImapSession; UIDs as text,
    or None when the server refuses the search. Non-ASCII terms are sent as
    UTF-8 literals (Gmail: one X-GM-RAW search); ASCII queries are unchanged."""
    terms = _email_search_terms(query)
    if not terms:
        return _search_uids(conn, "ALL")
    found = conn.search_terms(
        terms,
        keys=_EMAIL_IMAP_SEARCH_KEYS,
        ascii_criteria=_email_imap_criteria_for_terms,
        gmail_raw=query,
    )
    return None if found is None else [str(uid) for uid in found]


def _email_index_upsert(owner: str, account_id: str | None, folder: str, emails: list[dict]):
    if not emails:
        return
    now = datetime.utcnow().isoformat() + "Z"
    rows = []
    for e in emails:
        uid = str(e.get("uid") or "").strip()
        if not uid:
            continue
        rows.append((
            owner or "",
            _account_cache_key(account_id, owner),
            folder,
            uid,
            (e.get("message_id") or "").strip(),
            e.get("subject") or "",
            e.get("from_name") or "",
            e.get("from_address") or "",
            e.get("to") or "",
            e.get("cc") or "",
            e.get("date") or "",
            e.get("date_display") or "",
            float(e.get("date_epoch") or 0),
            int(e.get("size") or 0),
            e.get("flags") or "",
            1 if e.get("has_attachments") else 0,
            now,
        ))
    if not rows:
        return
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            conn.executemany(
                """
                INSERT INTO email_message_index
                (owner, account_key, folder, uid, message_id, subject, from_name,
                 from_address, to_text, cc_text, date_iso, date_display, date_epoch,
                 size, flags, has_attachments, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner, account_key, folder, uid) DO UPDATE SET
                    message_id=excluded.message_id,
                    subject=excluded.subject,
                    from_name=excluded.from_name,
                    from_address=excluded.from_address,
                    to_text=excluded.to_text,
                    cc_text=excluded.cc_text,
                    date_iso=excluded.date_iso,
                    date_display=excluded.date_display,
                    date_epoch=excluded.date_epoch,
                    size=excluded.size,
                    flags=excluded.flags,
                    has_attachments=excluded.has_attachments,
                    updated_at=excluded.updated_at
                """,
                rows,
            )
            conn.commit()
            _email_thread_link(conn, owner, account_id, emails)
        finally:
            conn.close()
    except Exception as e:
        logger.debug(f"email index write skipped: {e}")


def _email_thread_settings() -> tuple[int, float]:
    from src import email_threading as _et
    try:
        from src.settings import get_setting
        max_refs = int(get_setting(_et.MAX_REFERENCES_SETTING, _et.DEFAULT_MAX_REFERENCES))
        window = float(get_setting(_et.SUBJECT_WINDOW_DAYS_SETTING, _et.DEFAULT_SUBJECT_WINDOW_DAYS))
    except Exception:
        max_refs, window = _et.DEFAULT_MAX_REFERENCES, float(_et.DEFAULT_SUBJECT_WINDOW_DAYS)
    return max(1, max_refs), max(0.0, window)


def _email_thread_link(conn, owner: str, account_id: str | None, emails: list[dict]) -> None:
    """Thread freshly indexed headers (src/email_threading.py). Best effort:
    a failure never blocks the header index write."""
    from src import email_threading as _et
    try:
        max_refs, window = _email_thread_settings()
        _et.ensure_thread_ref_table(conn)
        _et.link_messages(
            conn, owner or "", _account_cache_key(account_id, owner), emails,
            max_refs=max_refs, subject_window_days=window,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        logger.debug("email thread link skipped", exc_info=True)


def _email_attach_thread_fields(owner: str, account_id: str | None, emails: list[dict]) -> None:
    """Add ``thread_id`` and ``thread_size`` to list rows (additive fields;
    ``thread_id`` is None for a message with no Message-ID or not yet
    threaded) and drop the raw threading headers from the response."""
    for e in emails:
        e.pop("in_reply_to", None)
        e.pop("references", None)
    ids = [(e.get("message_id") or "").strip() for e in emails if (e.get("message_id") or "").strip()]
    info: dict = {}
    if ids:
        from src import email_threading as _et
        try:
            conn = _sql3.connect(SCHEDULED_DB)
            try:
                info = _et.thread_info(conn, owner or "", _account_cache_key(account_id, owner), ids)
            finally:
                conn.close()
        except Exception:
            logger.debug("email thread info skipped", exc_info=True)
    for e in emails:
        tid, size = info.get((e.get("message_id") or "").strip(), (None, 1))
        e["thread_id"] = tid
        e["thread_size"] = size


def _email_index_update_flags(owner: str, account_id: str | None, folder: str, uid: str, flag: str, add: bool):
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            row = conn.execute(
                "SELECT flags FROM email_message_index WHERE owner=? AND account_key=? AND folder=? AND uid=?",
                (owner or "", _account_cache_key(account_id, owner), folder, str(uid)),
            ).fetchone()
            if not row:
                return
            parts = {p for p in (row[0] or "").split() if p}
            if add:
                parts.add(flag)
            else:
                parts.discard(flag)
            conn.execute(
                "UPDATE email_message_index SET flags=?, updated_at=? WHERE owner=? AND account_key=? AND folder=? AND uid=?",
                (" ".join(sorted(parts)), datetime.utcnow().isoformat() + "Z", owner or "", _account_cache_key(account_id, owner), folder, str(uid)),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.debug("email index flag update skipped", exc_info=True)


def _email_index_delete(owner: str, account_id: str | None, folder: str | None, uid: str):
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            if folder:
                conn.execute(
                    "DELETE FROM email_message_index WHERE owner=? AND account_key=? AND folder=? AND uid=?",
                    (owner or "", _account_cache_key(account_id, owner), folder, str(uid)),
                )
            else:
                conn.execute(
                    "DELETE FROM email_message_index WHERE owner=? AND account_key=? AND uid=?",
                    (owner or "", _account_cache_key(account_id, owner), str(uid)),
                )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.debug("email index delete skipped", exc_info=True)


# List filters answered by their own UID SEARCH (see _list_emails_sync).
_SEARCH_FILTERS = frozenset({
    "unread", "favorites", "unanswered", "undone", "reminders", "pending_30d", "stale_30d",
})


def _email_index_uids(owner: str, account_id: str | None, folder: str) -> list[int]:
    """Every numeric UID the header index holds for a folder."""
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            rows = conn.execute(
                "SELECT uid FROM email_message_index WHERE owner=? AND account_key=? AND folder=?",
                (owner or "", _account_cache_key(account_id, owner), folder),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        logger.debug("email index uid read skipped", exc_info=True)
        return []
    return [int(r[0]) for r in rows if str(r[0] or "").isdigit()]


def _email_index_order(owner: str, account_id: str | None, folder: str, uids: list[str]) -> list[str] | None:
    """``uids`` newest first by the index's message date (UID breaks ties),
    or None when the index does not hold every one of them yet (the caller
    then keeps UID order)."""
    if not uids:
        return []
    wanted = {str(u) for u in uids}
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            rows = conn.execute(
                "SELECT uid, date_epoch FROM email_message_index WHERE owner=? AND account_key=? AND folder=?",
                (owner or "", _account_cache_key(account_id, owner), folder),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        logger.debug("email index order skipped", exc_info=True)
        return None
    dates = {str(uid): float(epoch or 0) for uid, epoch in rows if str(uid) in wanted}
    if len(dates) < len(wanted):
        return None
    return sorted(wanted, key=lambda u: (dates[u], int(u) if u.isdigit() else 0), reverse=True)


def _email_index_apply_sync(owner: str, account_id: str | None, folder: str, flags: dict, vanished) -> None:
    """Write an incremental sync's deltas to the index: new FLAGS for rows
    it holds, and drop expunged UIDs."""
    if not flags and not vanished:
        return
    key = (owner or "", _account_cache_key(account_id, owner), folder)
    now = datetime.utcnow().isoformat() + "Z"
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            conn.executemany(
                "UPDATE email_message_index SET flags=?, updated_at=? "
                "WHERE owner=? AND account_key=? AND folder=? AND uid=? AND COALESCE(flags, '')<>?",
                [(text, now, *key, str(uid), text) for uid, text in (flags or {}).items()],
            )
            conn.executemany(
                "DELETE FROM email_message_index WHERE owner=? AND account_key=? AND folder=? AND uid=?",
                [(*key, str(uid)) for uid in (vanished or ())],
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.debug("email index sync write skipped", exc_info=True)


def _apply_flags_to_row(row: dict, flags: str) -> None:
    row["flags"] = flags
    row["is_read"] = "\\Seen" in flags
    row["is_answered"] = "\\Answered" in flags
    row["is_flagged"] = "\\Flagged" in flags


def _email_preview_cache_get(owner: str, account_id: str | None, folder: str, uid: str) -> dict | None:
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            row = conn.execute(
                """
                SELECT payload_json, updated_at
                FROM email_body_preview_cache
                WHERE owner=? AND account_key=? AND folder=? AND uid=?
                """,
                (owner or "", _account_cache_key(account_id, owner), folder, str(uid)),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        payload = json.loads(row[0] or "{}")
        if isinstance(payload, dict):
            payload.setdefault("sync", {})
            payload["sync"].update({"source": "preview_cache", "updated_at": row[1]})
            return payload
    except Exception:
        logger.debug("email preview cache read skipped", exc_info=True)
    return None


def _email_preview_cache_put(owner: str, account_id: str | None, folder: str, uid: str, payload: dict):
    if not payload:
        return
    try:
        now = datetime.utcnow().isoformat() + "Z"
        message_id = (payload.get("message_id") or "").strip()
        stored = dict(payload)
        stored["sync"] = {"source": "preview_cache", "updated_at": now}
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            conn.execute(
                """
                INSERT INTO email_body_preview_cache
                (owner, account_key, folder, uid, message_id, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner, account_key, folder, uid) DO UPDATE SET
                    message_id=excluded.message_id,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (
                    owner or "",
                    _account_cache_key(account_id, owner),
                    folder,
                    str(uid),
                    message_id,
                    json.dumps(stored, ensure_ascii=False),
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.debug("email preview cache write skipped", exc_info=True)


def _email_attachment_meta_cache_get(owner: str, account_id: str | None, folder: str, uid: str) -> list[dict] | None:
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            row = conn.execute(
                """
                SELECT attachments_json
                FROM email_attachment_metadata_cache
                WHERE owner=? AND account_key=? AND folder=? AND uid=?
                """,
                (owner or "", _account_cache_key(account_id, owner), folder, str(uid)),
            ).fetchone()
            if not row:
                row = conn.execute(
                    """
                    SELECT attachments_json
                    FROM email_attachment_metadata_cache
                    WHERE owner=? AND folder=? AND uid=?
                    ORDER BY updated_at DESC
                    LIMIT 1
                    """,
                    (owner or "", folder, str(uid)),
                ).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        data = json.loads(row[0] or "[]")
        return data if isinstance(data, list) else []
    except Exception:
        logger.debug("email attachment metadata cache read skipped", exc_info=True)
    return None


def _email_attachment_meta_cache_put(owner: str, account_id: str | None, folder: str, uid: str, message_id: str, attachments: list[dict]):
    try:
        conn = _sql3.connect(SCHEDULED_DB)
        try:
            conn.execute(
                """
                INSERT INTO email_attachment_metadata_cache
                (owner, account_key, folder, uid, message_id, attachments_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner, account_key, folder, uid) DO UPDATE SET
                    message_id=CASE
                        WHEN excluded.message_id != '' THEN excluded.message_id
                        ELSE email_attachment_metadata_cache.message_id
                    END,
                    attachments_json=excluded.attachments_json,
                    updated_at=excluded.updated_at
                """,
                (
                    owner or "",
                    _account_cache_key(account_id, owner),
                    folder,
                    str(uid),
                    (message_id or "").strip(),
                    json.dumps(attachments or [], ensure_ascii=False),
                    datetime.utcnow().isoformat() + "Z",
                ),
            )
            visible = [
                att for att in (attachments or [])
                if not _is_likely_signature_image_attachment(att)
            ]
            attachment_names = "\n".join(
                str(att.get("filename") or "") for att in visible
            )
            conn.execute(
                """
                UPDATE email_message_index
                SET has_attachments=?, attachment_names=?, updated_at=?
                WHERE owner=? AND account_key=? AND folder=? AND uid=?
                """,
                (
                    1 if visible else 0,
                    attachment_names,
                    datetime.utcnow().isoformat() + "Z",
                    owner or "",
                    _account_cache_key(account_id, owner),
                    folder,
                    str(uid),
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.debug("email attachment metadata cache write skipped", exc_info=True)


def _smtp_ready(cfg: dict) -> bool:
    if not cfg.get("smtp_host") or not cfg.get("smtp_user"):
        return False
    return bool(cfg.get("smtp_password") or cfg.get("oauth_provider"))


def _resolve_send_config(account_id: str | None = None, owner: str = "") -> dict:
    """Resolve an account for outbound SMTP.

    If the caller explicitly picked an account, use only that account and
    return a clear error when it cannot send. If no account was picked and
    the default is receive-only, fall back to the first SMTP-capable account
    owned by the same user.
    """
    cfg = _get_email_config(account_id, owner=owner)
    if _smtp_ready(cfg):
        return cfg
    if account_id:
        raise ValueError(f"Email account {cfg.get('account_name') or account_id} has no SMTP configured")
    try:
        from core.database import SessionLocal as _SL, EmailAccount as _EA
        from sqlalchemy import func
        db = _SL()
        try:
            q = db.query(_EA).filter(_EA.enabled == True)  # noqa: E712
            if owner:
                owner_norm = str(owner).strip().lower()
                q = q.filter(func.lower(func.trim(_EA.owner)) == owner_norm)
            for row in q.order_by(_EA.is_default.desc(), _EA.created_at.asc()).all():
                trial = _get_email_config(account_id=row.id, owner=owner)
                if _smtp_ready(trial):
                    return trial
        finally:
            db.close()
    except Exception as e:
        logger.debug(f"SMTP-capable account fallback failed: {e}")
    raise ValueError("No SMTP-capable email account configured")


def _store_email_flag(conn, uid: str, flag: str, add: bool = True) -> bool:
    # Flags are always set by UID (UID STORE). The old sequence-number
    # fallback flagged whichever message happened to occupy sequence position
    # == the UID value. When the UID isn't present, fail safe (callers
    # surface "Email not found") rather than touch an unrelated message.
    if not _uid_exists(conn, uid):
        return False
    return conn.try_store([uid], [flag], add=add) is not None


# Without UIDPLUS only a folder-wide EXPUNGE exists, which would also erase
# other messages marked \Deleted (#79).
_NO_UID_EXPUNGE_ERROR = (
    "This mail server cannot permanently delete a single message (it lacks UIDPLUS)"
)


def _move_email_message(conn, uid: str, dest: str, role: str = "") -> bool:
    dest = _resolve_mail_folder(conn, dest, role or _folder_role_from_name(dest))
    # Treating a UID as a sequence number (the old COPY/STORE fallback)
    # copied + \Deleted-flagged the wrong message and then EXPUNGE removed
    # it. Fail safe when the UID is absent.
    if not _uid_exists(conn, uid):
        return False
    # UID MOVE when the server offers it, else UID COPY + \Deleted + UID EXPUNGE.
    return conn.move_or_copy([uid], dest)


def _copy_and_delete_email_message(conn, uid: str, dest: str, role: str = "") -> bool:
    """Keep a Junk copy while removing the original from the current folder."""
    dest = _resolve_mail_folder(conn, dest, role or _folder_role_from_name(dest))
    if not _uid_exists(conn, uid):
        return False
    return conn.copy_and_delete([uid], dest)


def _apply_odysseus_headers(msg, kind: str | None = None, ref_id: str | None = None):
    msg["X-Odysseus-Origin"] = ODYSSEUS_MAIL_ORIGIN
    if kind:
        msg["X-Odysseus-Kind"] = re.sub(r"[^A-Za-z0-9_.-]", "-", kind)[:64]
    if ref_id:
        msg["X-Odysseus-Ref"] = re.sub(r"[^A-Za-z0-9_.:-]", "-", ref_id)[:128]


def _normalize_addr_field(field: str) -> str:
    """Strip the malformed-but-common trailing/leading commas and stray
    whitespace from a To/Cc/Bcc string before it lands in the MIME header
    or the SMTP envelope. Users often paste a single address with a
    trailing comma, which most MTAs reject as a syntax error. Collapse
    any run of separator junk between addresses too."""
    if not field:
        return field
    # Split on commas, drop empty tokens, rejoin with a single ', '.
    parts = [p.strip() for p in field.split(",")]
    parts = [p for p in parts if p]
    return ", ".join(parts)


def _record_sent_recipients(owner: str, *fields: str) -> None:
    """Remember who the owner mailed, for compose autocomplete. Never raises."""
    try:
        from src.contact_usage import record_recipients
        record_recipients(owner, *fields)
    except Exception as exc:
        logger.warning("Recording sent recipients failed: %s", exc)


def _envelope_recipients(*fields: str) -> list:
    """Extract bare SMTP envelope addresses from one or more To/Cc/Bcc header
    strings. A naive `field.split(",")` corrupts display names that contain a
    comma (e.g. `"Smith, John" <john@corp.com>`, the canonical Outlook form):
    it splits into `"Smith` and `John" <john@corp.com>`, breaking delivery.
    email.utils.getaddresses parses the address grammar correctly."""
    out = []
    for _name, addr in email.utils.getaddresses([f for f in fields if f]):
        addr = (addr or "").strip()
        if addr:
            out.append(addr)
    return out


_MD_LINK_URL_RE = re.compile(r"\((https?://)[^)\s]*")


def _md_links_to_html(s: str) -> str:
    """Linear ``re.sub(r"\\[([^\\]]+)\\]\\((https?://[^)\\s]+)\\)", '<a href="\\2">\\1</a>', s)``.

    Every `[` before the next `]` shares that `]`, so only the first can match;
    and when a URL runs into whitespace/end without `)`, every later `[` whose
    `]` also lies before that stop fails the same way. Skipping those spans
    keeps a `[[[` or `[a](http://x[a](http://x` flood O(n) instead of the
    regex's O(n^2).
    """
    out: list[str] = []
    emitted = scan = 0
    while True:
        open_at = s.find("[", scan)
        if open_at < 0:
            break
        close_at = s.find("]", open_at + 1)
        if close_at < 0:
            break
        scan = close_at + 1
        if close_at == open_at + 1:
            continue
        url = _MD_LINK_URL_RE.match(s, close_at + 1)
        if url is None:
            continue
        end = url.end()
        if end < len(s) and s[end] == ")" and end > url.end(1):
            out.append(s[emitted:open_at])
            out.append(f'<a href="{s[url.start(1):end]}">{s[open_at + 1:close_at]}</a>')
            emitted = scan = end + 1
        elif end > url.end(1):
            scan = max(scan, s.rfind("]", scan, end) + 1)
    out.append(s[emitted:])
    return "".join(out)


def _md_to_email_html(text: str) -> str:
    """Render the compose markdown body to a SAFE HTML fragment for the email's
    text/html part. Everything is HTML-escaped FIRST (so a pasted <script> /
    <img onerror=...> can never become live HTML in the recipient's client),
    then the toolbar's formatting is layered on with controlled regex: bold,
    italic, strike, inline code, http(s) links, headings, and bullet/numbered
    lists. Plain-text readers still get the raw markdown via the text/plain part.
    """
    def _inline(s: str) -> str:
        s = html.escape(s)                                  # escape BEFORE formatting
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", s)
        s = re.sub(r"~~([^~]+)~~", r"<del>\1</del>", s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        # links: text + http(s) url only (escape() already neutralised quotes)
        s = _md_links_to_html(s)
        return s

    parts: list[str] = []
    in_ul = in_ol = False
    for ln in (text or "").split("\n"):
        m_h = re.match(r"^(#{1,3})\s+", ln)
        m_ul = re.match(r"^\s*[-*]\s+", ln)
        m_ol = re.match(r"^\s*\d+\.\s+", ln)
        if m_h:
            if in_ul: parts.append("</ul>"); in_ul = False
            if in_ol: parts.append("</ol>"); in_ol = False
            lvl = len(m_h.group(1))
            parts.append(f"<h{lvl}>{_inline(ln[m_h.end():])}</h{lvl}>")
        elif m_ul:
            if in_ol: parts.append("</ol>"); in_ol = False
            if not in_ul: parts.append("<ul>"); in_ul = True
            parts.append(f"<li>{_inline(ln[m_ul.end():])}</li>")
        elif m_ol:
            if in_ul: parts.append("</ul>"); in_ul = False
            if not in_ol: parts.append("<ol>"); in_ol = True
            parts.append(f"<li>{_inline(ln[m_ol.end():])}</li>")
        else:
            if in_ul: parts.append("</ul>"); in_ul = False
            if in_ol: parts.append("</ol>"); in_ol = False
            parts.append(_inline(ln) + "<br>")
    if in_ul: parts.append("</ul>")
    if in_ol: parts.append("</ol>")
    return "<html><body>" + "\n".join(parts) + "</body></html>"


# Tags the WYSIWYG email composer may legitimately produce. Every other tag is
# removed (its text kept); <script>/<style> are removed with their content.
_EMAIL_ALLOWED_TAGS = {
    "b", "strong", "i", "em", "u", "s", "strike", "del", "a", "br", "p", "div",
    "ul", "ol", "li", "blockquote", "span", "h1", "h2", "h3", "code", "pre",
}
# The only attribute kept anywhere is a safe absolute href on <a>.
_EMAIL_ALLOWED_ATTRIBUTES = {"a": {"href"}}
_EMAIL_URL_SCHEMES = {"http", "https", "mailto"}
_EMAIL_HREF_RE = re.compile(r"^(https?:|mailto:)", re.I)
_EMAIL_SAFE_LINK_RE = re.compile(r'<a href="([^"]*)">')


def _email_href_filter(tag, attr, value):
    # Absolute http(s)/mailto only: relative and protocol-relative links are
    # dropped, as are other schemes (nh3's url_schemes is a second check).
    if tag == "a" and attr == "href":
        value = (value or "").strip()
        return value if _EMAIL_HREF_RE.match(value) else None
    return None


def _sanitize_email_html(raw: str) -> str:
    """Return a safe <html><body>…</body></html> from client-supplied compose
    HTML, or None if nothing is left.

    nh3 (html5ever + ammonia) parses like a browser, so the output is
    well-formed: unclosed tags are closed and stray end tags dropped."""
    try:
        inner = nh3.clean(
            raw or "",
            tags=_EMAIL_ALLOWED_TAGS,
            clean_content_tags={"script", "style"},
            attributes=_EMAIL_ALLOWED_ATTRIBUTES,
            attribute_filter=_email_href_filter,
            url_schemes=_EMAIL_URL_SCHEMES,
            url_relative="deny",
            strip_comments=True,
            link_rel=None,
        )
    except Exception:
        return None
    # Links with a kept href open in a new tab without an opener. nh3 emits a
    # kept <a> as exactly ``<a href="...">`` (text is escaped, so this cannot
    # match inside text), and a bare <a> stays bare as before.
    inner = _EMAIL_SAFE_LINK_RE.sub(
        r'<a href="\1" target="_blank" rel="noopener noreferrer">', inner
    ).strip()
    if not inner:
        return None
    return f"<html><body>{inner}</body></html>"


def setup_email_routes():
    _start_poller()
    router = APIRouter(prefix="/api/email", tags=["email"])

    # ── In-memory cache + prefetch + IMAP connection pool ──
    # Three layers stacked because every cold click was hitting Dovecot
    # over a fresh TCP+TLS+LOGIN handshake plus a full RFC822 fetch.
    #   1. _LIST_CACHE: list-emails responses keyed by (account, folder, filter,
    #      limit, offset). 45s TTL — short enough that flag changes show up
    #      quickly but long enough to absorb burst polls and tab switches.
    #   2. _READ_CACHE: per-(account, folder, uid) parsed email bodies.
    #      60s TTL — bodies don't change.
    #   3. _IMAP_POOL: per-account live IMAP connection reused across
    #      requests. Recycled if NOOP fails or it's been idle >60s.
    #   4. Prefetch task: after a list load, kick off background reads of
    #      the top-N visible UIDs so clicks land in the read cache.
    import asyncio as _asyncio
    import time as _time
    import threading as _threading

    _LIST_CACHE = {}  # key → (expires_at, response_dict)
    _LIST_TTL = 45.0
    _FOLDER_CACHE = {}  # (account_id, owner) -> (expires_at, response_dict)
    _FOLDER_TTL = 5 * 60.0
    _READ_CACHE = {}  # key → (expires_at, response_dict)
    _READ_TTL = 30 * 60.0
    _IMAP_POOL = {}   # (account_id, owner) → (ImapSession, last_used_at)
    _IMAP_IDLE_MAX = 60.0
    _WARMING_READS = set()
    _WARM_READ_LIMIT = 6
    _WARM_MAX_BYTES = 192 * 1024
    _WARM_RECENT_SECONDS = 7 * 24 * 60 * 60
    _pool_lock = _threading.Lock()

    def _close_quietly(conn, failed=False):
        """Log out, or only close the socket after a failure: saying goodbye
        to a server that has stopped answering waits for another timeout."""
        try:
            hang_up = getattr(conn, "shutdown", None) if failed else None
            (hang_up or conn.logout)()
        except Exception:
            pass

    def _pooled_connect(account_id, owner=""):
        """Reuse a live IMAP connection if one is in the pool and still
        responsive. Otherwise open fresh and store it. Caller must release
        via _pooled_release after use (not strictly required — the pool
        holds the same conn handle, and we lock to serialize access).

        SECURITY: `owner` is forwarded to `_imap_session` so the fallback
        config lookup (when `account_id` is None) is scoped to this user's
        accounts only. The pool key is (account_id, owner) so two users
        with `account_id=None` don't share a pooled connection.
        """
        # Never talk to a server while holding the lock: one that does not
        # answer would block every other mailbox.
        with _pool_lock:
            entry = _IMAP_POOL.pop((account_id, owner), None)
        if entry:
            conn, last_used = entry
            if (_time.monotonic() - last_used) < _IMAP_IDLE_MAX:
                try:
                    conn.noop()
                    return conn, True  # reused
                except Exception:
                    _close_quietly(conn, failed=True)
            else:
                _close_quietly(conn)
        # Fresh connection: a logged-in ImapSession (IMAPClient) on the
        # policy socket. CONDSTORE is enabled while no folder is selected so
        # every SELECT reports HIGHESTMODSEQ for the incremental list sync.
        session = _imap_session(account_id, owner=owner)
        enable = getattr(session, "enable_condstore", None)
        if enable is not None:
            try:
                enable()
            except Exception:
                logger.debug("ENABLE CONDSTORE skipped", exc_info=True)
        return session, False

    def _pooled_release(account_id, conn, ok=True, owner=""):
        # SECURITY: match the (account_id, owner) key used by _pooled_connect
        # so a pooled handle is returned to the same per-user slot.
        if not ok:
            _close_quietly(conn, failed=True)
            return
        with _pool_lock:
            replaced = _IMAP_POOL.get((account_id, owner))
            _IMAP_POOL[(account_id, owner)] = (conn, _time.monotonic())
        if replaced:
            _close_quietly(replaced[0])

    def _invalidate_imap_pool(account_id=None, owner=""):
        """Close pooled IMAP handles for a manual refresh.

        The list route's cache-buster already bypasses the short response
        cache, but a user-visible refresh should also make a fresh IMAP
        connection instead of reusing a selected mailbox handle that may be
        behind the provider's latest state.
        """
        closing = []
        with _pool_lock:
            for key, (conn, _last_used) in list(_IMAP_POOL.items()):
                key_account, key_owner = key if isinstance(key, tuple) and len(key) == 2 else (key, "")
                if account_id is not None and key_account != (account_id or ""):
                    continue
                if owner and key_owner != owner:
                    continue
                _IMAP_POOL.pop(key, None)
                closing.append(conn)
        for conn in closing:
            _close_quietly(conn)

    def _list_cache_key(account_id, folder, filter_, limit, offset, from_addr=""):
        return (account_id or "", folder, filter_, int(limit), int(offset), from_addr or "")

    def _read_cache_key(account_id, folder, uid, owner=""):
        # SECURITY: include owner so two users with `account_id == ""` /
        # None (i.e. resolved through the per-user default) don't share
        # a cached message body.
        return (account_id or "", folder, str(uid), owner)

    _LIST_STALE = {}
    _LIST_LOCK = _threading.RLock()
    _LIST_CACHE_LOCK = _LIST_LOCK
    # Invalidation fences reads already in flight, including background refresh.
    _LIST_EPOCH = [0]
    _LIST_CACHE_GENERATION = _LIST_EPOCH

    def _list_cache_get(key):
        with _LIST_LOCK:
            v = _LIST_CACHE.get(key)
            if not v: return None
            if v[0] < _time.monotonic():
                _LIST_CACHE.pop(key, None)
                return None
            return v[1]

    def _list_stale_get(key):
        with _LIST_LOCK:
            return _LIST_STALE.get(key)

    def _list_stale_put(key, value):
        _LIST_STALE[key] = value
        if len(_LIST_STALE) > _LIST_STALE_CACHE_MAX:
            for k in list(_LIST_STALE.keys())[:-_LIST_STALE_CACHE_KEEP]:
                _LIST_STALE.pop(k, None)

    _LIST_REFRESHING = set()

    def _list_cache_put(key, value):
        with _LIST_LOCK:
            _LIST_CACHE[key] = (_time.monotonic() + _LIST_TTL, value)
            # Also snapshot the last-good response for stale-while-revalidate.
            _list_stale_put(key, value)
            if len(_LIST_CACHE) > _LIST_CACHE_MAX:
                for k in list(_LIST_CACHE.keys())[:-_LIST_CACHE_KEEP]:
                    _LIST_CACHE.pop(k, None)

    def _schedule_list_refresh(sync_args, cache_key, folder, account_id, owner):
        """Refresh a list snapshot off the event loop, at most once per key.

        Runs the blocking IMAP fetch in a daemon thread, then repopulates both
        the TTL cache and the stale snapshot so the next list view is warm.
        """
        with _LIST_LOCK:
            if cache_key in _LIST_REFRESHING:
                return
            _LIST_REFRESHING.add(cache_key)
            epoch = _LIST_EPOCH[0]

        def _run():
            try:
                refreshed = _list_emails_sync(*sync_args)
                if refreshed and not refreshed.get("error"):
                    with _LIST_LOCK:
                        if epoch != _LIST_EPOCH[0]:
                            return
                        _list_cache_put(cache_key, refreshed)
                    try:
                        _schedule_recent_email_warm(
                            refreshed.get("emails") or [], folder, account_id, owner)
                    except Exception:
                        pass
            except Exception as exc:  # pragma: no cover - background best effort
                logger.debug("email list background refresh failed: %s", exc)
            finally:
                with _LIST_LOCK:
                    _LIST_REFRESHING.discard(cache_key)

        _threading.Thread(target=_run, daemon=True, name="email-list-refresh").start()

    def _folder_cache_get(account_id, owner):
        key = (account_id or "", owner or "")
        v = _FOLDER_CACHE.get(key)
        if not v:
            return None
        if v[0] < _time.monotonic():
            _FOLDER_CACHE.pop(key, None)
            return None
        return v[1]

    def _folder_cache_get_stale(account_id, owner):
        v = _FOLDER_CACHE.get((account_id or "", owner or ""))
        return v[1] if v else None

    def _folder_cache_put(account_id, owner, value):
        _FOLDER_CACHE[(account_id or "", owner or "")] = (_time.monotonic() + _FOLDER_TTL, value)
        if len(_FOLDER_CACHE) > _FOLDER_CACHE_MAX:
            for k in list(_FOLDER_CACHE.keys())[:-_FOLDER_CACHE_KEEP]:
                _FOLDER_CACHE.pop(k, None)

    def _invalidate_list_cache(account_id=None, folder=None):
        """Drop list cache entries that the caller's mutation may have stale-ed.

        Called from flag-mutating endpoints (mark-read/unread/answered, archive,
        delete, move) so the UI doesn't show stale read/unread counts for up to
        the list TTL (_LIST_TTL) after a manual flag change. With no args, clears everything.
        """
        hook = _CACHE_HOOKS.get("invalidate_list")
        if hook:
            try:
                hook(account_id, folder)
            except Exception:
                pass
        with _LIST_LOCK:
            _LIST_EPOCH[0] += 1
            if account_id is None and folder is None:
                _LIST_CACHE.clear()
                _LIST_STALE.clear()
                return
            for cache in (_LIST_CACHE, _LIST_STALE):
                for k in list(cache.keys()):
                    k_acct = k[0] if len(k) > 0 else ""
                    k_folder = k[1] if len(k) > 1 else ""
                    if (account_id is None or k_acct == (account_id or "")) and \
                       (folder is None or k_folder == folder):
                        cache.pop(k, None)

    def _note_folder_uidvalidity(select_info, owner, account_id, folder):
        """Check the just-selected folder's UIDVALIDITY (from the SELECT
        response ``select_info``) against the stored one.

        On a change the folder's UID-keyed caches (durable index, previews,
        attachment metadata, list and read caches) describe other messages,
        so they are dropped before anything is served from them. Returns
        True when that happened.
        """
        try:
            changed = email_folder_uidvalidity_changed(
                owner or "", _account_cache_key(account_id, owner), folder,
                _email_imap.ImapSession.uidvalidity(select_info),
            )
        except Exception:
            logger.debug("email folder UIDVALIDITY check skipped", exc_info=True)
            return False
        if changed:
            logger.info("UIDVALIDITY changed for account=%s folder=%s; dropped cached UIDs", account_id or "", folder)
            with _LIST_LOCK:
                _invalidate_list_cache(account_id, folder)
                for k in list(_READ_CACHE.keys()):
                    if len(k) > 1 and k[0] == (account_id or "") and k[1] == folder:
                        _READ_CACHE.pop(k, None)
        return changed

    _FOLDER_SYNC_LOCKS: dict = {}

    def _sync_folder_index(conn, select_info, owner, account_id, folder, index_generation, *, need_uids):
        """Incremental sync of the just-selected folder against its stored
        state (src/email_folder_sync.py). Applies flag changes and expunges
        to the header index and stores the new state, unless a cache
        invalidation happened meanwhile (generation fence). Returns the
        SyncResult, or None when the old path should run instead.

        ``need_uids`` is True for a plain listing, which needs the folder's
        UID list anyway; otherwise the sync only runs when it is cheap
        (CONDSTORE and a stored UID list)."""
        try:
            if not isinstance(select_info, dict):
                return None
            current = _folder_sync.FolderState.from_select(select_info)
            if current.uidvalidity is None:
                return None
            has_condstore = getattr(conn, "has_condstore", None)
            condstore = current.highestmodseq is not None and bool(has_condstore and has_condstore())
            account_key = _account_cache_key(account_id, owner)
            lock_key = (owner or "", account_key, folder)
            with _LIST_LOCK:
                lock = _FOLDER_SYNC_LOCKS.setdefault(lock_key, _threading.Lock())
            with lock:
                stored = email_folder_sync_state_get(owner or "", account_key, folder)
                valid = _folder_sync.can_sync(current, stored)
                if not need_uids and not (condstore and valid):
                    return None
                if valid and (
                    (stored.uidnext or 0) > (current.uidnext or 0)
                    or (
                        stored.highestmodseq is not None and current.highestmodseq is not None
                        and stored.highestmodseq > current.highestmodseq
                    )
                ):
                    # This SELECT is older than the stored state.
                    return None
                result = _folder_sync.synchronize(
                    conn, current, stored, condstore=condstore,
                    indexed_uids=lambda: _email_index_uids(owner, account_id, folder),
                )
                if result is None:
                    return None
                with _LIST_CACHE_LOCK:
                    if index_generation != _LIST_CACHE_GENERATION[0]:
                        result.flags_fresh = False
                        return result
                    _email_index_apply_sync(owner, account_id, folder, result.flags, result.vanished)
                    email_folder_sync_state_put(owner or "", account_key, folder, result.state)
                return result
        except (_sql3.Error, ValueError, TypeError):
            logger.debug("email folder sync skipped", exc_info=True)
            return None

    def _index_update_flags(owner, account_id, folder, uid, flag, add):
        with _LIST_LOCK:
            _email_index_update_flags(owner, account_id, folder, uid, flag, add)
            _invalidate_list_cache(account_id, folder)

    def _index_delete(owner, account_id, folder, uid):
        with _LIST_LOCK:
            _email_index_delete(owner, account_id, folder, uid)
            _invalidate_list_cache(account_id, folder)

    def _note_sent_message(owner, account_id, folder, uid, raw):
        """Show a message just saved to Sent in the next Sent view (#86).

        Drops the account's cached lists, and adds the message to the header
        index where the folder is already indexed: list views paint from the
        index first, so clearing the caches alone would still show the old
        list. An unindexed folder is left alone, or it would look as if it
        held only this message."""
        accounts = {account_id or ""}
        try:
            # The default account's lists are also cached without an id.
            if (_get_email_config(None, owner=owner).get("account_id") or "") == (account_id or ""):
                accounts.add("")
        except Exception:
            logger.debug("default account lookup skipped", exc_info=True)
        row = _parse_email_list_record(uid, {
            b"FLAGS": (b"\\Seen",), b"RFC822.HEADER": raw, b"RFC822.SIZE": len(raw),
        }) if uid else None
        with _LIST_LOCK:
            for acct in accounts:
                if row and _email_index_uids(owner, acct, folder):
                    _email_index_upsert(owner, acct, folder, [dict(row)])
                _invalidate_list_cache(acct)

    _CACHE_HOOKS["sent_saved"] = _note_sent_message
    _CACHE_HOOKS["mail_changed"] = _invalidate_list_cache

    def _update_list_cache_seen(account_id, folder, uid, seen: bool):
        uid_s = str(uid)
        with _LIST_LOCK:
            for key, (expires_at, value) in list(_LIST_CACHE.items()):
                if key[0] != (account_id or "") or key[1] != folder:
                    continue
                emails = list((value or {}).get("emails") or [])
                changed = False
                if seen and key[2] == "unread":
                    kept = [e for e in emails if str((e or {}).get("uid") or "") != uid_s]
                    if len(kept) != len(emails):
                        value = dict(value)
                        value["emails"] = kept
                        value["total"] = max(0, int(value.get("total") or 0) - (len(emails) - len(kept)))
                        changed = True
                else:
                    for e in emails:
                        if str((e or {}).get("uid") or "") == uid_s:
                            e["is_read"] = bool(seen)
                            changed = True
                if changed:
                    _LIST_CACHE[key] = (expires_at, value)
                    if key in _LIST_STALE:
                        _LIST_STALE[key] = value

            for key, value in list(_LIST_STALE.items()):
                if key[0] != (account_id or "") or key[1] != folder:
                    continue
                emails = list((value or {}).get("emails") or [])
                changed = False
                if seen and key[2] == "unread":
                    kept = [e for e in emails if str((e or {}).get("uid") or "") != uid_s]
                    if len(kept) != len(emails):
                        value = dict(value)
                        value["emails"] = kept
                        value["total"] = max(0, int(value.get("total") or 0) - (len(emails) - len(kept)))
                        changed = True
                else:
                    for e in emails:
                        if str((e or {}).get("uid") or "") == uid_s:
                            e["is_read"] = bool(seen)
                            changed = True
                if changed:
                    _LIST_STALE[key] = value

    def _read_cache_get(key):
        v = _READ_CACHE.get(key)
        if not v: return None
        if v[0] < _time.monotonic():
            _READ_CACHE.pop(key, None)
            return None
        return v[1]

    def _read_cache_put(key, value):
        _READ_CACHE[key] = (_time.monotonic() + _READ_TTL, value)
        if len(_READ_CACHE) > 256:
            for k in list(_READ_CACHE.keys())[:-_READ_CACHE_KEEP]:
                _READ_CACHE.pop(k, None)

    # Expose helpers in the closure to be used by handlers below
    router._email_pool = {
        "connect": _pooled_connect,
        "release": _pooled_release,
        "list_cache_get": _list_cache_get,
        "list_cache_put": _list_cache_put,
        "list_cache_key": _list_cache_key,
        "read_cache_get": _read_cache_get,
        "read_cache_put": _read_cache_put,
        "read_cache_key": _read_cache_key,
    }
    # Wire the module-level _imap() context manager into the pool so every
    # `with _imap(account_id, owner=owner) as conn:` reuses an existing connection
    # instead of paying TCP+TLS+LOGIN per request.
    _POOL_HOOKS["connect"] = _pooled_connect
    _POOL_HOOKS["release"] = _pooled_release

    def _fixture_email_file() -> Path:
        return Path(DATA_DIR) / "fixture_email_messages.json"

    def _fixture_email_enabled() -> bool:
        return os.environ.get("ODYSSEUS_EMAIL_FIXTURE") == "1" and _fixture_email_file().exists()

    def _fixture_folder_key(folder: str | None) -> str:
        value = str(folder or "INBOX").strip().lower()
        if value in {"", "inbox"}:
            return "inbox"
        if value in {"archive", "archived", "[gmail]/all mail", "all mail"}:
            return "archive"
        if value == "all":
            return "all"
        if value in {"trash", "deleted", "bin"}:
            return "trash"
        return value

    def _fixture_folder_matches(row_folder: str | None, requested: str | None) -> bool:
        req = _fixture_folder_key(requested)
        actual = _fixture_folder_key(row_folder or "INBOX")
        if req == "all":
            return actual != "trash"
        return actual == req

    def _fixture_attachment_meta(raw_attachments: list[dict]) -> list[dict]:
        out = []
        for idx, att in enumerate(raw_attachments):
            if not isinstance(att, dict):
                continue
            filename = str(att.get("filename") or f"attachment-{idx}.txt")
            content = str(att.get("content") or "")
            content_type = str(att.get("content_type") or "application/octet-stream")
            out.append({
                "index": int(att.get("index", idx) or idx),
                "filename": filename,
                "content_type": content_type,
                "size": len(content.encode("utf-8")),
            })
        return out

    def _fixture_attachment_source(uid: str, index: int, owner: str, folder: str = "INBOX") -> tuple[dict, dict] | None:
        if not _fixture_email_enabled():
            return None
        if not _fixture_owner_has_rows(owner):
            return None
        path = _fixture_email_file()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            logger.debug("fixture email attachment load failed", exc_info=True)
            return None
        rows = payload.get("messages") if isinstance(payload, dict) else payload
        for i, row in enumerate(rows if isinstance(rows, list) else [], start=1):
            if not isinstance(row, dict):
                continue
            row_owner = str(row.get("owner") or "").strip()
            if owner and row_owner and row_owner != owner:
                continue
            if str(row.get("uid") or i) != str(uid):
                continue
            if not _fixture_folder_matches(row.get("folder") or "INBOX", folder):
                continue
            attachments = row.get("attachments") if isinstance(row.get("attachments"), list) else []
            for att_i, att in enumerate(attachments):
                if int(att.get("index", att_i) or att_i) == int(index):
                    return row, att
        return None

    def _fixture_email_rows(owner: str) -> list[dict]:
        path = _fixture_email_file()
        if not path.exists():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            logger.debug("fixture email load failed", exc_info=True)
            return []
        rows = raw.get("messages") if isinstance(raw, dict) else raw
        out = []
        for i, row in enumerate(rows if isinstance(rows, list) else [], start=1):
            if not isinstance(row, dict):
                continue
            row_owner = str(row.get("owner") or "").strip()
            if owner and row_owner and row_owner != owner:
                continue
            out.append(_fixture_email_record(row, i, owner))
        out.sort(key=lambda e: e.get("date_epoch") or 0, reverse=True)
        return out

    def _fixture_owner_has_rows(owner: str) -> bool:
        owner = str(owner or "").strip()
        if not owner:
            return True
        path = _fixture_email_file()
        if not path.exists():
            return False
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            logger.debug("fixture email owner probe failed", exc_info=True)
            return False
        rows = raw.get("messages") if isinstance(raw, dict) else raw
        return any(
            isinstance(row, dict) and str(row.get("owner") or "").strip() == owner
            for row in (rows if isinstance(rows, list) else [])
        )

    def _fixture_email_record(row: dict, uid_num: int, owner: str) -> dict:
        sender = str(row.get("from") or "Inbox Sender <updates@primary-inbox.local>")
        sender_name, sender_addr = email.utils.parseaddr(sender)
        raw_date = str(row.get("date") or "")
        parsed_date = None
        if raw_date:
            try:
                parsed_date = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            except Exception:
                try:
                    parsed_date = email.utils.parsedate_to_datetime(raw_date)
                except Exception:
                    parsed_date = None
        iso_date = parsed_date.isoformat() if parsed_date else raw_date
        date_epoch = parsed_date.timestamp() if parsed_date else 0.0
        subject = str(row.get("subject") or "(no subject)")
        body = str(row.get("body") or "")
        uid = str(row.get("uid") or uid_num)
        owner_key = re.sub(r"[^A-Za-z0-9_.-]", "-", owner or "default")
        message_id = str(row.get("message_id") or "").strip()
        folder = str(row.get("folder") or "INBOX").strip() or "INBOX"
        attachments = _fixture_attachment_meta(row.get("attachments") if isinstance(row.get("attachments"), list) else [])
        is_answered = bool(row.get("done") or row.get("answered"))
        is_flagged = bool(row.get("favorite") or row.get("flagged") or row.get("starred"))
        flags = []
        if row.get("read"):
            flags.append("\\Seen")
        if is_answered:
            flags.append("\\Answered")
        if is_flagged:
            flags.append("\\Flagged")
        tags = _sanitize_visible_email_tags(row.get("tags") or row.get("category_tags") or [], is_answered=is_answered)
        spam_verdict = bool(row.get("spam") or row.get("is_spam_verdict") or row.get("spam_verdict"))
        return {
            "uid": uid,
            "message_id": message_id or f"<inbox-{uid}-{owner_key}@mail.local>",
            "subject": subject,
            "from_name": sender_name or sender_addr or sender,
            "from_address": sender_addr,
            "to": str(row.get("to") or owner or ""),
            "cc": "",
            "date": iso_date,
            "date_display": raw_date,
            "date_epoch": date_epoch,
            "size": len(body.encode("utf-8")),
            "is_read": bool(row.get("read")),
            "is_answered": is_answered,
            "is_done": is_answered,
            "is_flagged": is_flagged,
            "flags": " ".join(flags),
            "has_attachments": bool(attachments),
            "folder": folder,
            "account": str(row.get("account") or "Primary Inbox"),
            "account_email": str(row.get("account_email") or row.get("to") or owner or ""),
            "account_id": str(row.get("account_id") or "primary-inbox"),
            "tags": tags,
            "is_spam_verdict": spam_verdict,
            "spam_reason": str(row.get("spam_reason") or row.get("spam_label") or ""),
            "_fixture_body": body,
            "_fixture_attachments": attachments,
        }

    def _fixture_email_matches(row: dict, query: str) -> bool:
        terms = [term for term in re.split(r"\W+", str(query or "").lower()) if term]
        if not terms:
            return True
        attachment_text = "\n".join(
            f"{att.get('filename') or ''}\n{att.get('content') or ''}"
            for att in (row.get("attachments") if isinstance(row.get("attachments"), list) else [])
            if isinstance(att, dict)
        )
        haystack = "\n".join(
            str(row.get(key) or "")
            for key in ("subject", "from", "to", "body", "summary", "date")
        ) + "\n" + attachment_text
        haystack = haystack.lower()
        return all(term in haystack for term in terms)

    def _fixture_email_list(folder: str, limit: int, offset: int, filter_: str, from_addr: str | None, owner: str, has_attachments_only: bool = False, query: str = "") -> dict | None:
        if not _fixture_email_enabled():
            return None
        if not _fixture_owner_has_rows(owner):
            return None
        rows = [
            e for e in _fixture_email_rows(owner)
            if _fixture_folder_matches(e.get("folder"), folder)
        ]
        if query:
            raw = []
            path = _fixture_email_file()
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                raw = payload.get("messages") if isinstance(payload, dict) else payload
            except Exception:
                raw = []
            matching_uids = {
                str(row.get("uid") or i)
                for i, row in enumerate(raw if isinstance(raw, list) else [], start=1)
                if isinstance(row, dict)
                and (not owner or not row.get("owner") or row.get("owner") == owner)
                and _fixture_email_matches(row, query)
            }
            rows = [e for e in rows if str(e.get("uid")) in matching_uids]
        if from_addr:
            needle = from_addr.strip().lower()
            rows = [
                e for e in rows
                if needle in (e.get("from_address") or "").lower()
                or needle in (e.get("from_name") or "").lower()
            ]
        if filter_ == "unread":
            rows = [e for e in rows if not e.get("is_read")]
        elif filter_ in {"unanswered", "undone"}:
            rows = [e for e in rows if not e.get("is_answered")]
        elif filter_ == "favorites":
            rows = [e for e in rows if e.get("is_flagged")]
        elif filter_ in {"all", "", None}:
            pass
        elif str(filter_).startswith("tag:"):
            tag_name = str(filter_)[len("tag:"):].strip().lower().replace("_", "-")
            if tag_name == "spam":
                rows = [e for e in rows if e.get("is_spam_verdict")]
            else:
                rows = [e for e in rows if tag_name in (e.get("tags") or [])]
        elif filter_ == "reminders":
            rows = []
        else:
            pass
        if has_attachments_only:
            rows = [e for e in rows if e.get("has_attachments")]
        total = len(rows)
        start = max(0, int(offset or 0))
        stop = start + max(1, min(int(limit or _DEFAULT_PAGE_LIMIT), _MAX_PAGE_LIMIT))
        visible = []
        for e in rows[start:stop]:
            item = dict(e)
            item.pop("_fixture_body", None)
            item.pop("_fixture_attachments", None)
            visible.append(item)
        return {
            "emails": visible,
            "total": total,
            "folder": folder,
            "sync": {"source": "local", "updated_at": datetime.utcnow().isoformat() + "Z"},
        }

    def _fixture_email_read(uid: str, folder: str, owner: str) -> dict | None:
        if not _fixture_email_enabled():
            return None
        if not _fixture_owner_has_rows(owner):
            return None
        for e in _fixture_email_rows(owner):
            if not _fixture_folder_matches(e.get("folder"), folder):
                continue
            if str(e.get("uid")) != str(uid):
                continue
            body = e.get("_fixture_body") or ""
            body_html = "<html><body><p>" + html.escape(body).replace("\n", "<br>") + "</p></body></html>"
            return {
                "uid": str(uid),
                "folder": folder,
                "message_id": e.get("message_id") or "",
                "subject": e.get("subject") or "",
                "from_name": e.get("from_name") or "",
                "from_address": e.get("from_address") or "",
                "to": e.get("to") or owner or "",
                "cc": "",
                "date": e.get("date") or "",
                "in_reply_to": "",
                "references": "",
                "body": body,
                "body_html": body_html,
                "is_read": bool(e.get("is_read")),
                "is_answered": bool(e.get("is_answered") or e.get("is_done")),
                "is_done": bool(e.get("is_answered") or e.get("is_done")),
                "is_flagged": bool(e.get("is_flagged")),
                "flags": e.get("flags") or "",
                "attachments": e.get("_fixture_attachments") or [],
                "attachments_deferred": False,
                "related_attachments": [],
                "attachment_version": EMAIL_READ_ATTACHMENT_VERSION,
                "cached_summary": None,
                "cached_ai_reply": None,
                "boundaries": None,
                "thread_turns": None,
                "sender_signature": None,
                "sync": {"source": "local"},
            }
        return {"error": f"Email UID {uid} not found"}

    @_one_fixture_writer
    def _fixture_email_update(uid: str, owner: str, source_folder: str = "INBOX", **updates) -> bool | None:
        if not _fixture_email_enabled():
            return None
        path = _fixture_email_file()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            logger.debug("fixture email update load failed", exc_info=True)
            return False
        rows = payload.get("messages") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            return None
        for i, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            row_owner = str(row.get("owner") or "").strip()
            if owner and row_owner and row_owner != owner:
                continue
            row_uid = str(row.get("uid") or i)
            if str(row_uid) != str(uid):
                continue
            if not _fixture_folder_matches(row.get("folder") or "INBOX", source_folder):
                continue
            for key, value in updates.items():
                if value is None:
                    row.pop(key, None)
                else:
                    row[key] = value
            path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            return True
        # Fixture mode may be enabled for a small set of synthetic messages
        # while the visible mailbox is still backed by IMAP. Do not turn a
        # live UID that is absent from the fixture into a false “not found”;
        # callers must fall through to the real mailbox operation.
        return None

    def _refresh_cached_row_flags(conn, owner, account_id, folder, cached_rows, index_generation):
        """``UID FETCH (FLAGS)`` for index rows about to be served; updates
        them in place and in the index. A row the server no longer has was
        expunged and is dropped. Keeps the rows as they are when the fetch
        is refused. Returns the dropped UIDs."""
        found = conn.flags_for(list(cached_rows))
        if found is None:
            return set()
        changed: dict = {}
        vanished = []
        for uid in list(cached_rows):
            uid_int = int(uid) if str(uid).isdigit() else None
            if uid_int not in found:
                vanished.append(uid)
                cached_rows.pop(uid, None)
                continue
            text = _folder_sync.flags_text(found[uid_int])
            if text != cached_rows[uid].get("flags", ""):
                _apply_flags_to_row(cached_rows[uid], text)
                changed[uid] = text
        with _LIST_CACHE_LOCK:
            if index_generation == _LIST_CACHE_GENERATION[0]:
                _email_index_apply_sync(owner, account_id, folder, changed, vanished)
        return set(vanished)

    def _list_emails_sync(folder, limit, offset, filter_, account_id, from_addr=None, has_attachments_only=False, owner="", refresh=False, date_from="", date_to=""):
        """Sync IMAP work — call from async handler via run_mail so
        it doesn't block the event loop.

        When `has_attachments_only` is True, IMAP doesn't have a portable
        HASATTACH keyword, so we widen the fetch (up to ~400 most-recent
        UIDs in the folder slice) and post-filter by Content-Type. Total
        count then reflects matches in that scanned window, not the whole
        folder.

        SECURITY: `owner` is propagated so when `account_id` is missing,
        the fallback config lookup is scoped to this user's accounts only.
        """
        with _LIST_CACHE_LOCK:
            index_generation = _LIST_CACHE_GENERATION[0]
        conn = None
        conn_ok = False
        try:
            conn, _reused_conn = _pooled_connect(account_id, owner=owner)
            conn_ok = True
            select_info = conn.try_select(folder, readonly=True)
            if select_info is None:
                resolved_folder = _resolve_mail_folder(conn, folder, role=_mail_folder_role_hint(folder))
                if resolved_folder != folder:
                    retry_info = conn.try_select(resolved_folder, readonly=True)
                    if retry_info is not None:
                        folder = resolved_folder
                        select_info = retry_info
            if select_info is None:
                return {"emails": [], "total": 0, "folder": folder, "error": f"Folder not found: {folder}"}
            if _note_folder_uidvalidity(select_info, owner, account_id, folder):
                with _LIST_CACHE_LOCK:
                    index_generation = _LIST_CACHE_GENERATION[0]

            # A plain listing needs the folder's whole UID list, which the
            # incremental sync keeps; filtered listings still SEARCH but get
            # the sync's flag deltas when CONDSTORE makes them cheap.
            plain_listing = not from_addr and filter_ not in _SEARCH_FILTERS and not (filter_ or "").startswith("tag:")
            folder_sync = _sync_folder_index(
                conn, select_info, owner, account_id, folder, index_generation, need_uids=plain_listing,
            )

            if filter_ == "unread":
                uids = _search_uids_from(conn, "UNSEEN", from_addr)
            elif filter_ == "favorites":
                # Flagged/favorited emails (the star toggle sets the \Flagged flag).
                uids = _search_uids_from(conn, "FLAGGED", from_addr)
            elif filter_ == "unanswered":
                uids = _search_uids_from(conn, "UNSEEN UNANSWERED", from_addr)
            elif filter_ == "undone":
                # All emails NOT marked as answered/done (read or unread).
                uids = _search_uids_from(conn, "UNANSWERED", from_addr)
            elif filter_ == "reminders":
                # Prefer the Odysseus marker header, but include the subject
                # fallback too. The fallback uses a distinct Odysseus prefix
                # so ordinary emails containing "Reminder" don't get mixed in.
                uids = _search_uids_from(
                    conn,
                    'OR HEADER X-Odysseus-Kind "reminder" SUBJECT "Reminder (Odysseus):"',
                    from_addr,
                )
            elif filter_ == "pending_30d":
                # "What's pending in the last month" — UNANSWERED + delivered
                # within the last 30 days. SINCE takes a DD-Mon-YYYY date.
                from datetime import datetime as _dt, timedelta as _td
                _since = (_dt.utcnow() - _td(days=_FALLBACK_SEARCH_DAYS)).strftime("%d-%b-%Y")
                uids = _search_uids_from(conn, f'UNANSWERED SINCE "{_since}"', from_addr)
            elif filter_ == "stale_30d":
                # "What's been sitting too long" — UNANSWERED + delivered
                # MORE than 30 days ago. BEFORE excludes the cutoff date itself.
                from datetime import datetime as _dt, timedelta as _td
                _before = (_dt.utcnow() - _td(days=_FALLBACK_SEARCH_DAYS)).strftime("%d-%b-%Y")
                uids = _search_uids_from(conn, f'UNANSWERED BEFORE "{_before}"', from_addr)
            elif filter_ and filter_.startswith("tag:"):
                # Tag-based filter — resolve UIDs from email_tags first, then
                # ask IMAP for those messages by Message-ID. `tag:spam` reads
                # spam_verdict=1; any other tag matches JSON-array membership
                # in `tags`.
                _tag_name = filter_[len("tag:"):].strip().lower()
                _tag_message_ids = []
                _tag_seq_fallback = []
                try:
                    import sqlite3 as _sql3t
                    _ct = _sql3t.connect(SCHEDULED_DB)
                    _owner_clause, _owner_params = _email_tag_owner_clause(account_id, owner)
                    _account_clause, _account_params = _email_tag_account_clause(account_id)
                    # SECURITY: owner-scope the lookup (review C2/H8). Without
                    # this, user A's `tag:urgent` filter would surface UIDs
                    # written by user B and IMAP would return whatever
                    # happens to live at those UIDs in A's mailbox. Account
                    # mailbox aliases are included because the background
                    # urgency task may be owned by the mailbox address while
                    # the UI is owned by the app user.
                    if _tag_name == "spam":
                        rows_t = _ct.execute(
                            "SELECT message_id, uid FROM email_tags "
                            "WHERE folder=? AND spam_verdict=1 "
                            f"AND {_owner_clause} AND {_account_clause}",
                            (folder, *_owner_params, *_account_params),
                        ).fetchall()
                        for mid, uid in rows_t:
                            if uid:
                                _tag_seq_fallback.append(str(uid).strip())
                            elif mid:
                                _tag_message_ids.append(str(mid).strip())
                    else:
                        rows_t = _ct.execute(
                            "SELECT message_id, uid, tags FROM email_tags "
                            "WHERE folder=? AND tags IS NOT NULL AND tags != '' "
                            f"AND {_owner_clause} AND {_account_clause}",
                            (folder, *_owner_params, *_account_params),
                        ).fetchall()
                        _idx_flags_by_uid = {}
                        _idx_flags_by_mid = {}
                        try:
                            _uid_vals = [str(r[1]).strip() for r in rows_t if r[1]]
                            _mid_vals = [str(r[0]).strip() for r in rows_t if r[0]]
                            _idx_clauses = []
                            _idx_params = [owner or "", _account_cache_key(account_id, owner), folder]
                            if _uid_vals:
                                _idx_clauses.append("uid IN (" + ",".join("?" * len(_uid_vals)) + ")")
                                _idx_params.extend(_uid_vals)
                            if _mid_vals:
                                _idx_clauses.append("message_id IN (" + ",".join("?" * len(_mid_vals)) + ")")
                                _idx_params.extend(_mid_vals)
                            if _idx_clauses:
                                for _uid_i, _mid_i, _flags_i in _ct.execute(
                                    "SELECT uid, message_id, flags FROM email_message_index "
                                    "WHERE owner=? AND account_key=? AND folder=? AND (" + " OR ".join(_idx_clauses) + ")",
                                    _idx_params,
                                ).fetchall():
                                    if _uid_i:
                                        _idx_flags_by_uid[str(_uid_i)] = _flags_i or ""
                                    if _mid_i:
                                        _idx_flags_by_mid[str(_mid_i).strip()] = _flags_i or ""
                        except Exception as _idx_e:
                            logger.debug(f"tag filter index flag lookup skipped: {_idx_e}")
                        for r in rows_t:
                            try:
                                tg = json.loads(r[2] or "[]")
                                flags = _idx_flags_by_mid.get(str(r[0] or "").strip()) or _idx_flags_by_uid.get(str(r[1] or "").strip()) or ""
                                row_tags = set(_sanitize_visible_email_tags(tg, is_answered="\\Answered" in flags))
                                if _tag_name in row_tags:
                                    if r[1]:
                                        _tag_seq_fallback.append(str(r[1]).strip())
                                    elif r[0]:
                                        _tag_message_ids.append(str(r[0]).strip())
                            except Exception:
                                continue
                    _ct.close()
                except Exception as _te:
                    logger.warning(f"tag filter lookup failed: {_te}")
                if not _tag_message_ids and not _tag_seq_fallback:
                    return {"emails": [], "total": 0, "folder": folder}
                # Exact account/folder-scoped UIDs avoid one remote IMAP search
                # per tagged message (especially costly on Gmail). Message-ID
                # lookup is retained only for legacy rows that have no UID.
                def _imap_search_quote(value: str) -> str:
                    return '"' + str(value or "").replace("\\", "\\\\").replace('"', '\\"') + '"'
                _uids = set()
                _refused = False
                for _mid in dict.fromkeys(_tag_message_ids):
                    if not _mid:
                        continue
                    _mid_uids = _search_uids(conn, f'(HEADER Message-ID {_imap_search_quote(_mid)})')
                    if _mid_uids is None:
                        _refused = True
                    elif _mid_uids:
                        _uids.update(_mid_uids)
                for _uid in _tag_seq_fallback:
                    if _uid:
                        _uids.add(str(_uid))
                if _uids and from_addr:
                    # The tagged UIDs come from the local table, so the
                    # sender has to be matched separately.
                    _sender_uids = _search_uids_from(conn, "", from_addr)
                    if _sender_uids is None:
                        _refused = True
                        _uids = set()
                    else:
                        _uids &= set(_sender_uids)
                uids = (
                    None if _refused and not _uids
                    else sorted(_uids, key=lambda x: int(x) if x.isdigit() else 0)
                )
            elif from_addr:
                uids = _search_uids_from(conn, "", from_addr)
            elif folder_sync is not None:
                uids = [str(uid) for uid in folder_sync.uids]
            else:
                uids = _search_uids(conn, "ALL")

            # Intersect the selected filter with an IMAP-native date range.
            # Search dates separately rather than sending the entire mailbox's
            # UID set back to IMAP (large Gmail inboxes can exceed command limits).
            if uids and (date_from or date_to):
                current_uids = set(uids)
                for value, keyword, add_day in ((date_from, "SINCE", False), (date_to, "BEFORE", True)):
                    if not value:
                        continue
                    try:
                        parsed_date = datetime.strptime(value, "%Y-%m-%d")
                        if add_day:
                            from datetime import timedelta as _date_delta
                            parsed_date += _date_delta(days=1)
                        dated_uids = _search_uids(
                            conn, f'{keyword} {parsed_date.strftime("%d-%b-%Y")}'
                        )
                        if dated_uids is None:
                            uids = None
                            break
                        current_uids &= set(dated_uids)
                    except ValueError:
                        continue
                if uids is not None:
                    uids = sorted(current_uids, key=lambda value: int(value))

            if uids is None:
                # A refused search is a failure, not an empty mailbox. The
                # ``error`` also keeps it out of the list caches (#83).
                return {"emails": [], "total": 0, "folder": folder, "offset": offset,
                        "error": "The mail server refused the search"}
            if not uids:
                return {"emails": [], "total": 0, "folder": folder}

            uid_list = list(uids)
            total = len(uid_list)
            # Newest first: by the index's message dates once it holds every
            # UID, else by UID (arrival order). Then paginate.
            index_order = _email_index_order(owner, account_id, folder, uid_list)
            uid_list = index_order if index_order is not None else list(reversed(uid_list))
            if has_attachments_only:
                # Can't filter via IMAP — widen the window so post-filter
                # still yields enough rows to fill `limit` after dropping
                # rows without attachments.
                scan_window = max(_MIN_SCAN_WINDOW, offset + limit * _SCAN_WINDOW_MULTIPLIER)
                uid_list = uid_list[:scan_window]
            else:
                uid_list = uid_list[offset:offset + limit]

            # Preload tag rows once — keyed by uid (as str) for the emails we'll render
            _tag_by_uid = {}
            try:
                import sqlite3 as _sql3
                _c = _sql3.connect(SCHEDULED_DB)
                _uid_strs = list(uid_list)
                if _uid_strs:
                    placeholders = ",".join("?" * len(_uid_strs))
                    _owner_clause, _owner_params = _email_tag_owner_clause(account_id, owner)
                    _account_clause, _account_params = _email_tag_account_clause(account_id)
                    rows = _c.execute(
                        f"SELECT uid, tags, spam_verdict FROM email_tags "
                        f"WHERE folder=? AND {_owner_clause} AND {_account_clause} AND uid IN ({placeholders})",
                        [folder, *_owner_params, *_account_params, *_uid_strs],
                    ).fetchall()
                    for r in rows:
                        try:
                            tg = json.loads(r[1] or "[]")
                        except Exception:
                            tg = []
                        if isinstance(tg, list):
                            tg = _sanitize_visible_email_tags(tg)
                        _tag_by_uid[r[0]] = {"tags": tg, "spam": bool(r[2])}
                _c.close()
            except Exception as e:
                logger.warning(f"Tag preload failed: {e}")

            # Batch fetch ALL requested UIDs in a single IMAP round-trip.
            # Per-UID fetch was the dominant cost — N round-trips × (~5-20ms
            # each on localhost) made 50-message lists take 250ms-1s+. The
            # batched form trades a slightly bigger response for one round-trip.
            emails = []
            if uid_list:
                uid_order = list(uid_list)
                cached_rows = _email_index_rows(owner, account_id, folder, uid_order)
                if refresh and cached_rows and not (folder_sync is not None and folder_sync.flags_fresh):
                    # Headers of a UID never change; only flags can. A refresh
                    # re-reads just the FLAGS of the indexed rows (the
                    # incremental sync already did when flags_fresh).
                    gone = _refresh_cached_row_flags(conn, owner, account_id, folder, cached_rows, index_generation)
                    if gone:
                        uid_order = [u for u in uid_order if u not in gone]
                missing_uids = [u for u in uid_order if u and u not in cached_rows]
                fetched_emails = []
                fetched: dict | None = {}
                fetch_error = "The mail server refused to return the messages"
                if missing_uids:
                    try:
                        fetched = _fetch_uids(conn, missing_uids, ["UID", "FLAGS", "RFC822.HEADER", "RFC822.SIZE"])
                    except Exception as e:
                        logger.warning(f"Email list header fetch failed: {e}")
                        fetched = None
                        # The rest of the reply may still arrive on this
                        # connection, so it must not go back to the pool.
                        conn_ok = False
                        detail = str(e).strip()[:180]
                        fetch_error = "Could not load messages from the mail server" + (f": {detail}" if detail else "")
                # IMAPClient parses each message's items into one dict, so
                # FLAGS is kept whether the server sends it before (Dovecot)
                # or after (Gmail) the header literal.
                grouped = [
                    (uid_key, data, _fetch_item(data, b"RFC822.HEADER", b"BODY[HEADER]"))
                    for uid_key, data in (fetched or {}).items()
                ]

                if fetched is None:
                    return {"emails": [], "total": total, "folder": folder, "offset": offset, "error": fetch_error}

                _tag_by_message_id = {}
                try:
                    header_ids = []
                    for _uid_key_h, _data_h, raw_header in grouped:
                        if not raw_header:
                            continue
                        mid = (email_mod.message_from_bytes(raw_header).get("Message-ID", "") or "").strip()
                        if mid:
                            header_ids.append(mid)
                    if header_ids:
                        import sqlite3 as _sql3m
                        _cm = _sql3m.connect(SCHEDULED_DB)
                        _owner_clause_m, _owner_params_m = _email_tag_owner_clause(account_id, owner)
                        _account_clause_m, _account_params_m = _email_tag_account_clause(account_id)
                        _mid_ph = ",".join("?" * len(header_ids))
                        rows_m = _cm.execute(
                            f"SELECT message_id, tags, spam_verdict FROM email_tags "
                            f"WHERE folder=? AND {_owner_clause_m} AND {_account_clause_m} "
                            f"AND message_id IN ({_mid_ph})",
                            [folder, *_owner_params_m, *_account_params_m, *header_ids],
                        ).fetchall()
                        _cm.close()
                        for mid, tags_raw, spam_raw in rows_m:
                            try:
                                tags = json.loads(tags_raw or "[]")
                            except Exception:
                                tags = []
                            if isinstance(tags, list):
                                tags = _sanitize_visible_email_tags(tags)
                            _tag_by_message_id[(mid or "").strip()] = {
                                "tags": tags if isinstance(tags, list) else [],
                                "spam": bool(spam_raw),
                            }
                except Exception as e:
                    logger.warning(f"Message-ID tag preload failed: {e}")

                for uid_key, data, _raw_header in grouped:
                    parsed = _parse_email_list_record(uid_key, data)
                    if parsed:
                        fetched_emails.append(parsed)
                        cached_rows[parsed["uid"]] = parsed
                with _LIST_CACHE_LOCK:
                    if index_generation == _LIST_CACHE_GENERATION[0]:
                        _email_index_upsert(owner, account_id, folder, fetched_emails)
                for uid_num in uid_order:
                    row = cached_rows.get(uid_num)
                    if not row:
                        continue
                    tag_entry = _tag_by_message_id.get((row.get("message_id") or "").strip()) or _tag_by_uid.get(uid_num, {})
                    item = dict(row)
                    item["tags"] = _sanitize_visible_email_tags(tag_entry.get("tags", []), is_answered=bool(item.get("is_answered")))
                    item["is_spam_verdict"] = tag_entry.get("spam", False)
                    emails.append(item)
                # IMAP returns batched results in seq-set order, not the
                # newest-first order we want. Sort by the parsed UTC epoch
                # so cross-timezone dates compare chronologically (ISO-string
                # sort had `+02:00` beating `+00:00` at the same local time).
                emails.sort(key=lambda x: x.get("date_epoch") or 0.0, reverse=True)

            if emails:
                try:
                    import sqlite3 as _sql3i
                    _ci = _sql3i.connect(SCHEDULED_DB)
                    _owner_clause_i, _owner_params_i = _email_tag_owner_clause(account_id, owner)
                    _account_clause_i, _account_params_i = _email_tag_account_clause(account_id)
                    uid_vals = [str(e.get("uid") or "") for e in emails if e.get("uid")]
                    mid_vals = [(e.get("message_id") or "").strip() for e in emails if e.get("message_id")]
                    clauses = []
                    params = [folder, *_owner_params_i, *_account_params_i]
                    if uid_vals:
                        clauses.append("uid IN (" + ",".join("?" * len(uid_vals)) + ")")
                        params.extend(uid_vals)
                    if mid_vals:
                        clauses.append("message_id IN (" + ",".join("?" * len(mid_vals)) + ")")
                        params.extend(mid_vals)
                    tag_by_uid = {}
                    tag_by_mid = {}
                    if clauses:
                        rows_i = _ci.execute(
                            f"SELECT uid, message_id, tags, spam_verdict FROM email_tags "
                            f"WHERE folder=? AND {_owner_clause_i} AND {_account_clause_i} AND ({' OR '.join(clauses)})",
                            params,
                        ).fetchall()
                        for uid_i, mid_i, tags_raw_i, spam_i in rows_i:
                            try:
                                tags_i = json.loads(tags_raw_i or "[]")
                            except Exception:
                                tags_i = []
                            if isinstance(tags_i, list):
                                tags_i = _sanitize_visible_email_tags(tags_i)
                            entry_i = {"tags": tags_i if isinstance(tags_i, list) else [], "spam": bool(spam_i)}
                            if uid_i:
                                tag_by_uid[str(uid_i)] = entry_i
                            if mid_i:
                                tag_by_mid[str(mid_i).strip()] = entry_i
                    _ci.close()
                    for e in emails:
                        tag_entry = tag_by_mid.get((e.get("message_id") or "").strip()) or tag_by_uid.get(str(e.get("uid") or ""))
                        if tag_entry:
                            e["tags"] = _sanitize_visible_email_tags(tag_entry.get("tags", []), is_answered=bool(e.get("is_answered")))
                            e["is_spam_verdict"] = tag_entry.get("spam", False)
                except Exception as e:
                    logger.debug(f"email index tag merge skipped: {e}")

                try:
                    import sqlite3 as _sql3c
                    ids = [(e.get("message_id") or "").strip() for e in emails if e.get("message_id")]
                    if ids:
                        _ccal = _sql3c.connect(SCHEDULED_DB)
                        owner_clause, owner_params = _email_cache_owner_clause(owner)
                        ph = ",".join("?" * len(ids))
                        cal_rows = _ccal.execute(
                            f"SELECT message_id, event_uids FROM email_calendar_extractions "
                            f"WHERE message_id IN ({ph}) AND {owner_clause}",
                            (*ids, *owner_params),
                        ).fetchall()
                        _ccal.close()
                        by_mid = {}
                        for mid, raw_uids in cal_rows:
                            try:
                                uids = json.loads(raw_uids or "[]")
                            except Exception:
                                uids = []
                            if isinstance(uids, list):
                                by_mid[(mid or "").strip()] = [str(u).strip() for u in uids if str(u).strip()]
                        for e in emails:
                            event_uids = by_mid.get((e.get("message_id") or "").strip()) or []
                            if event_uids:
                                e["calendar_event_uids"] = event_uids
                except Exception as e:
                    logger.debug(f"email calendar event link attach skipped: {e}")

                _hide_unlinked_calendar_tags(emails)
                if filter_ and filter_.startswith("tag:") and filter_ != "tag:spam":
                    _final_tag = filter_[len("tag:"):].strip().lower().replace("_", "-")
                    emails = [e for e in emails if _final_tag in (e.get("tags") or [])]
                    total = len(emails)

            if has_attachments_only:
                emails = [e for e in emails if e.get("has_attachments")]
                # Total now reflects matches inside the scanned window, not
                # the whole folder — see scan_window above.
                total = len(emails)
                emails = emails[offset:offset + limit]

            _email_attach_thread_fields(owner, account_id, emails)
            # Bulk-attach cached AI summaries by Message-ID so the frontend
            # can show them on hover (avoids a per-card round-trip).
            try:
                ids = [e.get("message_id", "") for e in emails if e.get("message_id")]
                if ids:
                    import sqlite3 as _sql3
                    _c = _sql3.connect(SCHEDULED_DB)
                    placeholders = ",".join("?" * len(ids))
                    owner_clause, owner_params = _email_cache_owner_clause(owner)
                    rows = _c.execute(
                        f"SELECT message_id, summary FROM email_summaries "
                        f"WHERE message_id IN ({placeholders}) AND {owner_clause}",
                        (*ids, *owner_params),
                    ).fetchall()
                    _c.close()
                    by_id = {r[0]: r[1] for r in rows}
                    for e in emails:
                        s = by_id.get(e.get("message_id", ""))
                        if s:
                            e["cached_summary"] = s
            except Exception as _summary_err:
                logger.debug(f"Bulk summary attach skipped: {_summary_err}")

            return {
                "emails": emails,
                "total": total,
                "folder": folder,
                "offset": offset,
                "sync": {
                    "source": "imap",
                    "indexed": len(cached_rows) if uid_list else 0,
                    "updated_at": datetime.utcnow().isoformat() + "Z",
                    **({"mode": folder_sync.mode} if folder_sync is not None else {}),
                },
            }
        except EmailNotConfiguredError:
            # Send-only (SMTP-only) account: there is no inbox to read, so the
            # poll returns an empty list instead of a per-minute error. SMTP
            # send is unaffected.
            return {"emails": [], "total": 0, "folder": folder, "offset": offset}
        except Exception as e:
            conn_ok = False
            logger.error(f"Failed to list emails: {e}")
            detail = str(e).strip()
            return {"emails": [], "total": 0, "error": f"Mail operation failed: {detail[:180]}" if detail else "Mail operation failed"}
        finally:
            if conn:
                _pooled_release(account_id, conn, ok=conn_ok, owner=owner)

    def _related_thread_attachments_sync(
        folder: str,
        account_id: str | None,
        owner: str,
        current_uid: str,
        current_message_id: str,
        in_reply_to: str,
        references: str,
        limit: int = _RELATED_ATTACHMENTS_LIMIT,
    ) -> list[dict]:
        """Return visible attachments from referenced messages in this folder."""
        wanted_ids = _message_id_chain(references, in_reply_to)
        current_mid = (current_message_id or "").strip()
        wanted_ids = [mid for mid in wanted_ids if mid and mid != current_mid]
        if not wanted_ids:
            return []

        related: list[dict] = []
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder, readonly=True)
                # Search newest referenced messages first; cap work so opening
                # a long thread stays bounded.
                for mid in reversed(wanted_ids[-_RELATED_THREAD_IDS_CHECKED:]):
                    if len(related) >= limit:
                        break
                    matches = _search_uids(conn, f'(HEADER Message-ID {_imap_search_quote(mid)})')
                    if not matches:
                        continue
                    for source_uid in reversed(matches[-_RELATED_UIDS_PER_ID:]):
                        if not source_uid or source_uid == str(current_uid):
                            continue
                        raw_source = conn.fetch_message(source_uid)
                        if not raw_source:
                            continue
                        msg = email_mod.message_from_bytes(raw_source)
                        source_from = _decode_header(msg.get("From", ""))
                        source_subject = _decode_header(msg.get("Subject", ""))
                        source_date = msg.get("Date", "")
                        for att in _list_attachments_from_msg(msg):
                            if _is_likely_signature_image_attachment(att):
                                continue
                            enriched = dict(att)
                            enriched.update({
                                "source_uid": source_uid,
                                "source_folder": folder,
                                "source_message_id": (msg.get("Message-ID") or "").strip(),
                                "source_from": source_from,
                                "source_subject": source_subject,
                                "source_date": source_date,
                            })
                            related.append(enriched)
                            if len(related) >= limit:
                                break
        except Exception as e:
            logger.debug(f"related thread attachment lookup failed uid={current_uid}: {e}")
        return related

    @router.get("/list")
    async def list_emails(
        folder: str = Query("INBOX"),
        limit: int = Query(_DEFAULT_PAGE_LIMIT),
        offset: int = Query(0),
        filter: str = Query("all"),  # all, unread, unanswered
        from_addr: str | None = Query(None, alias="from"),
        account_id: str | None = Query(None),
        has_attachments: int = Query(0),
        date_from: str | None = Query(None),
        date_to: str | None = Query(None),
        cached_only: int = Query(0),
        cache_bust: str | None = Query(None, alias="_"),
        refresh: int = Query(0),
        owner: str = Depends(require_email_read),
    ):
        """List emails. Uses a short in-memory cache (_LIST_TTL) + offloads blocking IMAP
        calls to a worker thread so the event loop never stalls."""
        started_at = _time.monotonic()
        for field_name, value in (("date_from", date_from), ("date_to", date_to)):
            if value:
                try:
                    datetime.strptime(value, "%Y-%m-%d")
                except ValueError:
                    raise HTTPException(status_code=400, detail=f"Invalid {field_name}")
        if date_from and date_to and date_from > date_to:
            raise HTTPException(status_code=400, detail="date_from must not be after date_to")
        fixture_result = _fixture_email_list(folder, limit, offset, filter, from_addr, owner, bool(has_attachments))
        if fixture_result is not None:
            return fixture_result
        manual_refresh = bool(refresh)
        if cached_only and not from_addr:
            indexed_emails, indexed_total, indexed_at = _email_index_list(
                owner, account_id, folder, filter, limit, offset, bool(has_attachments),
            )
            if indexed_total:
                _hide_unlinked_calendar_tags(indexed_emails)
                return {
                    "emails": indexed_emails,
                    "total": indexed_total,
                    "folder": folder,
                    "offset": offset,
                    "sync": {
                        "source": "index",
                        "indexed": indexed_total,
                        "updated_at": indexed_at,
                        "cached_only": True,
                    },
                }
            return {
                "emails": [],
                "total": 0,
                "folder": folder,
                "offset": offset,
                "sync": {"source": "index", "cached_only": True},
            }
        _deferred = getattr(_start_poller, '_deferred', None)
        if _deferred:
            await _deferred()
        # SECURITY: include `owner` in the cache key so two users with
        # different account scopes don't share a cached list.
        ck = _list_cache_key(account_id, folder, filter, limit, offset, from_addr or "") + (int(bool(has_attachments)), date_from or "", date_to or "", owner)
        if manual_refresh:
            _invalidate_list_cache(account_id, folder)
            await run_mail(_invalidate_imap_pool, account_id, owner)
        if not cache_bust and not manual_refresh:
            cached = _list_cache_get(ck)
            if cached is not None:
                _schedule_recent_email_warm(cached.get("emails") or [], folder, account_id, owner)
                cached = dict(cached)
                sync_meta = dict(cached.get("sync") or {})
                sync_meta["source"] = "memory_cache"
                cached["sync"] = sync_meta
                elapsed_ms = int((_time.monotonic() - started_at) * 1000)
                if elapsed_ms > 500:
                    logger.info(
                        "email list cache hit slow owner=%s account=%s folder=%s filter=%s limit=%s offset=%s total=%sms",
                        owner, account_id or "", folder, filter, limit, offset, elapsed_ms,
                    )
                return cached
        # Stale-while-revalidate: never block a plain list view on IMAP while
        # we already hold a recent snapshot or a durable index. Serve it now
        # with a `stale` marker and refresh in the background so the next view
        # is warm. Blocking IMAP only remains for a genuine cold start with no
        # snapshot and no indexed rows (e.g. a brand-new account/folder).
        if not manual_refresh and not from_addr and not has_attachments and not (date_from or date_to):
            snapshot = _list_stale_get(ck)
            if snapshot is None:
                try:
                    indexed_emails, indexed_total, indexed_at = _email_index_list(
                        owner, account_id, folder, filter, limit, offset, False,
                    )
                except Exception:
                    indexed_emails, indexed_total, indexed_at = [], 0, None
                if indexed_total:
                    snapshot = {
                        "emails": indexed_emails,
                        "total": indexed_total,
                        "folder": folder,
                        "offset": offset,
                        "sync": {
                            "source": "index",
                            "indexed": indexed_total,
                            "updated_at": indexed_at,
                        },
                    }
            if snapshot is not None:
                payload = dict(snapshot)
                payload["emails"] = list(payload.get("emails") or [])
                _hide_unlinked_calendar_tags(payload["emails"])
                sync_meta = dict(payload.get("sync") or {})
                sync_meta["source"] = "cache_stale" if _list_stale_get(ck) is not None else "index"
                sync_meta["stale"] = True
                payload["sync"] = sync_meta
                _schedule_list_refresh(
                    (folder, limit, offset, filter, account_id, from_addr,
                     bool(has_attachments), owner, True, date_from or "", date_to or ""),
                    ck, folder, account_id, owner,
                )
                return payload
        with _LIST_CACHE_LOCK:
            cache_generation = _LIST_CACHE_GENERATION[0]
        result = await run_mail(
            _list_emails_sync, folder, limit, offset, filter, account_id, from_addr,
            bool(has_attachments), owner, manual_refresh, date_from or "", date_to or "",
        )
        if result and not result.get("error"):
            if offset == 0 and not from_addr and not has_attachments and filter in ("all", "unread", "unanswered", "undone"):
                _record_email_received_events(owner, account_id, folder, result.get("emails") or [])
                _schedule_recent_email_warm(result.get("emails") or [], folder, account_id, owner)
            with _LIST_CACHE_LOCK:
                if cache_generation == _LIST_CACHE_GENERATION[0]:
                    _list_cache_put(ck, result)
        elapsed_ms = int((_time.monotonic() - started_at) * 1000)
        if elapsed_ms > _SLOW_LIST_LOG_MS:
            logger.warning(
                "Slow email list owner=%s account=%s folder=%s filter=%s limit=%s offset=%s cache_bust=%s emails=%s total=%s elapsed=%sms",
                owner, account_id or "", folder, filter, limit, offset, bool(cache_bust),
                len((result or {}).get("emails") or []), (result or {}).get("total"), elapsed_ms,
            )
        return result

    @router.get("/thread")
    def get_email_thread(
        message_id: str | None = Query(None),
        thread_id: str | None = Query(None),
        account_id: str | None = Query(None),
        limit: int = Query(_MAX_PAGE_LIMIT),
        owner: str = Depends(require_email_read),
    ):
        """Every indexed message (headers only) of one conversation, across
        folders, oldest first. Name it by ``thread_id`` (from /list) or by a
        member's ``message_id``. Reads the local index only, no IMAP."""
        if account_id:
            _assert_owns_account(account_id, owner)
        tid = (thread_id or "").strip()
        mid = (message_id or "").strip()
        if not tid and not mid:
            raise HTTPException(400, "message_id or thread_id is required")
        account_key = _account_cache_key(account_id, owner)
        limit = max(1, min(int(limit or _MAX_PAGE_LIMIT), _MAX_PAGE_LIMIT))
        return _email_thread_payload(owner, account_key, tid, mid, limit)

    @router.get("/unread-state")
    async def unread_state(
        folder: str = Query("INBOX"),
        account_id: str | None = Query(None),
        owner: str = Depends(require_email_read),
    ):
        """Cheap unread summary for notification dots.

        Reads the local message index first so periodic UI polling does not
        trigger Gmail SEARCH/LIST round-trips. If no local index exists for the
        account/folder yet, do one tiny IMAP fallback and then cache naturally
        through the list path.
        """
        fixture_result = _fixture_email_list(folder, 1, 0, "unread", None, owner)
        if fixture_result is not None:
            return {
                "unread_count": int(fixture_result.get("total") or 0),
                "max_uid": max([int(e.get("uid") or 0) for e in _fixture_email_rows(owner)] or [0]),
                "folder": folder,
                "sync": {"source": "local"},
            }
        try:
            account_key = _account_cache_key(account_id, owner)
            conn = _sql3.connect(SCHEDULED_DB)
            try:
                row = conn.execute(
                    """
                    SELECT COUNT(*),
                           MAX(CASE WHEN uid GLOB '[0-9]*' THEN CAST(uid AS INTEGER) ELSE 0 END),
                           MAX(updated_at)
                    FROM email_message_index
                    WHERE owner=? AND account_key=? AND folder=?
                      AND (flags IS NULL OR instr(flags, '\\Seen') = 0)
                    """,
                    (owner or "", account_key, folder),
                ).fetchone()
                total_row = conn.execute(
                    "SELECT COUNT(*), MAX(updated_at) FROM email_message_index WHERE owner=? AND account_key=? AND folder=?",
                    (owner or "", account_key, folder),
                ).fetchone()
            finally:
                conn.close()
            indexed_total = int((total_row or [0])[0] or 0)
            if indexed_total:
                return {
                    "unread_count": int((row or [0])[0] or 0),
                    "max_uid": int((row or [0, 0])[1] or 0),
                    "folder": folder,
                    "sync": {
                        "source": "index",
                        "indexed": indexed_total,
                        "updated_at": (total_row or [None, None])[1],
                    },
                }
        except Exception:
            logger.debug("unread-state index lookup skipped", exc_info=True)

        result = await run_mail(
            _list_emails_sync, folder, 1, 0, "unread", account_id, None, False, owner,
        )
        emails = (result or {}).get("emails") or []
        max_uid = 0
        if emails:
            try:
                max_uid = max(int(e.get("uid") or 0) for e in emails)
            except Exception:
                max_uid = 0
        return {
            "unread_count": int((result or {}).get("total") or len(emails) or 0),
            "max_uid": max_uid,
            "folder": folder,
            "sync": {"source": "imap_fallback"},
        }

    @router.post("/{uid}/unflag-spam")
    async def unflag_spam(uid: str, owner: str = Depends(require_email_browser_session)):
        """User override — mark email as not spam."""
        try:
            owner_clause, owner_params = _email_tag_owner_clause(None, owner)
            _c = _sql3.connect(SCHEDULED_DB)
            _c.execute(
                f"UPDATE email_tags SET spam_verdict=0, spam_reason='' WHERE uid=? AND {owner_clause}",
                [uid, *owner_params],
            )
            _c.commit()
            _c.close()
            return {"ok": True}
        except Exception as e:
            logger.error(f"unflag-spam failed: {e}")
            return {"ok": False, "error": "Mail operation failed"}

    def _unsubscribe_spam_cache(owner: str, account_id: str | None, folder: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        try:
            conn = _sql3.connect(SCHEDULED_DB)
            try:
                owner_clause, owner_params = _email_tag_owner_clause(account_id, owner)
                account_clause, account_params = _email_tag_account_clause(account_id)
                rows = conn.execute(
                    "SELECT uid, message_id, spam_verdict, spam_reason FROM email_tags "
                    "WHERE folder=? AND "
                    f"{owner_clause} AND {account_clause}",
                    (folder, *owner_params, *account_params),
                ).fetchall()
            finally:
                conn.close()
            for uid, message_id, spam_verdict, spam_reason in rows:
                payload = {"spam": bool(spam_verdict), "reason": spam_reason or ""}
                if uid:
                    out[str(uid)] = payload
                if message_id:
                    out[str(message_id).strip()] = payload
        except Exception:
            logger.debug("unsubscribe spam cache lookup skipped", exc_info=True)
        return out

    def _scan_unsubscribe_candidates_sync(folder: str, account_id: str | None, owner: str, limit: int, max_scan: int) -> dict:
        folder = folder or "INBOX"
        limit = max(1, min(int(limit or _UNSUBSCRIBE_DEFAULT_LIMIT), _UNSUBSCRIBE_MAX_LIMIT))
        requested_max_scan = int(max_scan or 0)
        # A synchronous request cannot safely inspect an unbounded mailbox:
        # Gmail, in particular, can take minutes to search/fetch old headers.
        # Keep the normal review responsive while allowing callers to request
        # a larger bounded page explicitly.
        max_scan = max(limit, min(requested_max_scan or _UNSUBSCRIBE_MAX_SCAN, _UNSUBSCRIBE_MAX_SCAN))
        spam_cache = _unsubscribe_spam_cache(owner, account_id, folder)
        candidates: list[dict] = []
        with _imap(account_id, owner=owner) as conn:
            if conn.try_select(folder, readonly=True) is None:
                return {"success": False, "error": f"Folder not found: {folder}", "candidates": []}
            all_uids = _search_uids(conn, "ALL")
            if all_uids is None:
                return {"success": False, "error": "Failed to search email headers", "candidates": []}
            if not all_uids:
                return {"success": True, "candidates": [], "total": 0, "scanned": 0, "folder": folder}
            uids = []
            for raw_uid in all_uids:
                try:
                    uids.append(int(raw_uid))
                except Exception:
                    continue
            uids = sorted(uids, reverse=True)
            if max_scan is not None:
                uids = uids[:max_scan]
            if not uids:
                return {"success": True, "candidates": [], "total": 0, "scanned": 0, "folder": folder}
            fetch_records: list[tuple[str, bytes | None]] = []
            fetched_any = False
            for start in range(0, len(uids), 100):
                batch_uids = uids[start:start + _UNSUBSCRIBE_FETCH_BATCH]
                try:
                    batch = _fetch_uids(conn, batch_uids, ["UID", "RFC822.HEADER"])
                except Exception:
                    batch = None
                if batch is not None:
                    fetched_any = True
                    fetch_records.extend((u, _fetch_item(d, b"RFC822.HEADER")) for u, d in batch.items())
                    continue
                # Some providers reject multi-UID FETCH even though a
                # single-UID FETCH works. Keep the bounded scan useful instead
                # of turning that provider quirk into a total error.
                for uid in batch_uids:
                    try:
                        single = _fetch_uids(conn, [uid], ["UID", "RFC822.HEADER"])
                    except Exception:
                        single = None
                    if single is not None:
                        fetched_any = True
                        fetch_records.extend((u, _fetch_item(d, b"RFC822.HEADER")) for u, d in single.items())
            if not fetched_any:
                return {"success": False, "error": "Failed to fetch email headers", "candidates": []}
        for uid, raw_header in fetch_records:
            if not uid:
                continue
            try:
                msg = email_mod.message_from_bytes(raw_header or b"")
            except Exception:
                continue
            mid = (msg.get("Message-ID") or "").strip()
            spam_info = spam_cache.get(uid) or (spam_cache.get(mid) if mid else None) or {}
            candidate = _email_unsubscribe_candidate_from_msg(msg, uid, folder, spam_cached=spam_info)
            if candidate:
                candidates.append(candidate)
        def _uid_sort_value(candidate: dict) -> int:
            try:
                return int(candidate.get("uid") or 0)
            except Exception:
                return 0
        raw_total = len(candidates)
        candidates = _dedupe_unsubscribe_candidates(candidates)
        candidates.sort(key=lambda c: (int(c.get("score") or 0), int(c.get("duplicate_count") or 1), _uid_sort_value(c)), reverse=True)
        return {
            "success": True,
            "candidates": candidates[:limit],
            "total": len(candidates),
            "raw_total": raw_total,
            "scanned": len(uids),
            "scan_mode": "bounded",
            "has_more": bool(len(uids) >= max_scan),
            "folder": folder,
            "account_id": account_id or "",
        }

    def _unsubscribe_sender_uids_sync(
        folder: str,
        account_id: str | None,
        owner: str,
        sender: str,
    ) -> list[str]:
        """Find every source-folder message from a sender with List-Unsubscribe.

        This is deliberately stricter than a sender-only cleanup: a normal
        message from the same address must not be moved just because one
        newsletter from that sender was unsubscribed.
        """
        _, sender_addr = email.utils.parseaddr(str(sender or ""))
        sender_key = (sender_addr or str(sender or "")).strip().lower()
        if not sender_key:
            return []
        found: list[str] = []
        with _imap(account_id, owner=owner) as conn:
            if conn.try_select(folder, readonly=True) is None:
                return []
            # Restrict the server-side search to this sender before fetching
            # headers. Searching ALL and then fetching the whole mailbox made
            # sender cleanup unnecessarily slow for large inboxes.
            sender_uids = _search_uids(conn, f'FROM {_imap_search_quote(sender_key)}')
            if not sender_uids:
                return []
            raw_uids = []
            for raw_uid in sender_uids:
                try:
                    raw_uids.append(int(raw_uid))
                except Exception:
                    continue
            # Keep each FETCH reasonably sized for IMAP servers with strict
            # command-line limits while still scanning the whole folder.
            for start in range(0, len(raw_uids), 200):
                batch = _fetch_uids(conn, raw_uids[start:start + _UNSUBSCRIBE_UID_BATCH], ["UID", "RFC822.HEADER"])
                if batch is None:
                    continue
                for uid, data in batch.items():
                    raw_header = _fetch_item(data, b"RFC822.HEADER")
                    if not uid or not raw_header:
                        continue
                    try:
                        msg = email_mod.message_from_bytes(raw_header)
                    except Exception:
                        continue
                    candidate = _email_unsubscribe_candidate_from_msg(msg, uid, folder)
                    if candidate and str(candidate.get("from_address") or "").strip().lower() == sender_key:
                        found.append(uid)
        return found

    @router.get("/unsubscribe/scan")
    async def scan_unsubscribe_candidates(
        folder: str = Query("INBOX"),
        account_id: str | None = Query(None),
        limit: int = Query(_UNSUBSCRIBE_DEFAULT_LIMIT),
        max_scan: int = Query(500),
        owner: str = Depends(require_email_read),
    ):
        """Review-only scan for spam/newsletter unsubscribe candidates."""
        if account_id:
            _assert_owns_account(account_id, owner)
        if _fixture_email_enabled():
            return {"success": True, "candidates": [], "total": 0, "scanned": 0, "folder": folder, "sync": {"source": "local"}}
        try:
            return await run_mail(_scan_unsubscribe_candidates_sync, folder, account_id, owner, limit, max_scan)
        except Exception as e:
            logger.error(f"unsubscribe scan failed: {e}")
            return {"success": False, "error": "Mail operation failed", "candidates": []}

    @router.post("/unsubscribe/execute")
    @on_mail_thread
    def execute_unsubscribe(data: dict, owner: str = Depends(require_email_browser_session)):
        """Execute an approved unsubscribe action.

        First implementation supports mailto List-Unsubscribe only. The message
        header is re-read server-side; client-supplied addresses are not trusted.
        """
        uid = str((data or {}).get("uid") or "").strip()
        folder = str((data or {}).get("folder") or "INBOX").strip() or "INBOX"
        account_id = (data or {}).get("account_id") or None
        method_index = int((data or {}).get("method_index") or 0)
        move_to_spam = bool((data or {}).get("move_to_spam"))
        if not uid:
            raise HTTPException(400, "Missing uid")
        if account_id:
            _assert_owns_account(account_id, owner)
        try:
            with _imap(account_id, owner=owner) as conn:
                if conn.try_select(folder, readonly=True) is None:
                    return {"success": False, "error": f"Folder not found: {folder}"}
                header_data = _fetch_uids(conn, [uid], ["UID", "RFC822.HEADER"])
            if not header_data:
                return {"success": False, "error": "Email not found"}
            raw_header = b""
            for data in header_data.values():
                raw_header = _fetch_item(data, b"RFC822.HEADER") or b""
                break
            msg = email_mod.message_from_bytes(raw_header)
            candidate = _email_unsubscribe_candidate_from_msg(msg, uid, folder)
            if not candidate:
                return {"success": False, "error": "No unsubscribe header found for this email"}
            methods = [m for m in (candidate.get("methods") or []) if m.get("kind") == "mailto" and m.get("executable")]
            if not methods:
                return {"success": False, "error": "This email only has web unsubscribe links; open manually for now", "candidate": candidate}
            method = methods[method_index] if 0 <= method_index < len(methods) else methods[0]
            target = str(method.get("target") or "").strip()
            if not target or "\r" in target or "\n" in target:
                return {"success": False, "error": "Invalid unsubscribe address"}
            cfg = _resolve_send_config(account_id, owner=owner)
            subject = str(method.get("subject") or "unsubscribe")[:200]
            body = str(method.get("body") or "unsubscribe")[:1000]
            # Same builder and Message-ID domain as /send: structured address
            # headers, a CR/LF-safe subject, and the sender's own domain.
            msg_out = _mime_build_outbound(
                from_header=(cfg.get("display_name") or "", cfg["from_address"]),
                to=target,
                subject=subject,
                date=email.utils.formatdate(localtime=False),
                text=body or "unsubscribe",
            )
            msg_out["Message-ID"] = _mime_message_id_for(cfg["from_address"])
            _apply_odysseus_headers(msg_out, "unsubscribe", uid)
            _send_smtp_message(cfg, cfg["from_address"], [target], msg_out.as_string())
            moved = False
            deleted = False
            delete_error = ""
            if move_to_spam:
                try:
                    with _imap(account_id, owner=owner) as conn:
                        conn.try_select(folder)
                        moved = _move_email_message(conn, uid, "Junk", role="junk")
                    if moved:
                        _index_delete(owner, account_id, folder, uid)
                        _invalidate_list_cache(account_id)
                except Exception:
                    logger.debug("unsubscribe move-to-spam skipped", exc_info=True)
            else:
                # A successful unsubscribe should not be rediscovered on the
                # next scan. Keep the message in Trash when possible, with the
                # same permanent-delete fallback used by the normal delete API.
                try:
                    with _imap(account_id, owner=owner) as conn:
                        conn.try_select(folder)
                        deleted = _move_email_message(conn, uid, "Trash", role="trash")
                        if not deleted:
                            deleted = _uid_exists(conn, uid) and conn.delete_uids([uid])
                    if deleted:
                        _index_delete(owner, account_id, folder, uid)
                        _invalidate_list_cache(account_id)
                except Exception as exc:
                    delete_error = "Email was unsubscribed but could not be moved to Trash"
                    logger.debug("unsubscribe delete skipped uid=%s: %s", uid, exc, exc_info=True)
            return {
                "success": True,
                "method": method,
                "candidate": candidate,
                "moved_to_spam": moved,
                "deleted": deleted,
                **({"delete_error": delete_error} if delete_error else {}),
            }
        except ValueError as e:
            from core.log_safety import sanitize_log_text
            logger.warning("unsubscribe execute rejected uid=%s (%s): %s", sanitize_log_text(uid), type(e).__name__, sanitize_log_text(e))
            return {"success": False, "error": "Invalid unsubscribe request"}
        except Exception as e:
            from core.log_safety import sanitize_log_text
            logger.error("unsubscribe execute failed uid=%s (%s): %s", sanitize_log_text(uid), type(e).__name__, sanitize_log_text(e))
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/unsubscribe/cleanup")
    @on_mail_thread
    def cleanup_unsubscribe_candidates(data: dict, owner: str = Depends(require_email_browser_session)):
        """Move reviewed unsubscribe candidates to Junk, Trash, or both."""
        folder = str((data or {}).get("folder") or "INBOX").strip() or "INBOX"
        account_id = (data or {}).get("account_id") or None
        action = str((data or {}).get("action") or "").strip().lower()
        raw_uids = (data or {}).get("uids") or []
        scope = str((data or {}).get("scope") or "").strip().lower()
        sender = str((data or {}).get("sender") or "").strip()
        if action not in {"junk", "delete", "junk_delete"}:
            raise HTTPException(400, "Unsupported cleanup action")
        if account_id:
            _assert_owns_account(account_id, owner)
        uids: list[str] = []
        seen = set()
        for raw_uid in raw_uids:
            uid = str(raw_uid or "").strip()
            if not uid or uid in seen:
                continue
            if not uid.isdigit():
                continue
            seen.add(uid)
            uids.append(uid)
        if scope == "sender_unsubscribe":
            if not sender:
                raise HTTPException(400, "Missing sender for sender unsubscribe cleanup")
            try:
                sender_uids = _unsubscribe_sender_uids_sync(folder, account_id, owner, sender)
            except Exception:
                logger.debug("sender unsubscribe scan failed", exc_info=True)
                sender_uids = []
            for uid in sender_uids:
                if uid not in seen:
                    seen.add(uid)
                    uids.append(uid)
        if not uids:
            if scope == "sender_unsubscribe":
                return {
                    "success": True,
                    "action": action,
                    "changed": 0,
                    "failed": 0,
                    "cleaned_uids": [],
                }
            return {"success": False, "error": "No email UIDs provided", "changed": 0, "failed": 0}
        role = "junk" if action in {"junk", "junk_delete"} else "trash"
        target = "Junk" if action in {"junk", "junk_delete"} else "Trash"
        changed = 0
        failed = 0
        cleaned_uids: list[str] = []
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder)
                for uid in uids:
                    try:
                        moved = (
                            _copy_and_delete_email_message(conn, uid, target, role=role)
                            if action == "junk_delete"
                            else _move_email_message(conn, uid, target, role=role)
                        )
                        if moved:
                            changed += 1
                            cleaned_uids.append(uid)
                            _index_delete(owner, account_id, folder, uid)
                        else:
                            failed += 1
                    except Exception:
                        failed += 1
                        logger.debug("unsubscribe cleanup failed for uid=%s", uid, exc_info=True)
            if changed:
                _invalidate_list_cache(account_id)
            return {
                "success": True,
                "action": action,
                "changed": changed,
                "failed": failed,
                "cleaned_uids": cleaned_uids,
            }
        except Exception as e:
            logger.error(f"unsubscribe cleanup failed: {e}")
            return {
                "success": False,
                "error": "Mail operation failed",
                "changed": changed,
                "failed": failed,
                "cleaned_uids": cleaned_uids,
            }

    @router.get("/contacts")
    async def list_contacts(
        q: str = Query(""),
        limit: int = Query(_CONTACTS_PAGE_SIZE),
        owner: str = Depends(require_email_read),
    ):
        """Distinct name/address pairs aggregated from the email_tags table
        — used by the from-sender sidebar's autocomplete to convert typed
        names into chips. Backed by the AI-classification cache so it's a
        cheap SQL read; people you've never received a tagged email from
        won't appear yet."""
        ql = (q or "").strip().lower()
        try:
            conn = _sql3.connect(SCHEDULED_DB)
            owner_clause, owner_params = _email_tag_owner_clause(None, owner)
            rows = conn.execute(
                f"SELECT sender FROM email_tags WHERE sender IS NOT NULL AND sender != '' AND {owner_clause}",
                owner_params,
            ).fetchall()
            conn.close()
            seen = {}
            for (s,) in rows:
                try:
                    name, addr = email.utils.parseaddr(s or "")
                except Exception:
                    continue
                if not addr:
                    continue
                addr_l = addr.lower()
                if ql and ql not in (name or "").lower() and ql not in addr_l:
                    continue
                if addr_l in seen:
                    continue
                seen[addr_l] = {"name": (name or addr).strip(), "address": addr}
            items = list(seen.values())
            # Prefer entries whose name starts with the query, then alphabetical.
            items.sort(key=lambda c: (
                0 if ql and (c["name"] or "").lower().startswith(ql) else 1,
                (c["name"] or c["address"]).lower(),
            ))
            return {"contacts": items[: max(1, int(limit))]}
        except Exception as e:
            logger.error(f"contacts list failed: {e}")
            return {"contacts": [], "error": "Mail operation failed"}

    @router.get("/search")
    @on_mail_thread
    def search_emails(
        q: str = Query(""),
        folder: str = Query("INBOX"),
        limit: int = Query(_DEFAULT_PAGE_LIMIT),
        account_id: str | None = Query(None),
        local_only: bool = Query(False),
        scope: str = Query("all"),
        owner: str = Depends(require_email_read),
    ):
        """Search emails server-side via IMAP SEARCH. Matches subject, from, or body text.

        When the caller asks for INBOX and the account has an "All Mail"
        folder (Gmail does), we transparently swap to All Mail so the
        search surfaces archived / labelled emails too. Plain IMAP
        accounts fall back to whatever folder the caller specified."""
        with _LIST_CACHE_LOCK:
            index_generation = _LIST_CACHE_GENERATION[0]
        if not q or len(q) < _MIN_SEARCH_CHARS:
            return {"emails": [], "total": 0, "query": q}
        # CRLF in q would terminate the IMAP command early — reject defensively.
        if "\r" in q or "\n" in q:
            raise HTTPException(400, "Invalid query")
        global_search = (scope or "all").lower() != "folder"
        fixture_result = _fixture_email_list(
            "all" if global_search else folder,
            limit,
            0,
            "all",
            None,
            owner,
            False,
            query=q,
        )
        if fixture_result is not None:
            return {
                "emails": fixture_result.get("emails") or [],
                "total": fixture_result.get("total") or 0,
                "query": q,
                "folder": folder,
                "source": "local",
                "sync": fixture_result.get("sync") or {"source": "local"},
            }
        indexed_response = None
        try:
            indexed_emails, indexed_total, indexed_at = _email_index_search(owner, account_id, folder, q, limit, global_search=global_search)
            indexed_response = {
                "emails": indexed_emails,
                "total": indexed_total,
                "query": q,
                "folder": folder,
                "source": "index",
                "sync": {
                    "source": "index",
                    "updated_at": indexed_at,
                },
            }
            if local_only:
                return indexed_response

            with _imap(account_id, owner=owner) as conn:
                # If the user asked for INBOX, try to upgrade to All Mail —
                # one folder == every email on Gmail-class servers.
                effective_folder = folder
                if global_search and (folder or "").upper() == "INBOX":
                    try:
                        for flags, name in conn.folders():
                            flag_text = " ".join(flags).lower()
                            if "\\all" in flag_text or "all mail" in name.lower():
                                effective_folder = name
                                break
                    except Exception:
                        pass
                select_info = conn.try_select(effective_folder, readonly=True)
                if select_info is None:
                    resolved_folder = _resolve_mail_folder(conn, effective_folder, role=_mail_folder_role_hint(effective_folder))
                    if resolved_folder != effective_folder:
                        retry_info = conn.try_select(resolved_folder, readonly=True)
                        if retry_info is not None:
                            effective_folder = resolved_folder
                            select_info = retry_info
                if select_info is None:
                    return {"emails": [], "total": 0, "query": q, "folder": effective_folder, "error": f"Folder not found: {effective_folder}"}
                if _note_folder_uidvalidity(select_info, owner, account_id, effective_folder):
                    with _LIST_CACHE_LOCK:
                        index_generation = _LIST_CACHE_GENERATION[0]

                found_uids = _email_imap_search(conn, q)
                if not found_uids:
                    if indexed_response and indexed_response.get("emails"):
                        indexed_response["fallback"] = True
                        indexed_response["source"] = "index"
                        indexed_response["sync"] = {
                            **(indexed_response.get("sync") or {}),
                            "fallback_reason": "imap_empty" if found_uids is not None else "imap_search_failed",
                        }
                        return indexed_response
                    return {
                        "emails": [],
                        "total": 0,
                        "query": q,
                        "folder": effective_folder,
                        "source": "imap",
                        "sync": {
                            "source": "imap",
                            "updated_at": datetime.utcnow().isoformat() + "Z",
                        },
                        **({"error": "The mail server refused the search"} if found_uids is None else {}),
                    }

                total = len(found_uids)
                uid_order = list(reversed(found_uids))[:limit]
                cached_rows = _email_index_rows(owner, account_id, effective_folder, uid_order)
                emails = []
                fetched_emails = []
                failed_fetches = 0
                for uid in uid_order:
                    cached = cached_rows.get(uid)
                    if cached:
                        item = dict(cached)
                        item["folder"] = effective_folder
                        emails.append(item)
                        continue
                    try:
                        fetched = _fetch_uids(conn, [uid], ["UID", "FLAGS", "RFC822.HEADER"])
                        if fetched is None:
                            failed_fetches += 1
                            continue
                        parsed = None
                        for uid_key, data in fetched.items():
                            parsed = _parse_email_list_record(uid_key, data)
                            if parsed:
                                break
                        if not parsed:
                            continue
                        parsed["folder"] = effective_folder
                        emails.append(parsed)
                        fetched_emails.append(parsed)
                    except (imaplib.IMAP4.abort, OSError):
                        # The connection is unusable: report the failure (or
                        # the index's matches) below instead of waiting for
                        # every remaining message to time out too.
                        raise
                    except Exception as e:
                        failed_fetches += 1
                        logger.warning(f"Error parsing search result {uid}: {e}")
                        continue
                with _LIST_CACHE_LOCK:
                    if index_generation == _LIST_CACHE_GENERATION[0]:
                        _email_index_upsert(owner, account_id, effective_folder, fetched_emails)
                if failed_fetches and not emails:
                    raise RuntimeError(f"none of the {total} matching messages could be loaded")
                _email_attach_thread_fields(owner, account_id, emails)

                return {
                    "emails": emails,
                    "total": total,
                    "query": q,
                    "folder": effective_folder,
                    "source": "imap",
                    "sync": {
                        "source": "imap",
                        "updated_at": datetime.utcnow().isoformat() + "Z",
                    },
                }
        except Exception as e:
            logger.error(f"Search failed: {e}")
            if indexed_response and indexed_response.get("emails"):
                indexed_response["fallback"] = True
                return indexed_response
            return {"emails": [], "total": 0, "error": "Mail operation failed"}

    def _read_email_sync(uid, folder, account_id, owner, mark_seen=False, full=False):
        """Sync IMAP read — wrapped in run_mail by the async handler.

        The normal reader path fetches the headers plus a bounded body prefix.
        That avoids downloading multi-megabyte attachments just to open a
        message. Full-message fetch remains available for flows that need
        attachment metadata immediately, such as forwarding.

        `mark_seen` defaults to False because it mutates provider state: it
        selects the mailbox read-write and issues a STORE. Only a foreground
        open should ask for it, and it has to ask explicitly.

        A failed \\Seen transition is reported as `mark_seen_failed` on an
        otherwise normal response, never as an error. The body has already been
        fetched at that point, so refusing to return it would turn a cosmetic
        flag failure into an unreadable message.
        """
        import time as _t
        _t0 = _t.monotonic()
        raw = None
        preview_bytes = _PREVIEW_BYTES
        body_truncated = False
        _t_select = 0.0
        _t_fetch = 0.0
        mark_seen_failed = False
        try:
            with _imap(account_id, owner=owner) as conn:
                # A foreground open owns both the body fetch and the \Seen
                # transition. Keep them on one read-write IMAP selection so the
                # route never schedules a second connection that can race the
                # response. Prefetch/read-only callers retain BODY.PEEK and a
                # read-only mailbox selection.
                selected_folder = folder
                try:
                    select_info = conn.try_select(folder, readonly=not mark_seen)
                    if select_info is None:
                        resolved_folder = _resolve_mail_folder(
                            conn, folder, role=_mail_folder_role_hint(folder)
                        )
                        if resolved_folder != folder:
                            selected_folder = resolved_folder
                            select_info = conn.try_select(
                                resolved_folder, readonly=not mark_seen
                            )
                        if select_info is None:
                            return {"error": f"Could not open email folder: {folder}"}
                except Exception as select_exc:
                    if not mark_seen:
                        raise
                    # Read-only mailboxes (shared archives, some provider
                    # folders) reject a read-write SELECT. Serve the message
                    # read-only and report the flag failure.
                    logger.warning(
                        f"read-write SELECT rejected for {folder!r}; "
                        f"serving read-only without \\Seen: {select_exc}"
                    )
                    select_info = conn.try_select(folder, readonly=True)
                    if select_info is None:
                        return {"error": f"Could not open email folder: {folder}"}
                    selected_folder = folder
                    mark_seen_failed = True
                _note_folder_uidvalidity(select_info, owner, account_id, selected_folder)
                _t_select = _t.monotonic() - _t0
                preview_items = ["BODY.PEEK[HEADER]", f"BODY.PEEK[TEXT]<0.{preview_bytes}>"]
                # BODYSTRUCTURE and the size come with the preview, so a body
                # the preview cuts short can be completed part by part.
                fetch_items = ["BODY.PEEK[]"] if full else ["BODYSTRUCTURE", "RFC822.SIZE", *preview_items]
                fetched = _fetch_uids(conn, [uid], fetch_items)
                if fetched is None and not full:
                    # A server that refuses BODYSTRUCTURE still gets the preview.
                    fetched = _fetch_uids(conn, [uid], preview_items)
                _t_fetch = _t.monotonic() - _t0
                if fetched is None:
                    return {"error": f"Email UID {uid} not found"}
                message_data = fetched.get(_uid_key(uid))
                if message_data is None:
                    raise _MessageMissing(f"Email UID {uid} not in folder")
                if full:
                    raw = _fetch_item(message_data, b"BODY[]")
                    if not isinstance(raw, bytes):
                        raise _MessageMissing(f"Email UID {uid} has no body")
                else:
                    header_part = b""
                    text_part = b""
                    for key, payload in message_data.items():
                        key_up = key.upper() if isinstance(key, bytes) else b""
                        if not isinstance(payload, bytes):
                            continue
                        if key_up.startswith(b"BODY[HEADER]"):
                            header_part = payload
                        elif key_up.startswith(b"BODY[TEXT]"):
                            text_part = payload
                    raw = header_part + b"\r\n" + text_part
                    total_size = _fetch_item(message_data, b"RFC822.SIZE")
                    preview_cut = len(text_part) >= preview_bytes and not (
                        isinstance(total_size, int) and len(header_part) + len(text_part) >= total_size
                    )
                    if preview_cut:
                        # The preview stopped mid-message: fetch just the
                        # parts the body is read from (BODY.PEEK[section]).
                        body_truncated = True
                        structure = _fetch_item(message_data, b"BODYSTRUCTURE")
                        if structure is not None and header_part:
                            try:
                                raw, body_truncated = _reader_message_from_structure(
                                    conn, uid, structure, header_part,
                                )
                            except (imaplib.IMAP4.abort, OSError):
                                raise
                            except Exception as exc:  # Unsupported or an odd reply
                                logger.debug("reader part fetch skipped for uid=%s: %s", uid, exc)

                # Parse the fetched payload before mutating provider state. If
                # the message is malformed enough that the reader cannot build
                # a response, the caller gets an error while the message stays
                # unread instead of receiving a false optimistic rollback.
                msg = email_mod.message_from_bytes(raw)

                subject = _decode_header(msg.get("Subject", "(no subject)"))
                sender = _decode_header(msg.get("From", "unknown"))
                to = _decode_header(msg.get("To", ""))
                cc = _decode_header(msg.get("Cc", ""))
                date_str = msg.get("Date", "")
                message_id = msg.get("Message-ID", "")
                in_reply_to = msg.get("In-Reply-To", "")
                references = msg.get("References", "")
                body = _extract_text(msg)
                body_html = _extract_html(msg)

                sender_name, sender_addr = email.utils.parseaddr(sender)
                parsed_date = email.utils.parsedate_to_datetime(date_str) if date_str else None
                attachments = _list_attachments_from_msg(msg) if full else (_email_attachment_meta_cache_get(owner, account_id, folder, uid) or [])

                if mark_seen and not mark_seen_failed:
                    if conn.try_store([uid], ["\\Seen"], add=True) is None:
                        # Report, don't raise. The parsed body below is still a
                        # valid response; only the flag claim is untrue.
                        logger.warning(
                            f"IMAP STORE \\Seen failed for UID {uid} in {folder!r}: NO"
                        )
                        mark_seen_failed = True

            # Only record the local flag transition when the provider actually
            # accepted it, so the index and list cache cannot drift ahead of
            # the mailbox.
            if mark_seen and not mark_seen_failed:
                _index_update_flags(owner, account_id, folder, uid, "\\Seen", True)

            related_attachments = []
            if full and not _has_visible_attachments(msg):
                related_attachments = _related_thread_attachments_sync(
                    folder,
                    account_id,
                    owner,
                    uid,
                    message_id,
                    in_reply_to,
                    references,
                )
            if attachments:
                _email_attachment_meta_cache_put(owner, account_id, folder, uid, message_id, attachments)

            _t_total = _t.monotonic() - _t0
            if _t_total > _SLOW_READ_LOG_SECONDS:
                logger.warning(
                    f"Slow email read uid={uid} folder={folder} "
                    f"select={_t_select*1000:.0f}ms fetch={_t_fetch*1000:.0f}ms "
                    f"size={len(raw)} full={full} total={_t_total*1000:.0f}ms"
                )

            # Look up cached summary, AI reply, and LLM-detected boundaries
            # by Message-ID
            cached_summary = None
            cached_ai_reply = None
            cached_boundaries = None
            try:
                import sqlite3 as _sql3
                _c = _sql3.connect(SCHEDULED_DB)
                owner_clause, owner_params = _email_cache_owner_clause(owner)
                _row = _c.execute(
                    f"SELECT summary FROM email_summaries WHERE message_id = ? AND {owner_clause}",
                    (message_id.strip(), *owner_params),
                ).fetchone()
                if _row:
                    cached_summary = _row[0]
                _row2 = _c.execute(
                    f"SELECT reply FROM email_ai_replies WHERE message_id = ? AND {owner_clause}",
                    (message_id.strip(), *owner_params),
                ).fetchone()
                if _row2:
                    cached_ai_reply = _extract_reply(_row2[0] or "")
                _row3 = _c.execute(
                    "SELECT sig_start, quote_start, turns_json FROM email_boundaries WHERE message_id = ?",
                    (message_id.strip(),),
                ).fetchone()
                cached_turns = None
                cached_sender_sig = None
                # Look up a per-sender cached signature (built by the
                # `learn_sender_signatures` action). Used by the renderer
                # to fold sigs consistently from the same address.
                try:
                    if sender_addr:
                        _rs = _c.execute(
                            f"SELECT signature_text FROM sender_signatures "
                            f"WHERE from_address = ? AND {owner_clause}",
                            (sender_addr.lower().strip(), *owner_params),
                        ).fetchone()
                        if _rs and _rs[0]:
                            cached_sender_sig = _rs[0]
                except Exception:
                    pass
                if _row3:
                    cached_boundaries = {"sig_start": _row3[0], "quote_start": _row3[1]}
                    if _row3[2]:
                        try:
                            from src.email_thread_parser import THREAD_PARSER_VERSION
                            _parsed = json.loads(_row3[2])
                            # Versioned envelope: {"v": N, "turns": [...]}.
                            # Anything else (bare list from older code, wrong
                            # version) is treated as a cache miss so the
                            # on-the-fly parser re-runs and the next write
                            # warms the cache with the current shape.
                            if (
                                isinstance(_parsed, dict)
                                and _parsed.get("v") == THREAD_PARSER_VERSION
                                and isinstance(_parsed.get("turns"), list)
                            ):
                                cached_turns = _parsed["turns"]
                        except Exception:
                            cached_turns = None
                _c.close()
            except Exception:
                pass

            # If no cached turns, parse on-the-fly so the client never has
            # to do the heavy lifting. Cheap on a 50KB body, free for short
            # ones. The background task warms the cache for next reads.
            if cached_turns is None:
                try:
                    from src.email_thread_parser import parse_thread
                    cached_turns = parse_thread(body_html, body)
                except Exception as _pe:
                    logger.debug(f"thread parse on read failed: {_pe}")
                    cached_turns = None

            return {
                "uid": uid,
                "folder": folder,
                "message_id": message_id.strip(),
                "subject": subject,
                "from_name": sender_name or sender_addr,
                "from_address": sender_addr,
                "to": to,
                "cc": cc,
                "date": parsed_date.isoformat() if parsed_date else "",
                "in_reply_to": in_reply_to.strip(),
                "references": references.strip(),
                "body": body,
                "body_html": body_html,
                "attachments": attachments,
                "attachments_deferred": not full and not attachments,
                # The body was cut at the reader's size guard.
                "body_truncated": body_truncated,
                "related_attachments": related_attachments,
                "attachment_version": EMAIL_READ_ATTACHMENT_VERSION,
                "cached_summary": cached_summary,
                "cached_ai_reply": cached_ai_reply,
                "boundaries": cached_boundaries,
                "thread_turns": cached_turns,
                "sender_signature": cached_sender_sig,
                # Per-request, not part of the message: the route strips this
                # before caching so a one-off flag failure is never replayed to
                # later readers.
                "mark_seen_failed": mark_seen_failed,
            }
        except Exception as e:
            logger.error(f"Failed to read email {uid}: {e}")
            return {"error": "Mail operation failed"}

    def _mark_email_seen_sync(uid, folder, account_id, owner):
        """Synchronously mark a cached email seen and report success."""
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder, readonly=False)
                if conn.try_store([uid], ["\\Seen"], add=True) is None:
                    return False
            _index_update_flags(owner, account_id, folder, uid, "\\Seen", True)
            return True
        except Exception as e:
            logger.warning(f"mark-seen after cached read failed uid={uid}: {e}")
            return False

    @router.get("/read/{uid}")
    async def read_email_by_uid(
        uid: str,
        folder: str = Query("INBOX"),
        account_id: str | None = Query(None),
        mark_seen: bool = Query(True),
        full: bool = Query(False),
        owner: str = Depends(require_email_read),
    ):
        """Read email body. Cached for 30m, sync IMAP work runs in a thread."""
        mark_seen = True if mark_seen is True or str(mark_seen).lower() == "true" else False
        full = True if full is True or str(full).lower() == "true" else False
        fixture_result = _fixture_email_read(uid, folder, owner)
        if fixture_result is not None:
            # require_owner validated the selected account. Fixture row labels
            # are not configured account IDs; keep the selection for AI Reply
            # and other subsequent account-scoped operations.
            if account_id and not fixture_result.get("error"):
                fixture_result = {**fixture_result, "account_id": account_id}
            return fixture_result
        ck = _read_cache_key(account_id, folder, uid, owner=owner) + (int(bool(full)),)
        cached = _read_cache_get(ck)
        if cached is not None:
            # Older cached read responses lack the thread-attachment fallback.
            # Fetch once so replies that reference prior attachments can show
            # those files without waiting for cache expiry.
            if cached.get("attachment_version") != EMAIL_READ_ATTACHMENT_VERSION:
                cached = None
        if cached is not None:
            # A cache hit already holds a complete, valid message. Await the
            # STORE so the response reports the real flag state, but never let
            # a failed STORE withhold a body we are holding in memory.
            if mark_seen and not await run_mail(
                _mark_email_seen_sync, uid, folder, account_id, owner
            ):
                return {**cached, "mark_seen_failed": True}
            return cached
        if not full:
            persisted = _email_preview_cache_get(owner, account_id, folder, uid)
            if persisted and persisted.get("attachment_version") == EMAIL_READ_ATTACHMENT_VERSION:
                _read_cache_put(ck, persisted)
                if mark_seen and not await run_mail(
                    _mark_email_seen_sync, uid, folder, account_id, owner
                ):
                    return {**persisted, "mark_seen_failed": True}
                return persisted
        result = await run_mail(_read_email_sync, uid, folder, account_id, owner, mark_seen, full)
        if result and not result.get("error"):
            # `mark_seen_failed` describes this request, not the message, so it
            # must not enter either cache — a later reader would otherwise be
            # told a STORE failed that it never issued.
            cacheable = {k: v for k, v in result.items() if k != "mark_seen_failed"}
            _read_cache_put(ck, cacheable)
            if not full:
                _email_preview_cache_put(owner, account_id, folder, uid, cacheable)
        return result

    def _schedule_recent_email_warm(emails: list, folder: str, account_id: str | None, owner: str):
        if not emails or folder == "__scheduled__":
            return
        now = _time.time()
        selected = []
        for em in emails:
            uid = str((em or {}).get("uid") or "").strip()
            if not uid:
                continue
            try:
                epoch = float((em or {}).get("date_epoch") or 0)
            except Exception:
                epoch = 0
            if epoch and now - epoch > _WARM_RECENT_SECONDS:
                continue
            try:
                size = int((em or {}).get("size") or 0)
            except Exception:
                size = 0
            if size > _WARM_MAX_BYTES:
                continue
            ck = _read_cache_key(account_id, folder, uid, owner=owner) + (0,)
            if _read_cache_get(ck) is not None or ck in _WARMING_READS:
                continue
            _WARMING_READS.add(ck)
            selected.append((uid, ck))
            if len(selected) >= _WARM_READ_LIMIT:
                break
        if not selected:
            return

        async def _warm():
            await _asyncio.sleep(_WARM_FIRST_DELAY_SECONDS)
            for uid, ck in selected:
                if _read_cache_get(ck) is not None:
                    _WARMING_READS.discard(ck)
                    continue
                try:
                    result = await run_mail(_read_email_sync, uid, folder, account_id, owner, False, False)
                    if result and not result.get("error"):
                        _read_cache_put(ck, result)
                except Exception as e:
                    logger.debug(f"email read warm skipped uid={uid}: {e}")
                finally:
                    _WARMING_READS.discard(ck)
                    await _asyncio.sleep(_WARM_NEXT_DELAY_SECONDS)

        try:
            _asyncio.create_task(_warm())
        except RuntimeError:
            pass

    @router.get("/attachments/{uid}")
    @on_mail_thread
    def list_attachments(uid: str, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_read)):
        """List attachments for an email."""
        fixture = _fixture_email_read(uid, folder, owner)
        if fixture is not None and not fixture.get("error"):
            return {"attachments": fixture.get("attachments") or [], "uid": uid, "sync": {"source": "local"}}
        cached = _email_attachment_meta_cache_get(owner, account_id, folder, uid)
        if cached is not None:
            # Older cache rows predate exact attachment-name/visibility
            # indexing. Re-saving the metadata repairs stale card icons and
            # warms filename search without another IMAP download.
            _email_attachment_meta_cache_put(owner, account_id, folder, uid, "", cached)
            return {"attachments": cached, "uid": uid, "sync": {"source": "attachment_metadata_cache"}}
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder, readonly=True)
                raw = _fetch_message_bytes(conn, uid)
            if raw is None:
                return {"attachments": [], "error": "Email not found"}
            msg = email_mod.message_from_bytes(raw)
            attachments = _list_attachments_from_msg(msg)
            _email_attachment_meta_cache_put(owner, account_id, folder, uid, msg.get("Message-ID", ""), attachments)
            return {"attachments": attachments, "uid": uid}
        except Exception as e:
            logger.error(f"Failed to list attachments for {uid}: {e}")
            return {"attachments": [], "error": "Mail operation failed"}

    @router.get("/attachment/{uid}/{index}")
    @on_mail_thread
    def download_attachment(uid: str, index: int, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_read)):
        """Download a specific attachment by email UID and attachment index. Saves to local disk and returns the file."""
        fixture_att = _fixture_attachment_source(uid, index, owner, folder)
        if fixture_att is not None:
            _row, att = fixture_att
            filename = str(att.get("filename") or f"attachment-{index}.txt")
            safe_name = re.sub(r"[^\w\s\-.]", "_", filename).strip()
            if not safe_name or safe_name in (".", ".."):
                safe_name = f"attachment-{index}.txt"
            target_dir = attachment_extract_dir(folder, uid, owner=owner, account_id=account_id)
            filepath = write_attachment(target_dir, safe_name, str(att.get("content") or "").encode("utf-8"))
            return FileResponse(
                path=str(filepath),
                filename=filepath.name,
                media_type=str(att.get("content_type") or "application/octet-stream"),
            )
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder, readonly=True)
                msg = _message_for_attachment(conn, uid, index=index)
            if msg is None:
                return {"error": "Email not found"}

            # Extract to a per-email folder
            target_dir = attachment_extract_dir(folder, uid, owner=owner, account_id=account_id)
            filepath = _extract_attachment_to_disk(msg, index, target_dir)
            if not filepath:
                return {"error": f"Attachment index {index} not found"}

            return FileResponse(
                path=str(filepath),
                filename=filepath.name,
                media_type="application/octet-stream",
            )
        except Exception as e:
            logger.error(f"Failed to download attachment {uid}/{index}: {e}")
            return {"error": "Mail operation failed"}

    @router.get("/attachments-download/{uid}")
    @on_mail_thread
    def download_all_attachments(uid: str, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_read)):
        """Download all visible attachments for an email as a zip archive."""
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder, readonly=True)
                raw = _fetch_message_bytes(conn, uid)
            if raw is None:
                raise HTTPException(status_code=404, detail="Email not found")
            msg = email_mod.message_from_bytes(raw)
            attachments = [
                att for att in _list_attachments_from_msg(msg)
                if not _is_likely_signature_image_attachment(att)
            ]
            if not attachments:
                raise HTTPException(status_code=404, detail="No downloadable attachments")

            target_dir = attachment_extract_dir(folder, uid, owner=owner, account_id=account_id)
            zip_buf = io.BytesIO()
            used_names: dict[str, int] = {}
            with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for att in attachments:
                    idx = att.get("index")
                    if idx is None:
                        continue
                    filepath = _extract_attachment_to_disk(msg, int(idx), target_dir)
                    if not filepath or not Path(filepath).exists():
                        continue
                    fallback = f"attachment-{idx}"
                    arcname = _safe_attachment_zip_name(att.get("filename") or Path(filepath).name, fallback)
                    stem = Path(arcname).stem
                    suffix = Path(arcname).suffix
                    seen = used_names.get(arcname, 0)
                    used_names[arcname] = seen + 1
                    if seen:
                        arcname = f"{stem}-{seen + 1}{suffix}"
                    zf.write(str(filepath), arcname)
            zip_buf.seek(0)
            if not zip_buf.getbuffer().nbytes:
                raise HTTPException(status_code=404, detail="No downloadable attachments")
            zip_name = _safe_attachment_zip_name(f"email-{uid}-attachments.zip", "attachments.zip")
            return StreamingResponse(
                zip_buf,
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="{zip_name}"'},
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to download attachments zip {uid}: {e}")
            raise HTTPException(status_code=500, detail="Mail operation failed")

    @router.post("/attachments-download-bulk")
    async def download_bulk_attachments(request: Request, owner: str = Depends(require_email_read)):
        """Download visible attachments from selected emails as one zip archive."""
        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")
        return await run_mail(_bulk_attachments_zip, payload, owner)

    def _bulk_attachments_zip(payload, owner: str):
        messages = payload.get("messages") if isinstance(payload, dict) else None
        if not isinstance(messages, list) or not messages:
            raise HTTPException(status_code=400, detail="No emails selected")
        if len(messages) > 250:
            raise HTTPException(status_code=400, detail="Too many emails selected")

        category = str(payload.get("category") or "").strip().lower()
        category = re.sub(r"[^a-z0-9_-]+", "-", category).strip("-")
        if category == "receipt":
            category = "receipts"
        category = category or "selected"
        selected_dates = sorted({
            str(row.get("date") or "").strip()
            for row in messages if isinstance(row, dict)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row.get("date") or "").strip())
        })
        date_span = ""
        if selected_dates:
            date_span = selected_dates[0] if len(selected_dates) == 1 else f"{selected_dates[0]} - {selected_dates[-1]}"
        export_folder = f"email-attachments-{category}" + (f" ({date_span})" if date_span else "")

        zip_buf = io.BytesIO()
        used_names: dict[str, int] = {}
        added = 0
        skipped = 0

        def _add_bytes(zf: zipfile.ZipFile, folder_name: str, filename: str, data: bytes) -> None:
            nonlocal added
            clean_folder = _safe_attachment_zip_name(folder_name, "email")
            clean_file = _safe_attachment_zip_name(filename, "attachment")
            arcname = f"{export_folder}/{clean_folder}/{clean_file}"
            stem = Path(clean_file).stem
            suffix = Path(clean_file).suffix
            seen = used_names.get(arcname, 0)
            used_names[arcname] = seen + 1
            if seen:
                arcname = f"{export_folder}/{clean_folder}/{stem}-{seen + 1}{suffix}"
            zf.writestr(arcname, data)
            added += 1

        remote_groups: dict[tuple[str | None, str], list[tuple[str, str]]] = {}
        checked_accounts: set[str] = set()
        with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for raw in messages:
                if not isinstance(raw, dict):
                    continue
                uid = str(raw.get("uid") or "").strip()
                if not uid:
                    continue
                folder = str(raw.get("folder") or "INBOX").strip() or "INBOX"
                acct = str(raw.get("account_id") or raw.get("account") or "").strip() or None
                if acct and acct not in checked_accounts:
                    _assert_owns_account(acct, owner)
                    checked_accounts.add(acct)
                subject = str(raw.get("subject") or f"email-{uid}").strip() or f"email-{uid}"
                email_folder_name = f"{uid}-{subject}"[:120]

                fixture = _fixture_email_read(uid, folder, owner)
                if fixture is not None and not fixture.get("error"):
                    for att_meta in fixture.get("attachments") or []:
                        idx = att_meta.get("index")
                        if idx is None:
                            continue
                        fixture_att = _fixture_attachment_source(uid, int(idx), owner, folder)
                        if fixture_att is None:
                            continue
                        _row, att = fixture_att
                        filename = str(att.get("filename") or att_meta.get("filename") or f"attachment-{idx}.txt")
                        content = str(att.get("content") or "").encode("utf-8")
                        _add_bytes(zf, email_folder_name, filename, content)
                    continue

                remote_groups.setdefault((acct, folder), []).append((uid, email_folder_name))

            # Reuse one authenticated IMAP connection per mailbox/folder and
            # fetch message bodies in bounded batches. Opening a fresh Gmail
            # connection for every selected email made larger exports exceed
            # the reverse proxy timeout before any ZIP bytes were returned.
            for (acct, folder), rows in remote_groups.items():
                try:
                    with _imap(acct, owner=owner) as conn:
                        conn.try_select(folder, readonly=True)
                        for batch_start in range(0, len(rows), _BULK_ATTACHMENT_BATCH):
                            batch = rows[batch_start:batch_start + _BULK_ATTACHMENT_BATCH]
                            names_by_uid = {uid: folder_name for uid, folder_name in batch}
                            fetched = _fetch_uids(conn, [uid for uid, _ in batch], ["UID", "RFC822"])
                            if not fetched:
                                skipped += len(batch)
                                continue
                            seen_uids = set()
                            for uid_num, data in fetched.items():
                                raw_msg = _fetch_item(data, b"RFC822")
                                if not uid_num or not raw_msg:
                                    continue
                                uid = str(uid_num)
                                seen_uids.add(uid)
                                msg = email_mod.message_from_bytes(raw_msg)
                                attachments = [
                                    att for att in _list_attachments_from_msg(msg)
                                    if not _is_likely_signature_image_attachment(att)
                                ]
                                target_dir = attachment_extract_dir(folder, uid, owner=owner, account_id=acct)
                                for att in attachments:
                                    idx = att.get("index")
                                    if idx is None:
                                        continue
                                    filepath = _extract_attachment_to_disk(msg, int(idx), target_dir)
                                    if not filepath or not Path(filepath).exists():
                                        continue
                                    _add_bytes(
                                        zf,
                                        names_by_uid.get(uid, f"email-{uid}"),
                                        att.get("filename") or Path(filepath).name,
                                        Path(filepath).read_bytes(),
                                    )
                            skipped += len(batch) - len(seen_uids)
                except Exception as exc:
                    skipped += len(rows)
                    logger.warning("Bulk attachment export skipped mailbox folder=%s account=%s count=%s: %s", folder, acct, len(rows), exc)

        zip_buf.seek(0)
        if added <= 0 or not zip_buf.getbuffer().nbytes:
            raise HTTPException(status_code=404, detail="No downloadable attachments in selected emails")
        logger.info("Bulk attachment export complete owner=%s messages=%s attachments=%s skipped=%s", owner, len(messages), added, skipped)
        zip_name = _safe_attachment_zip_name(f"{export_folder}.zip", "email-attachments.zip")
        return StreamingResponse(
            zip_buf,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{zip_name}"'},
        )

    @router.post("/messages-download-bulk")
    async def download_bulk_messages(request: Request, owner: str = Depends(require_email_read)):
        """Export selected original email messages as .eml files in a ZIP."""
        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")
        return await run_mail(_bulk_messages_zip, payload, owner)

    def _bulk_messages_zip(payload, owner: str):
        messages = payload.get("messages") if isinstance(payload, dict) else None
        if not isinstance(messages, list) or not messages:
            raise HTTPException(status_code=400, detail="No emails selected")
        if len(messages) > 250:
            raise HTTPException(status_code=400, detail="Too many emails selected")

        category = str(payload.get("category") or "selected").strip().lower()
        category = re.sub(r"[^a-z0-9_-]+", "-", category).strip("-") or "selected"
        selected_dates = sorted({
            str(row.get("date") or "").strip()
            for row in messages if isinstance(row, dict)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row.get("date") or "").strip())
        })
        date_span = ""
        if selected_dates:
            date_span = selected_dates[0] if len(selected_dates) == 1 else f"{selected_dates[0]} - {selected_dates[-1]}"
        export_folder = f"emails-{category}" + (f" ({date_span})" if date_span else "")

        # 512 MiB safety cap prevents unbounded memory growth when exporting
        # many large messages.
        max_total_bytes = _BULK_MAX_TOTAL_BYTES
        max_message_bytes = _BULK_MAX_MESSAGE_BYTES
        spool_threshold_bytes = _BULK_SPOOL_THRESHOLD_BYTES
        used_names: set[str] = set()
        exported = 0
        skipped = 0
        total_bytes = 0
        validated_accounts: set[str] = set()

        def _email_filename(row: dict, uid: str) -> str:
            date = str(row.get("date") or "").strip()
            date = date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else ""
            subject = str(row.get("subject") or "email").strip()
            subject = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]+', "_", subject)
            subject = re.sub(r"\s+", " ", subject).strip(" .")[:100] or "email"
            safe_uid = re.sub(r"[^A-Za-z0-9_-]+", "_", uid).strip("_") or "message"
            prefix = f"{date} - " if date else ""
            return _safe_attachment_zip_name(f"{prefix}{subject} - {safe_uid}.eml", "email.eml")

        def _fixture_message_bytes(fixture: dict, uid: str, folder: str) -> bytes:
            msg = EmailMessage()
            sender_name = str(fixture.get("from_name") or "").strip()
            sender_address = str(fixture.get("from_address") or "").strip()
            sender = email.utils.formataddr((sender_name, sender_address)) if sender_address else sender_name
            for key, value in (
                ("From", sender),
                ("To", fixture.get("to") or owner),
                ("Subject", fixture.get("subject") or "(no subject)"),
                ("Message-ID", fixture.get("message_id") or f"<fixture-{uid}@mail.local>"),
            ):
                clean_value = re.sub(r"[\r\n]+", " ", str(value or "")).strip()
                if clean_value:
                    msg[key] = clean_value
            raw_date = str(fixture.get("date") or "").strip()
            if raw_date:
                try:
                    parsed_date = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                    if parsed_date.tzinfo is None:
                        parsed_date = parsed_date.replace(tzinfo=timezone.utc)
                except Exception:
                    try:
                        parsed_date = email.utils.parsedate_to_datetime(raw_date)
                    except Exception:
                        parsed_date = None
                if parsed_date is not None:
                    msg["Date"] = email.utils.format_datetime(parsed_date)
            msg.set_content(str(fixture.get("body") or ""))
            for attachment in fixture.get("attachments") or []:
                try:
                    index = int(attachment.get("index"))
                    source = _fixture_attachment_source(uid, index, owner, folder)
                    if not source:
                        continue
                    _row, raw_attachment = source
                    content_type = str(raw_attachment.get("content_type") or "application/octet-stream")
                    maintype, _, subtype = content_type.partition("/")
                    if not subtype:
                        maintype, subtype = "application", "octet-stream"
                    msg.add_attachment(
                        str(raw_attachment.get("content") or "").encode("utf-8"),
                        maintype=maintype,
                        subtype=subtype,
                        filename=str(raw_attachment.get("filename") or attachment.get("filename") or f"attachment-{index}"),
                    )
                except Exception:
                    logger.debug("Skipping malformed fixture email attachment uid=%s", uid, exc_info=True)
            return msg.as_bytes(policy=email_policy.SMTP)

        # Optimization: single message exports return raw .eml directly without ZIP compression.
        if len(messages) == 1:
            row = messages[0]
            if not isinstance(row, dict):
                raise HTTPException(status_code=404, detail="No selected emails could be exported")
            uid = str(row.get("uid") or "").strip()
            if not uid:
                raise HTTPException(status_code=404, detail="No selected emails could be exported")
            folder = str(row.get("folder") or "INBOX").strip() or "INBOX"
            account_id = str(row.get("account_id") or row.get("account") or "").strip() or None
            if account_id:
                _assert_owns_account(account_id, owner)

            filename = _email_filename(row, uid)
            message_bytes: bytes | None = None

            fixture = _fixture_email_read(uid, folder, owner)
            if fixture is not None and not fixture.get("error"):
                message_bytes = _fixture_message_bytes(fixture, uid, folder)
            elif re.fullmatch(r"\d+", uid):
                try:
                    with _imap(account_id, owner=owner) as conn:
                        conn.try_select(folder, readonly=True)
                        sz_data = None
                        try:
                            sz_data = _fetch_uids(conn, [uid], ["UID", "RFC822.SIZE"])
                        except Exception as sz_err:
                            logger.warning("Single message size preflight query error for uid=%s: %s", uid, sz_err)

                        if sz_data is None:
                            logger.warning("Single message size preflight status=%s for uid=%s", "NO", uid)
                            raise HTTPException(status_code=502, detail="Unable to verify email size safety")

                        if not sz_data:
                            # Message does not exist in mailbox (missing mail)
                            raise HTTPException(status_code=404, detail="No selected emails could be exported")

                        sz_value = _fetch_item(sz_data.get(uid), b"RFC822.SIZE")
                        sz: int | None = sz_value if isinstance(sz_value, int) else None

                        if sz is None or sz < 0:
                            logger.warning("Single message size preflight returned invalid/malformed size for uid=%s", uid)
                            raise HTTPException(status_code=502, detail="Invalid email size metadata from server")

                        if sz > max_message_bytes or sz > max_total_bytes:
                            raise HTTPException(status_code=413, detail="Export too large")

                        # Preflight size safety established; perform RFC822 fetch.
                        msg_data = _fetch_uids(conn, [uid], ["UID", "RFC822"])
                        raw = _fetch_item((msg_data or {}).get(uid), b"RFC822")
                        if raw:
                            message_bytes = bytes(raw)
                except HTTPException:
                    raise
                except Exception as exc:
                    logger.warning("Single email export failed for uid=%s folder=%s: %s", uid, folder, exc)

            if not message_bytes:
                raise HTTPException(status_code=404, detail="No selected emails could be exported")

            if len(message_bytes) > max_message_bytes or len(message_bytes) > max_total_bytes:
                raise HTTPException(status_code=413, detail="Export too large")

            return StreamingResponse(
                io.BytesIO(message_bytes),
                media_type="message/rfc822",
                headers={
                    "Content-Disposition": f"attachment; filename=\"email.eml\"; filename*=UTF-8''{quote(filename, safe='')}",
                    "X-Exported-Emails": "1",
                    "X-Skipped-Emails": "0",
                },
            )

        seen_items: set[tuple[str | None, str, str]] = set()
        remote_groups: dict[tuple[str | None, str], dict[str, tuple[str, dict]]] = {}
        spooled_file = tempfile.SpooledTemporaryFile(max_size=spool_threshold_bytes, mode="w+b")
        response_started = False
        try:
            with zipfile.ZipFile(spooled_file, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for row in messages:
                    if not isinstance(row, dict):
                        skipped += 1
                        continue
                    uid = str(row.get("uid") or "").strip()
                    if not uid:
                        skipped += 1
                        continue
                    folder = str(row.get("folder") or "INBOX").strip() or "INBOX"
                    account_id = str(row.get("account_id") or row.get("account") or "").strip() or None
                    if account_id and account_id not in validated_accounts:
                        _assert_owns_account(account_id, owner)
                        validated_accounts.add(account_id)

                    item_key = (account_id, folder, uid)
                    if item_key in seen_items:
                        skipped += 1
                        continue
                    seen_items.add(item_key)

                    fixture = _fixture_email_read(uid, folder, owner)
                    if fixture is not None and not fixture.get("error"):
                        filename = _email_filename(row, uid)
                        unique_name = filename
                        suffix = 2
                        while unique_name.lower() in used_names:
                            unique_name = f"{Path(filename).stem}-{suffix}.eml"
                            suffix += 1
                        used_names.add(unique_name.lower())
                        message_bytes = _fixture_message_bytes(fixture, uid, folder)
                        if len(message_bytes) > max_message_bytes:
                            raise HTTPException(status_code=413, detail="Export too large")
                        total_bytes += len(message_bytes)
                        if total_bytes > max_total_bytes:
                            raise HTTPException(status_code=413, detail="Export too large")
                        try:
                            zf.writestr(f"{export_folder}/{unique_name}", message_bytes)
                        except Exception as zip_err:
                            logger.error("ZIP entry write failed for fixture: %s", zip_err)
                            raise HTTPException(status_code=500, detail="Failed to create export archive")
                        exported += 1
                        continue
                    if not re.fullmatch(r"\d+", uid):
                        skipped += 1
                        continue
                    group = remote_groups.setdefault((account_id, folder), {})
                    group.setdefault(uid, (_email_filename(row, uid), row))

                preflight_error: HTTPException | None = None

                # Fetch original RFC822 data in batches and store it byte-for-byte.
                # Note on IMAP memory-safety: Python's standard imaplib buffers socket responses into
                # memory before returning literals to application code. Preflight verification ensures
                # we do not intentionally fetch messages exceeding limits, but an untrusted or non-compliant
                # IMAP server sending unexpectedly large literals cannot be bounded at the transport level
                # without custom socket streaming. Post-fetch checks guard application-level storage.
                for (account_id, folder), rows_by_uid in remote_groups.items():
                    rows = list(rows_by_uid.items())
                    remaining_rows = len(rows)
                    try:
                        with _imap(account_id, owner=owner) as conn:
                            conn.try_select(folder, readonly=True)

                            # Size preflight query to catch oversized exports early and bound batch sizes.
                            sz_data = None
                            try:
                                sz_data = _fetch_uids(conn, [uid for uid, _ in rows], ["UID", "RFC822.SIZE"])
                            except Exception as sz_err:
                                logger.warning("IMAP size preflight query failed for folder=%s: %s", folder, sz_err)

                            if sz_data is None:
                                logger.warning("IMAP size preflight status=%s for folder=%s account=%s", "NO", folder, account_id)
                                preflight_error = HTTPException(status_code=502, detail="Unable to verify email size safety")
                                skipped += remaining_rows
                                remaining_rows = 0
                                continue

                            if not sz_data:
                                # All requested UIDs in this mailbox are missing on server
                                skipped += remaining_rows
                                remaining_rows = 0
                                continue

                            reported_sizes: dict[str, int | None] = {}
                            for u, data in sz_data.items():
                                size_value = _fetch_item(data, b"RFC822.SIZE")
                                reported_sizes[u] = size_value if isinstance(size_value, int) else None

                            # Categorize requested UIDs
                            malformed_uids = [
                                uid for uid, _ in rows
                                if uid in reported_sizes and (reported_sizes[uid] is None or reported_sizes[uid] < 0)
                            ]
                            if malformed_uids:
                                logger.warning("IMAP size preflight returned invalid/malformed size for uids=%s in folder=%s", malformed_uids, folder)
                                preflight_error = HTTPException(status_code=502, detail="Invalid email size metadata from server")
                                skipped += remaining_rows
                                remaining_rows = 0
                                continue

                            # Identify missing mail (requested UIDs not returned in preflight)
                            missing_uids = {uid for uid, _ in rows if uid not in reported_sizes}
                            if missing_uids:
                                skipped += len(missing_uids)
                                remaining_rows -= len(missing_uids)
                                rows = [item for item in rows if item[0] not in missing_uids]

                            if not rows:
                                continue

                            size_by_uid: dict[str, int] = {
                                uid: reported_sizes[uid] for uid, _ in rows
                            }

                            for u, s in size_by_uid.items():
                                if s > max_message_bytes:
                                    raise HTTPException(status_code=413, detail="Export too large")
                            if total_bytes + sum(size_by_uid.values()) > max_total_bytes:
                                raise HTTPException(status_code=413, detail="Export too large")

                            # Form batches with at most 20 messages and capped at 10 MiB payload.
                            batches: list[list[tuple[str, tuple[str, dict]]]] = []
                            cur_batch: list[tuple[str, tuple[str, dict]]] = []
                            cur_batch_bytes = 0
                            max_batch_bytes = _BULK_MAX_BATCH_BYTES
                            for item in rows:
                                uid_val = item[0]
                                sz = size_by_uid[uid_val]
                                if cur_batch and (
                                    len(cur_batch) >= _BULK_ATTACHMENT_BATCH or
                                    (cur_batch_bytes + sz > max_batch_bytes)
                                ):
                                    batches.append(cur_batch)
                                    cur_batch = []
                                    cur_batch_bytes = 0
                                cur_batch.append(item)
                                cur_batch_bytes += sz
                            if cur_batch:
                                batches.append(cur_batch)

                            for batch in batches:
                                wanted = {uid: filename for uid, (filename, _row) in batch}
                                msg_data = _fetch_uids(conn, list(wanted), ["UID", "RFC822"])
                                if not msg_data:
                                    skipped += len(batch)
                                    remaining_rows -= len(batch)
                                    continue
                                found: set[str] = set()
                                for uid, data in msg_data.items():
                                    raw_message = _fetch_item(data, b"RFC822")
                                    if not uid or uid not in wanted or not raw_message:
                                        continue
                                    if uid in found:
                                        # P2: Reject duplicate IMAP response records for an already-processed UID
                                        logger.debug("Ignoring duplicate IMAP FETCH record for uid=%s in folder=%s", uid, folder)
                                        continue
                                    filename = wanted[uid]
                                    unique_name = filename
                                    suffix = 2
                                    while unique_name.lower() in used_names:
                                        unique_name = f"{Path(filename).stem}-{suffix}.eml"
                                        suffix += 1
                                    used_names.add(unique_name.lower())
                                    message_bytes = bytes(raw_message)
                                    if len(message_bytes) > max_message_bytes:
                                        raise HTTPException(status_code=413, detail="Export too large")
                                    total_bytes += len(message_bytes)
                                    if total_bytes > max_total_bytes:
                                        raise HTTPException(status_code=413, detail="Export too large")
                                    try:
                                        zf.writestr(f"{export_folder}/{unique_name}", message_bytes)
                                    except Exception as zip_err:
                                        logger.error("ZIP entry write failed for remote message: %s", zip_err)
                                        raise HTTPException(status_code=500, detail="Failed to create export archive")
                                    found.add(uid)
                                    exported += 1
                                    remaining_rows -= 1
                                missing = len(batch) - len(found)
                                skipped += len(batch) - len(found)
                                remaining_rows -= missing
                    except HTTPException:
                        raise
                    except Exception as exc:
                        skipped += remaining_rows
                        logger.warning("Bulk email export skipped mailbox folder=%s account=%s count=%s: %s", folder, account_id, remaining_rows, exc)

            if preflight_error is not None:
                raise preflight_error

            if exported <= 0:
                raise HTTPException(status_code=404, detail="No selected emails could be exported")

            spooled_file.seek(0)
            zip_name = _safe_attachment_zip_name(f"{export_folder}.zip", "selected-emails.zip")
            logger.info("Bulk email export complete owner=%s selected=%s exported=%s skipped=%s", owner, len(messages), exported, skipped)

            def _iter_spooled(f, chunk_size=_SPOOL_CHUNK_BYTES):
                try:
                    while True:
                        chunk = f.read(chunk_size)
                        if not chunk:
                            break
                        yield chunk
                finally:
                    f.close()

            response_started = True
            return StreamingResponse(
                _iter_spooled(spooled_file),
                media_type="application/zip",
                headers={
                    "Content-Disposition": f'attachment; filename="{zip_name}"',
                    "X-Exported-Emails": str(exported),
                    "X-Skipped-Emails": str(skipped),
                },
            )
        finally:
            if not response_started:
                spooled_file.close()

    @router.get("/inline-image/{uid}")
    @on_mail_thread
    def inline_image(
        uid: str,
        cid: str = Query(...),
        folder: str = Query("INBOX"),
        account_id: str | None = Query(None),
        owner: str = Depends(require_email_read),
    ):
        """Serve an inline MIME image by Content-ID for the email reader."""
        want = (cid or "").strip().strip("<>")
        if not want:
            raise HTTPException(status_code=400, detail="Missing image Content-ID")
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder, readonly=True)
                msg = _message_for_attachment(conn, uid, content_id=want)
            if msg is None:
                raise HTTPException(status_code=404, detail="Email not found")
            for idx, part in enumerate(_mime_attachment_parts(msg)):
                ct = part.get_content_type()
                if _mime_attachment_content_id(part) != want:
                    continue
                if not ct.lower().startswith("image/"):
                    raise HTTPException(status_code=415, detail="Content-ID is not an image")
                target_dir = attachment_extract_dir(folder, uid, owner=owner, account_id=account_id)
                filepath = _extract_attachment_to_disk(msg, idx, target_dir)
                if not filepath:
                    raise HTTPException(status_code=404, detail="Inline image not found")
                return FileResponse(
                    path=str(filepath),
                    media_type=ct,
                    headers={"Content-Disposition": f'inline; filename="{filepath.name}"'},
                )
            raise HTTPException(status_code=404, detail="Inline image not found")
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to load inline image {uid}/{want}: {e}")
            return {"error": "Mail operation failed"}

    @router.post("/attachment-as-doc/{uid}/{index}")
    @on_mail_thread
    def attachment_as_doc(uid: str, index: int, request: Request, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_browser_session_owner)):
        """Extract an email attachment and open it in the document editor.

        Supported extensions:
          - .pdf   → rendered as PDF Document (existing flow)
          - .docx  → rendered as signable PDF Document when conversion is available,
                     otherwise text extracted to markdown Document
          - .txt / .md → loaded directly as a markdown Document

        Returns {doc_id} so the frontend can open it as a tab in the doc panel.
        Other types are rejected — caller should fall back to download.
        """
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder, readonly=True)
                msg = _message_for_attachment(conn, uid, index=index)
            if msg is None:
                return {"error": "Email not found"}

            target_dir = attachment_extract_dir(folder, uid, owner=owner, account_id=account_id)
            filepath = _extract_attachment_to_disk(msg, index, target_dir)
            if not filepath:
                return {"error": f"Attachment index {index} not found"}

            from pathlib import Path as _Path
            # realpath, not abspath: abspath only folds `..`, so a symlink
            # written into the extraction directory would have passed this
            # check and then been read through.
            try:
                filepath_str = confine(str(target_dir), str(filepath))
            except (ValueError, OSError):
                logger.warning("Rejected attachment path outside extraction dir: %s", filepath)
                return {"error": "Invalid attachment path"}
            filepath = _Path(filepath_str)
            base = _Path(filepath).name
            if base.startswith("."):
                return {"error": "Invalid filename", "filename": base}
            ext = _Path(base).suffix.lower()

            import os as _os
            title = _os.path.splitext(filepath.name)[0]

            # Capture the source email's identity so the doc can later be used
            # to thread a signed-reply back to the original sender.
            src_message_id = (msg.get("Message-ID") or "").strip()
            def _tag_doc_with_source(doc_id_to_tag: str):
                if not doc_id_to_tag:
                    return
                try:
                    from src.database import SessionLocal as _SL, Document as _Doc
                    _db = _SL()
                    try:
                        d = _db.query(_Doc).filter(_Doc.id == doc_id_to_tag).first()
                        if d:
                            d.source_email_uid = str(uid)
                            d.source_email_folder = folder
                            d.source_email_account_id = account_id or ""
                            d.source_email_message_id = src_message_id
                            _db.commit()
                    finally:
                        _db.close()
                except Exception as _e:
                    logger.warning(f"tag doc source-email failed: {_e}")

            # Extracted docs MUST belong to a session the caller owns — a
            # session-less ("orphan") doc is rejected by get_document's owner
            # check (404), so the frontend's loadDocument() throws and nothing
            # opens (the "open in document didn't open" bug). Attach it to the
            # user's most-recent session so it's fetchable + ownable.
            from src.auth_helpers import get_current_user as _gcu
            _doc_user = _gcu(request)
            def _resolve_doc_session():
                try:
                    from src.database import SessionLocal as _SL, Session as _Sess
                    _db = _SL()
                    try:
                        _q2 = _db.query(_Sess)
                        if _doc_user:
                            _q2 = _q2.filter(_Sess.owner == _doc_user)
                        s = _q2.order_by(_Sess.updated_at.desc()).first()
                        return s.id if s else None
                    finally:
                        _db.close()
                except Exception as _e:
                    logger.warning(f"resolve doc session failed: {_e}")
                    return None
            doc_session_id = _resolve_doc_session()

            def _create_markdown_doc(content: str, summary: str):
                from src.database import SessionLocal as _SL, Document as _Doc, DocumentVersion as _DV
                doc_id = str(uuid.uuid4())
                ver_id = str(uuid.uuid4())
                _db = _SL()
                try:
                    _db.query(_Doc).filter(_Doc.is_active == True).update({"is_active": False})
                    _db.add(_Doc(
                        id=doc_id, session_id=doc_session_id, title=title,
                        language="markdown", current_content=content,
                        version_count=1, is_active=True,
                    ))
                    _db.add(_DV(
                        id=ver_id, document_id=doc_id, version_number=1,
                        content=content, summary=summary, source="upload",
                    ))
                    _db.commit()
                finally:
                    _db.close()
                _tag_doc_with_source(doc_id)
                return doc_id

            def _attached_email_markdown(raw_bytes: bytes):
                if not raw_bytes:
                    return f"# Attached email: {base}\n\n_(empty email attachment)_"
                try:
                    attached_msg = email_mod.message_from_bytes(raw_bytes)
                except Exception:
                    logger.exception("Failed to parse attached email %s", base)
                    return f"# Attached email: {base}\n\nCould not parse this email attachment."

                attached_subject = _decode_header(attached_msg.get("Subject", "")) or base
                attached_from = _decode_header(attached_msg.get("From", ""))
                attached_to = _decode_header(attached_msg.get("To", ""))
                attached_cc = _decode_header(attached_msg.get("Cc", ""))
                attached_date = attached_msg.get("Date", "")
                attached_body = _extract_text(attached_msg).strip()
                attached_atts = _list_attachments_from_msg(attached_msg)

                lines = [f"# Attached email: {attached_subject}", ""]
                if attached_from:
                    lines.append(f"**From:** {attached_from}")
                if attached_to:
                    lines.append(f"**To:** {attached_to}")
                if attached_cc:
                    lines.append(f"**Cc:** {attached_cc}")
                if attached_date:
                    lines.append(f"**Date:** {attached_date}")
                lines.extend(["", "## Body", "", attached_body or "_(no readable body)_"])
                if attached_atts:
                    lines.extend(["", "## Attachments", ""])
                    for att in attached_atts:
                        size = int(att.get("size") or 0)
                        size_label = f"{size} B" if size < 1024 else f"{round(size / 1024)} KB"
                        name = att.get("filename") or f"attachment_{att.get('index', '')}"
                        ctype = att.get("content_type") or "application/octet-stream"
                        lines.append(f"- {name} ({ctype}, {size_label})")
                return "\n".join(lines).strip()

            def _store_pdf_upload(src_pdf: _Path, original_name: str):
                import hashlib as _hashlib
                import json as _json
                import shutil as _shutil
                from src.constants import UPLOAD_DIR

                upload_id = f"{uuid.uuid4().hex}.pdf"
                today = datetime.utcnow().strftime("%Y/%m/%d")
                dated_dir = _os.path.join(UPLOAD_DIR, today)
                _os.makedirs(dated_dir, exist_ok=True)
                dest_path = _os.path.join(dated_dir, upload_id)
                _shutil.copyfile(str(src_pdf), dest_path)

                file_size = _os.path.getsize(dest_path)
                h = _hashlib.sha256()
                with open(dest_path, "rb") as f:
                    for chunk in iter(lambda: f.read(1024 * 1024), b""):
                        h.update(chunk)
                file_hash = h.hexdigest()
                created_at = datetime.utcnow().isoformat()
                safe_original = _Path(original_name or src_pdf.name).name or f"{title}.pdf"
                metadata = {
                    "id": upload_id,
                    "path": dest_path,
                    "mime": "application/pdf",
                    "size": file_size,
                    "name": safe_original,
                    "hash": file_hash,
                    "checksum_sha256": file_hash,
                    "original_name": safe_original,
                    "uploaded_at": created_at,
                    "created_at": created_at,
                    "last_accessed": created_at,
                    "client_ip": request.client.host if request.client else "email",
                    "owner": _doc_user,
                }
                uploads_db_path = _os.path.join(UPLOAD_DIR, "uploads.json")
                try:
                    if _os.path.exists(uploads_db_path):
                        with open(uploads_db_path, "r", encoding="utf-8") as f:
                            current = _json.load(f) or {}
                    else:
                        current = {}
                    storage_key = f"{_doc_user}:{file_hash}" if _doc_user else file_hash
                    current[storage_key] = metadata
                    tmp_path = uploads_db_path + ".tmp"
                    with open(tmp_path, "w", encoding="utf-8") as f:
                        _json.dump(current, f, indent=2)
                    _os.replace(tmp_path, uploads_db_path)
                except Exception as e:
                    logger.warning("Failed to index email attachment PDF upload %s: %s", upload_id, e)
                return upload_id, dest_path

            def _create_pdf_document_from_path(pdf_path: _Path, original_name: str, body_text: str | None = None):
                from src.constants import UPLOAD_DIR
                from src.pdf_forms import has_form_fields, extract_fields
                from src.pdf_form_doc import (
                    save_field_sidecar,
                    create_form_markdown_document,
                    create_plain_pdf_document,
                )

                upload_id, dest_path = _store_pdf_upload(pdf_path, original_name)

                is_form = False
                try:
                    is_form = has_form_fields(dest_path)
                except Exception as e:
                    logger.warning(f"has_form_fields failed for attachment PDF: {e}")

                if is_form:
                    fields = extract_fields(dest_path)
                    save_field_sidecar(dest_path, fields)
                    doc_id = create_form_markdown_document(
                        session_id=doc_session_id,
                        fields=fields,
                        upload_id=upload_id,
                        title=title,
                        intro_text=None,
                    )
                else:
                    doc_id = create_plain_pdf_document(
                        session_id=doc_session_id,
                        upload_id=upload_id,
                        title=title,
                        body_text=body_text,
                    )

                if not doc_id:
                    return {"error": "Failed to create document"}
                _tag_doc_with_source(doc_id)
                return {"doc_id": doc_id, "filename": original_name}

            def _convert_docx_to_pdf(src_docx: _Path) -> _Path | None:
                import shutil as _shutil
                import subprocess as _subprocess
                import tempfile as _tempfile

                soffice = _shutil.which("soffice") or _shutil.which("libreoffice")
                if not soffice:
                    return None
                tmp_dir = _tempfile.mkdtemp(prefix="odysseus-docx-pdf-")
                try:
                    proc = _subprocess.run(
                        [
                            soffice,
                            "--headless",
                            "--convert-to",
                            "pdf",
                            "--outdir",
                            tmp_dir,
                            str(src_docx),
                        ],
                        stdout=_subprocess.PIPE,
                        stderr=_subprocess.PIPE,
                        text=True,
                        timeout=_CONVERT_TIMEOUT_SECONDS,
                        check=False,
                    )
                    if proc.returncode != 0:
                        logger.info(
                            "DOCX preview conversion failed for %s: %s%s",
                            src_docx.name,
                            proc.stdout[-_CONVERT_ERROR_TAIL_CHARS:],
                            proc.stderr[-_CONVERT_ERROR_TAIL_CHARS:],
                        )
                        return None
                    out_pdf = _Path(tmp_dir) / (src_docx.stem + ".pdf")
                    if out_pdf.exists() and out_pdf.stat().st_size > 0:
                        return out_pdf
                    found = list(_Path(tmp_dir).glob("*.pdf"))
                    return found[0] if found else None
                except Exception as e:
                    logger.info("DOCX preview conversion unavailable for %s: %s", src_docx.name, e)
                    return None

            # ── PDF path (existing) ────────────────────────────────────
            if ext == ".pdf":
                return _create_pdf_document_from_path(filepath, filepath.name)

            # ── Attached email (.eml / message/rfc822) ────────────────
            if ext == ".eml":
                def _attachment_bytes_from_msg():
                    parts = _mime_attachment_parts(msg)
                    if not 0 <= index < len(parts):
                        return b""
                    return _mime_attachment_payload(parts[index]) or b""

                try:
                    content = _attached_email_markdown(_attachment_bytes_from_msg())
                except Exception:
                    logger.exception("Failed to read email attachment %s", base)
                    return {"error": "Failed to read email attachment", "filename": base}
                doc_id = _create_markdown_doc(content, "Imported attached email")
                return {"doc_id": doc_id, "filename": filepath.name}

            # ── DOCX path: prefer signable PDF preview, fallback to markdown ─
            if ext == ".docx":
                try:
                    from src.markitdown_runtime import convert_to_markdown

                    content = (convert_to_markdown(str(filepath)) or "").strip()
                except Exception as e:
                    logger.warning("Failed to extract docx attachment %s: %s", base, e)
                    content = ""
                if not content:
                    return {
                        "error": "Could not extract DOCX text. Install Office document dependencies in Cookbook Dependencies.",
                        "filename": base,
                    }

                preview_pdf = _convert_docx_to_pdf(filepath)
                if preview_pdf:
                    return _create_pdf_document_from_path(preview_pdf, f"{title}.pdf", content)

                doc_id = _create_markdown_doc(content, "Imported from DOCX")
                return {"doc_id": doc_id, "filename": filepath.name}

            # ── Plain text / markdown ────────────────────────────────
            if ext in (".txt", ".md", ".markdown"):
                try:
                    content = filepath.read_text(encoding="utf-8", errors="replace")
                except Exception as e:
                    # OSError text includes the server-side extraction path.
                    logger.warning("Failed to read text attachment %s: %s", base, e)
                    return {"error": "Failed to read text file", "filename": base}
                doc_id = _create_markdown_doc(content, "Imported from email attachment")
                return {"doc_id": doc_id, "filename": filepath.name}

            return {"error": f"Unsupported attachment type: {ext}", "filename": base}
        except Exception as e:
            logger.error(f"attachment-as-doc {uid}/{index} failed: {e}")
            return {"error": "Mail operation failed"}

    @router.post("/attachment-path/{uid}/{index}")
    @on_mail_thread
    def get_attachment_path(uid: str, index: int, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_browser_session_owner)):
        """Extract attachment to local disk and return the path (for AI to read via read_file)."""
        fixture_att = _fixture_attachment_source(uid, index, owner, folder)
        if fixture_att is not None:
            _row, att = fixture_att
            filename = str(att.get("filename") or f"attachment-{index}.txt")
            safe_name = re.sub(r"[^\w\s\-.]", "_", filename).strip()
            if not safe_name or safe_name in (".", ".."):
                safe_name = f"attachment-{index}.txt"
            target_dir = attachment_extract_dir(folder, uid, owner=owner, account_id=account_id)
            filepath = write_attachment(target_dir, safe_name, str(att.get("content") or "").encode("utf-8"))
            return {"path": str(filepath), "filename": filepath.name, "size": filepath.stat().st_size}
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder, readonly=True)
                msg = _message_for_attachment(conn, uid, index=index)
            if msg is None:
                return {"error": "Email not found"}

            target_dir = attachment_extract_dir(folder, uid, owner=owner, account_id=account_id)
            filepath = _extract_attachment_to_disk(msg, index, target_dir)
            if not filepath:
                return {"error": f"Attachment index {index} not found"}

            return {"path": str(filepath), "filename": filepath.name, "size": filepath.stat().st_size}
        except Exception as e:
            logger.error(f"Failed to get attachment path {uid}/{index}: {e}")
            return {"error": "Mail operation failed"}

    @router.post("/mark-unread/{uid}")
    @on_mail_thread
    def mark_unread(uid: str, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_browser_session_owner)):
        """Mark an email as unread (clear \\Seen flag)."""
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder)
                if not _store_email_flag(conn, uid, "\\Seen", add=False):
                    return {"success": False, "error": "Email not found"}
            _index_update_flags(owner, account_id, folder, uid, "\\Seen", False)
            _invalidate_list_cache(account_id, folder)
            return {"success": True}
        except Exception as e:
            logger.error(f"Failed to mark unread {uid}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/flag/{uid}")
    @on_mail_thread
    def flag_email(uid: str, folder: str = Query("INBOX"), account_id: str | None = Query(None),
                         on: bool = Query(True), owner: str = Depends(require_email_browser_session_owner)):
        """Toggle the \\Flagged flag (a.k.a. favorite / star) on an email.
        Pass `on=true` to favorite, `on=false` to unfavorite."""
        fixture_ok = _fixture_email_update(uid, owner, source_folder=folder, favorite=bool(on))
        if fixture_ok is not None:
            return {"success": bool(fixture_ok), "flagged": bool(on), **({} if fixture_ok else {"error": "Email not found"})}
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder)
                if not _store_email_flag(conn, uid, "\\Flagged", add=bool(on)):
                    return {"success": False, "error": "Email not found"}
            _index_update_flags(owner, account_id, folder, uid, "\\Flagged", bool(on))
            _invalidate_list_cache(account_id, folder)
            return {"success": True, "flagged": bool(on)}
        except Exception as e:
            logger.error(f"Failed to flag {uid}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/mark-read/{uid}")
    @on_mail_thread
    def mark_read(uid: str, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_browser_session_owner)):
        """Mark an email as read (set \\Seen flag)."""
        fixture_ok = _fixture_email_update(uid, owner, source_folder=folder, read=True)
        if fixture_ok is not None:
            return {"success": bool(fixture_ok), **({} if fixture_ok else {"error": "Email not found"})}
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder)
                if not _store_email_flag(conn, uid, "\\Seen", add=True):
                    return {"success": False, "error": "Email not found"}
            _index_update_flags(owner, account_id, folder, uid, "\\Seen", True)
            _invalidate_list_cache(account_id, folder)
            return {"success": True}
        except Exception as e:
            logger.error(f"Failed to mark read {uid}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/archive/{uid}")
    @on_mail_thread
    def archive_email(uid: str, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_browser_session_owner)):
        """Move email to Archive folder."""
        fixture_ok = _fixture_email_update(uid, owner, source_folder=folder, folder="Archive")
        if fixture_ok is not None:
            return {"success": bool(fixture_ok), **({} if fixture_ok else {"error": "Email not found"})}
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder)
                if not _move_email_message(conn, uid, "Archive", role="archive"):
                    return {"success": False, "error": "Email not found"}
            _index_delete(owner, account_id, folder, uid)
            _invalidate_list_cache(account_id)
            return {"success": True}
        except Exception as e:
            logger.error(f"Failed to archive email {uid}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.delete("/delete/{uid}")
    @on_mail_thread
    def delete_email(uid: str, folder: str = Query("INBOX"), account_id: str | None = Query(None), message_id: str | None = Query(None), owner: str = Depends(require_email_browser_session_owner)):
        """Move email to Trash."""
        logger.info(
            "Email delete requested uid=%s folder=%s account=%s message_id=%s fixture=%s",
            uid, folder, account_id or "default", bool(message_id), bool(_fixture_email_enabled()),
        )
        fixture_ok = _fixture_email_update(uid, owner, source_folder=folder, folder="Trash")
        if fixture_ok is not None:
            logger.info("Email delete fixture result uid=%s success=%s", uid, fixture_ok)
            return {"success": bool(fixture_ok), **({} if fixture_ok else {"error": "Email not found"})}
        try:
            with _imap(account_id, owner=owner) as conn:
                if conn.try_select(folder, readonly=False) is None:
                    return {"success": False, "error": "Could not open email folder"}
                resolved_uid = _resolve_current_email_uid(conn, uid, message_id)
                if not resolved_uid:
                    logger.info("Email delete already absent uid=%s folder=%s message_id=%s", uid, folder, bool(message_id))
                    # Delete is intentionally idempotent. A stale library row
                    # can point at a UID that was already moved by a previous
                    # click or by another mailbox client; it is already gone
                    # from the requested folder, so do not trap the UI on a
                    # permanent “Email not found” error.
                    _index_delete(owner, account_id, folder, str(uid))
                    _invalidate_list_cache(account_id, folder)
                    return {"success": True, "already_deleted": True}
                trash_folder = _resolve_mail_folder(conn, "Trash", "trash")
                # A few providers expose no special-use Trash mailbox. Create
                # the conventional folder before attempting the move so the
                # kebab action still means “move to Trash”, never “delete
                # permanently as a fallback”.
                _, folder_names = _list_imap_folders(conn)
                if trash_folder not in folder_names:
                    try:
                        conn.create_folder("Trash")
                        trash_folder = "Trash"
                    except Exception:
                        pass
                if not _move_email_message(conn, resolved_uid, trash_folder, role="trash"):
                    logger.warning("Email delete Trash move failed uid=%s resolved_uid=%s folder=%s trash=%s", uid, resolved_uid, folder, trash_folder)
                    return {"success": False, "error": "Could not move email to Trash"}
            _index_delete(owner, account_id, folder, resolved_uid)
            if resolved_uid != str(uid):
                _index_delete(owner, account_id, folder, str(uid))
            _invalidate_list_cache(account_id)
            return {"success": True}
        except Exception as e:
            logger.error(f"Failed to delete email {uid}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.delete("/delete-permanent/{uid}")
    @on_mail_thread
    def delete_email_permanent(uid: str, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_browser_session_owner)):
        """Permanently delete an email (no Trash)."""
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder)
                if not _uid_exists(conn, uid):
                    return {"success": False, "error": "Email not found"}
                if not conn.can_expunge_uids():
                    return {"success": False, "error": _NO_UID_EXPUNGE_ERROR}
                if not conn.delete_uids([uid]):
                    return {"success": False, "error": "The mail server refused to delete the email"}
            _index_delete(owner, account_id, folder, uid)
            _invalidate_list_cache(account_id, folder)
            return {"success": True}
        except Exception as e:
            logger.error(f"Failed to permanently delete email {uid}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/delete-bulk")
    @on_mail_thread
    def delete_email_bulk(data: dict, owner: str = Depends(require_email_browser_session)):
        """Move a selected batch to Trash using one IMAP connection."""
        payload = data or {}
        folder = str(payload.get("folder") or "INBOX").strip() or "INBOX"
        account_id = payload.get("account_id") or None
        if account_id:
            _assert_owns_account(account_id, owner)
        uids = []
        seen = set()
        for raw_uid in payload.get("uids") or []:
            uid = str(raw_uid or "").strip()
            if uid and uid not in seen and uid.isdigit():
                seen.add(uid)
                uids.append(uid)
        if not uids:
            return {"success": False, "error": "No email UIDs provided", "deleted_uids": [], "failed_uids": []}
        deleted_uids = []
        failed_uids = []
        trash_folder = None
        try:
            with _imap(account_id, owner=owner) as conn:
                if conn.try_select(folder, readonly=False) is None:
                    return {"success": False, "error": "Could not open email folder", "deleted_uids": [], "failed_uids": uids}
                trash_folder = _resolve_mail_folder(conn, "Trash", "trash")
                # Some accounts have no special-use Trash mailbox. Create a
                # normal Trash folder when the provider permits it.
                _, folder_names = _list_imap_folders(conn)
                if trash_folder not in folder_names:
                    try:
                        conn.create_folder("Trash")
                        trash_folder = "Trash"
                    except Exception:
                        pass
                pending_expunge = []
                preexisting_deleted = set()
                for uid in uids:
                    try:
                        if not _uid_exists(conn, uid):
                            failed_uids.append(uid)
                            continue
                        if not conn.try_move([uid], trash_folder):
                            if not conn.try_copy([uid], trash_folder):
                                # Bulk Delete means move to Trash. Never remove
                                # the original without a recoverable Trash copy.
                                failed_uids.append(uid)
                                continue
                            if _uid_has_deleted_flag(conn, uid):
                                preexisting_deleted.add(uid)
                            if conn.try_store([uid], ["\\Deleted"], add=True) is None:
                                failed_uids.append(uid)
                                continue
                            # Keep the local index until the server confirms
                            # that the copied originals have been removed.
                            pending_expunge.append(uid)
                            continue
                        deleted_uids.append(uid)
                        _index_delete(owner, account_id, folder, uid)
                    except Exception:
                        failed_uids.append(uid)
                        logger.debug("Bulk email delete failed for uid=%s", uid, exc_info=True)
                if pending_expunge:
                    expunge_ok = False
                    # Attempt selective RFC 4315 UID EXPUNGE so unrelated messages
                    # carrying \Deleted in the selected mailbox are never expunged.
                    # Mailbox-wide EXPUNGE is strictly avoided to eliminate TOCTOU races
                    # where concurrent clients mark unrelated messages \Deleted.
                    try:
                        conn.expunge(pending_expunge)
                        expunge_ok = True
                    except Exception:
                        logger.debug("Selective UID EXPUNGE failed", exc_info=True)
                        expunge_ok = False

                    if expunge_ok:
                        for uid in pending_expunge:
                            deleted_uids.append(uid)
                            _index_delete(owner, account_id, folder, uid)
                    else:
                        # Prioritize preservation over cleanup: unflag \Deleted from our
                        # copied messages so future EXPUNGE operations do not destroy them.
                        # Do not remove a pre-existing \Deleted flag present before this operation.
                        for uid in pending_expunge:
                            if uid not in preexisting_deleted:
                                try:
                                    conn.try_store([uid], ["\\Deleted"], add=False)
                                except Exception:
                                    pass
                        failed_uids.extend(pending_expunge)
            if not deleted_uids:
                return {"success": False, "error": "Failed to delete requested emails", "deleted_uids": [], "failed_uids": failed_uids}
            res = {"success": True, "deleted_uids": deleted_uids, "failed_uids": failed_uids}
            if failed_uids:
                res["error"] = "Mail operation partially failed"
            return res
        except Exception as e:
            logger.error(f"Failed to bulk delete emails: {e}")
            failed_all = [u for u in uids if u not in deleted_uids]
            return {
                "success": bool(deleted_uids),
                "error": "Mail operation failed" if not deleted_uids else "Mail operation partially failed",
                "deleted_uids": deleted_uids,
                "failed_uids": failed_all,
            }
        finally:
            if deleted_uids:
                _invalidate_list_cache(account_id, folder)
                if trash_folder:
                    _invalidate_list_cache(account_id, trash_folder)

    @router.delete("/odysseus/reminders")
    @on_mail_thread
    def delete_odysseus_reminder_emails(
        account_id: str | None = Query(None),
        permanent: bool = Query(False),
        owner: str = Depends(require_email_browser_session_owner),
    ):
        """Delete email messages stamped as Odysseus reminders."""
        if account_id:
            _assert_owns_account(account_id, owner)
        deleted = 0
        failed = 0
        folders_checked = []
        try:
            cfg = _get_email_config(account_id, owner=owner)
            own_addrs = [
                (cfg.get("from_address") or "").strip(),
                (cfg.get("smtp_user") or "").strip(),
                (cfg.get("imap_user") or "").strip(),
            ]
            own_addrs = [a for i, a in enumerate(own_addrs) if a and a not in own_addrs[:i]]

            def _search_quote(value: str) -> str:
                return '"' + (value or "").replace("\\", "\\\\").replace('"', '\\"') + '"'

            def _reminder_uids(conn, criteria: str) -> set[str]:
                return set(_search_uids(conn, criteria) or [])

            with _imap(account_id, owner=owner) as conn:
                sent_folder = _detect_sent_folder(conn)
                candidates = ["INBOX", sent_folder, "All Mail", "[Gmail]/All Mail"]
                seen = set()
                for folder_name in candidates:
                    if not folder_name or folder_name in seen:
                        continue
                    seen.add(folder_name)
                    try:
                        if conn.try_select(folder_name) is None:
                            continue
                        folders_checked.append(folder_name)
                        uids = set()
                        # Match the Reminders filter: new messages have the
                        # explicit kind header, and subject fallback catches
                        # clients/providers that stripped custom headers.
                        uids.update(_reminder_uids(conn, f'(HEADER X-Odysseus-Kind {_search_quote("reminder")})'))
                        uids.update(_reminder_uids(conn, f'(SUBJECT {_search_quote("Reminder (Odysseus):")})'))
                        for addr in own_addrs:
                            addr_q = _search_quote(addr)
                            uids.update(_reminder_uids(conn, f'(FROM {addr_q} SUBJECT {_search_quote("Reminder (Odysseus):")})'))
                            # Legacy reminders created before the Odysseus
                            # prefix still came from this mailbox as
                            # "Reminder: ..."; include them in Clear without
                            # sweeping unrelated external reminder emails.
                            uids.update(_reminder_uids(conn, f'(FROM {addr_q} SUBJECT {_search_quote("Reminder:")})'))
                        if not uids:
                            continue
                        if not conn.can_expunge_uids():
                            failed += len(uids)
                            continue
                        ordered = sorted(uids, key=lambda b: int(b))
                        if not permanent:
                            for uid in ordered:
                                # Keep a Trash copy when the server allows it;
                                # the original is removed either way, as before.
                                conn.try_copy([uid], "Trash")
                        if conn.delete_uids(ordered):
                            deleted += len(ordered)
                        else:
                            failed += len(ordered)
                    except Exception as e:
                        logger.warning(f"Skipped reminder cleanup in {folder_name!r}: {e}")
            _invalidate_list_cache(account_id)
            if failed and not deleted:
                return {"success": False, "error": "The mail server could not delete the reminder emails",
                        "deleted": 0, "failed": failed, "folders_checked": folders_checked}
            return {"success": True, "deleted": deleted, "folders_checked": folders_checked,
                    **({"failed": failed} if failed else {})}
        except Exception as e:
            logger.error(f"delete_odysseus_reminder_emails failed: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/move/{uid}")
    @on_mail_thread
    def move_email(uid: str, folder: str = Query("INBOX"), dest: str = Query(...), account_id: str | None = Query(None), owner: str = Depends(require_email_browser_session_owner)):
        """Move an email to another folder."""
        fixture_ok = _fixture_email_update(uid, owner, source_folder=folder, folder=dest)
        if fixture_ok is not None:
            return {"success": bool(fixture_ok), **({} if fixture_ok else {"error": f"Failed to move to {dest}"})}
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder)
                if not _move_email_message(conn, uid, dest):
                    return {"success": False, "error": f"Failed to move to {dest}"}
            _index_delete(owner, account_id, folder, uid)
            _invalidate_list_cache(account_id)
            return {"success": True}
        except Exception as e:
            logger.error(f"Failed to move email {uid} to {dest}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.get("/folders")
    async def list_folders(
        account_id: str | None = Query(None),
        cached_only: int = Query(0),
        owner: str = Depends(require_email_read),
    ):
        """List IMAP folders."""
        if _fixture_email_enabled():
            return {"folders": ["INBOX", "Archive", "Sent"], "sync": {"source": "local"}}
        cached = _folder_cache_get(account_id, owner)
        if cached is not None:
            payload = dict(cached)
            sync_meta = dict(payload.get("sync") or {})
            sync_meta["source"] = "folder_cache"
            payload["sync"] = sync_meta
            return payload
        if cached_only:
            stale = _folder_cache_get_stale(account_id, owner)
            if stale:
                payload = dict(stale)
                sync_meta = dict(payload.get("sync") or {})
                sync_meta["source"] = "folder_cache_stale"
                payload["sync"] = sync_meta
                return payload
            return {
                "folders": ["INBOX", "Sent", "Archive"],
                "sync": {"source": "folder_cached_only_fallback"},
            }

        def _list_folders_sync():
            status = "OK"
            with _imap(account_id, owner=owner) as conn:
                try:
                    listing = conn.list_folders()
                except _email_imap.IMAPClientError as exc:
                    if isinstance(exc, imaplib.IMAP4.abort):
                        raise
                    listing, status = [], "NO"
            result = []
            for _flags, _delimiter, name in listing:
                name = name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)
                if name:
                    result.append(name)
            return {
                "folders": result,
                "sync": {
                    "source": "imap",
                    "updated_at": datetime.utcnow().isoformat() + "Z",
                    "status": status,
                },
            }

        try:
            payload = await _asyncio.wait_for(run_mail(_list_folders_sync), timeout=_LIST_FOLDERS_TIMEOUT_SECONDS)
            _folder_cache_put(account_id, owner, payload)
            return payload
        except _asyncio.TimeoutError:
            logger.warning(f"list_folders timed out for account={account_id or 'default'} owner={owner}")
            stale = _folder_cache_get_stale(account_id, owner)
            if stale:
                payload = dict(stale)
                sync_meta = dict(payload.get("sync") or {})
                sync_meta["source"] = "folder_cache_stale"
                sync_meta["warning"] = "Folder list timed out"
                payload["sync"] = sync_meta
                return payload
            return {
                "folders": ["INBOX", "Sent", "Archive"],
                "error": "Folder list timed out",
                "sync": {"source": "folder_timeout_fallback"},
            }
        except Exception as e:
            logger.error(f"list_folders failed: {e}")
            return {"folders": [], "error": "Mail operation failed"}

    @router.post("/mark-answered/{uid}")
    @on_mail_thread
    def mark_answered(uid: str, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_browser_session_owner)):
        """Mark an email as answered (set \\Answered flag)."""
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder)
                if not _store_email_flag(conn, uid, "\\Answered", add=True):
                    return {"success": False, "error": "Email not found"}
            _index_update_flags(owner, account_id, folder, uid, "\\Answered", True)
            _clear_done_response_tags(owner, account_id, folder, uid)
            _invalidate_list_cache(account_id, folder)
            return {"success": True}
        except Exception as e:
            logger.error(f"Failed to mark answered {uid}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/clear-answered/{uid}")
    @on_mail_thread
    def clear_answered(uid: str, folder: str = Query("INBOX"), account_id: str | None = Query(None), owner: str = Depends(require_email_browser_session_owner)):
        """Clear the \\Answered flag from an email."""
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder)
                if not _store_email_flag(conn, uid, "\\Answered", add=False):
                    return {"success": False, "error": "Email not found"}
            _index_update_flags(owner, account_id, folder, uid, "\\Answered", False)
            _invalidate_list_cache(account_id, folder)
            return {"success": True}
        except Exception as e:
            logger.error(f"Failed to clear answered {uid}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/compose-upload")
    async def compose_upload(file: UploadFile = File(...), owner: str = Depends(require_email_browser_session)):
        """Upload a file for attaching to a compose email. Returns a token."""
        try:
            # Sanitize filename and generate a unique token
            safe_name = re.sub(r"[^\w\s\-.]", "_", file.filename or "file").strip()
            token = f"{uuid.uuid4().hex}_{safe_name}"
            filepath = COMPOSE_UPLOADS_DIR / token
            content = await read_upload_limited(file, EMAIL_COMPOSE_UPLOAD_MAX_BYTES, "Attachment")
            with open(filepath, "wb") as f:
                f.write(content)
            return {
                "success": True,
                "token": token,
                "filename": safe_name,
                "size": len(content),
            }
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to upload attachment: {e}")
            return {"success": False, "error": "Mail operation failed"}

    def _safe_compose_filename(name: str, fallback: str = "attachment") -> str:
        safe_name = re.sub(r"[^\w\s\-.]", "_", Path(str(name or fallback)).name).strip(". ")[:180]
        return safe_name or fallback

    def _stage_compose_bytes(filename: str, content: bytes) -> dict:
        if len(content) > EMAIL_COMPOSE_UPLOAD_MAX_BYTES:
            raise HTTPException(status_code=413, detail="Attachment too large")
        safe_name = _safe_compose_filename(filename)
        token = f"{uuid.uuid4().hex}_{safe_name}"
        filepath = COMPOSE_UPLOADS_DIR / token
        with open(filepath, "wb") as f:
            f.write(content)
        return {"success": True, "token": token, "filename": safe_name, "size": len(content)}

    def _stage_compose_file(filename: str, src: Path) -> dict:
        if not src.exists() or not src.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        size = src.stat().st_size
        if size > EMAIL_COMPOSE_UPLOAD_MAX_BYTES:
            raise HTTPException(status_code=413, detail="Attachment too large")
        safe_name = _safe_compose_filename(filename)
        token = f"{uuid.uuid4().hex}_{safe_name}"
        dest = COMPOSE_UPLOADS_DIR / token
        import shutil as _shutil
        _shutil.copyfile(str(src), str(dest))
        return {"success": True, "token": token, "filename": safe_name, "size": size}

    def _load_odysseus_attachment_source(db, kind: str, item_id: str, owner: str):
        from core.database import Document as _Doc, GalleryImage as _GI
        from core.database import Session as _Sess

        if kind == "document":
            doc = db.query(_Doc).filter(_Doc.id == item_id, _Doc.is_active == True).first()
            if not doc:
                raise HTTPException(status_code=404, detail="Document not found")
            if owner:
                if doc.owner and doc.owner != owner:
                    raise HTTPException(status_code=404, detail="Document not found")
                if not doc.owner and doc.session_id:
                    sess = db.query(_Sess).filter(_Sess.id == doc.session_id).first()
                    if sess and sess.owner and sess.owner != owner:
                        raise HTTPException(status_code=404, detail="Document not found")
            lang = (doc.language or "text").strip().lower()
            ext = {
                "markdown": "md",
                "email": "eml",
                "json": "json",
                "yaml": "yaml",
                "yml": "yml",
                "html": "html",
                "csv": "csv",
                "xml": "xml",
                "text": "txt",
            }.get(lang, "txt")
            base = _safe_compose_filename(doc.title or "document", "document")
            if not base.lower().endswith(f".{ext}"):
                base = f"{base}.{ext}"
            return {"filename": base, "content": (doc.current_content or "").encode("utf-8")}

        if kind == "gallery":
            img = db.query(_GI).filter(_GI.id == item_id, _GI.is_active == True).first()
            if not img:
                raise HTTPException(status_code=404, detail="Image not found")
            if owner and img.owner and img.owner != owner:
                raise HTTPException(status_code=404, detail="Image not found")
            from routes.gallery.gallery_routes import _gallery_image_path
            src = _gallery_image_path(img.filename)
            if not src.exists() or not src.is_file():
                raise HTTPException(status_code=404, detail="Image file not found")
            return {"filename": _safe_compose_filename(img.filename or "gallery-image.png"), "path": src}

        raise HTTPException(status_code=400, detail="Unknown attachment kind")

    @router.post("/compose-from-odysseus")
    async def compose_from_odysseus(data: dict, owner: str = Depends(require_email_browser_session)):
        """Stage an Odysseus document or gallery image as a compose upload."""
        kind = str(data.get("kind") or "").strip().lower()
        item_id = str(data.get("id") or "").strip()
        if kind not in {"document", "gallery"} or not item_id:
            raise HTTPException(status_code=400, detail="Expected kind and id")
        try:
            from core.database import SessionLocal as _SL

            db = _SL()
            try:
                src = _load_odysseus_attachment_source(db, kind, item_id, owner)
                if "path" in src:
                    return _stage_compose_file(src["filename"], src["path"])
                return _stage_compose_bytes(src["filename"], src["content"])
            finally:
                db.close()
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to stage Odysseus attachment {kind}/{item_id}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/compose-from-odysseus-zip")
    async def compose_from_odysseus_zip(data: dict, owner: str = Depends(require_email_browser_session)):
        """Stage several Odysseus documents/gallery images as one zip attachment."""
        raw_items = data.get("items") or []
        if not isinstance(raw_items, list) or not raw_items:
            raise HTTPException(status_code=400, detail="Expected items")
        if len(raw_items) > 100:
            raise HTTPException(status_code=400, detail="Too many attachments")
        try:
            from core.database import SessionLocal as _SL

            db = _SL()
            try:
                buf = io.BytesIO()
                used_names: dict[str, int] = {}

                def unique_name(name: str) -> str:
                    safe = _safe_attachment_zip_name(name, "attachment")
                    stem = Path(safe).stem or "attachment"
                    suffix = Path(safe).suffix
                    idx = used_names.get(safe, 0)
                    used_names[safe] = idx + 1
                    if idx == 0:
                        return safe
                    return f"{stem}-{idx + 1}{suffix}"

                with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for item in raw_items:
                        if not isinstance(item, dict):
                            continue
                        kind = str(item.get("kind") or "").strip().lower()
                        item_id = str(item.get("id") or "").strip()
                        if kind not in {"document", "gallery"} or not item_id:
                            continue
                        src = _load_odysseus_attachment_source(db, kind, item_id, owner)
                        zname = unique_name(src["filename"])
                        if "path" in src:
                            zf.write(src["path"], arcname=zname)
                        else:
                            zf.writestr(zname, src["content"])
                content = buf.getvalue()
                if not content:
                    raise HTTPException(status_code=400, detail="No valid attachments")
                return _stage_compose_bytes("odysseus-attachments.zip", content)
            finally:
                db.close()
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to stage Odysseus zip attachment: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/compose-from-attachment/{uid}/{index}")
    @on_mail_thread
    def compose_from_attachment(
        uid: str,
        index: int,
        folder: str = Query("INBOX"),
        account_id: str | None = Query(None),
        owner: str = Depends(require_email_browser_session_owner),
    ):
        """Stage an existing email attachment as a compose upload.

        Used by Forward so original attachments are sent as real attachments,
        not just shown as source-email chips.
        """
        try:
            with _imap(account_id, owner=owner) as conn:
                conn.try_select(folder, readonly=True)
                raw = _fetch_message_bytes(conn, uid)
            if raw is None:
                return {"success": False, "error": "Email not found"}
            msg = email_mod.message_from_bytes(raw)
            target_dir = attachment_extract_dir(folder, uid, owner=owner, account_id=account_id)
            filepath = _extract_attachment_to_disk(msg, index, target_dir)
            if not filepath:
                return {"success": False, "error": f"Attachment index {index} not found"}
            safe_name = re.sub(r"[^\w\s\-.]", "_", filepath.name or "attachment").strip() or "attachment"
            token = f"{uuid.uuid4().hex}_{safe_name}"
            dest = COMPOSE_UPLOADS_DIR / token
            import shutil as _shutil
            _shutil.copyfile(str(filepath), str(dest))
            return {
                "success": True,
                "token": token,
                "filename": safe_name,
                "size": dest.stat().st_size,
            }
        except Exception as e:
            logger.error(f"Failed to stage forwarded attachment {uid}/{index}: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.delete("/compose-upload/{token}")
    async def delete_compose_upload(token: str, owner: str = Depends(require_email_browser_session)):
        """Delete a staged compose upload."""
        try:
            filepath = _confine_compose_upload_path(token)
            if filepath is not None and filepath.is_file():
                filepath.unlink()
            return {"success": True}
        except Exception as e:
            logger.error(f"delete_compose_upload {token!r} failed: {e}")
            return {"success": False, "error": "Mail operation failed"}

    async def _send_email_sync(
        to, cc, bcc, subject, body, in_reply_to, references, attachments,
        account_id=None, owner="", odysseus_kind=None, odysseus_ref=None,
    ):
        """Shared send logic used by both /send and scheduled delivery.

        SECURITY: callers MUST pass `owner` (the authed user) so the config
        lookup is scoped — otherwise the fallback picks whichever account
        happens to be is_default globally and the message ships through
        someone else's SMTP creds + From-address.
        """
        cfg = _resolve_send_config(account_id, owner=owner)
        to = _normalize_addr_field(to or "")
        cc = _normalize_addr_field(cc or "")
        bcc = _normalize_addr_field(bcc or "")
        outer = _mime_build_outbound(
            from_header=(cfg.get("display_name") or "", cfg["from_address"]),
            to=to,
            cc=cc,
            subject=subject or "",
            date=datetime.utcnow().strftime("%a, %d %b %Y %H:%M:%S +0000"),
            text=body or "",
            html_body=_md_to_email_html(body or ""),
            attachments=_compose_upload_attachments(attachments),
        )
        _apply_odysseus_headers(outer, odysseus_kind or "scheduled", odysseus_ref)
        if in_reply_to:
            outer["In-Reply-To"] = in_reply_to
        if references:
            outer["References"] = references

        recipients = _envelope_recipients(to, cc, bcc)

        _send_smtp_message(cfg, cfg["from_address"], recipients, outer.as_string())
        _record_sent_recipients(owner, to, cc, bcc)

        _cleanup_compose_uploads(attachments)

    @router.post("/schedule")
    async def schedule_email(req: dict, owner: str = Depends(require_email_send)):
        """Schedule an email to be sent at a specific time. ISO8601 UTC."""
        import sqlite3
        import uuid as _uuid
        try:
            send_at = req.get("send_at")
            if not send_at:
                return {"success": False, "error": "send_at required (ISO8601 UTC)"}
            # Body-based account_id — dep can't see it, check here.
            _acct = req.get("account_id")
            if _acct:
                _assert_owns_account(_acct, owner)
            # Validate parseable + reject past times (the poller fires
            # anything in the past immediately on the next tick — a
            # 1970-dated schedule would deliver right now).
            from datetime import datetime as _dt, timezone as _tz
            try:
                parsed_at = _dt.fromisoformat(send_at.replace("Z", "+00:00"))
            except ValueError:
                return {"success": False, "error": "send_at must be ISO8601"}
            now_utc = _dt.now(_tz.utc) if parsed_at.tzinfo else _dt.utcnow()
            # Tiny 30s grace so a user clicking Send right at the chosen
            # minute doesn't trip the past-time guard.
            if parsed_at < now_utc:
                return {"success": False, "error": "send_at must be in the future"}
            # Normalize to naive UTC before storing: the poller selects due
            # rows with a lexicographic string compare against a naive
            # datetime.utcnow().isoformat(), so storing the raw client string
            # makes "+02:00" schedules fire hours late, negative offsets fire
            # hours early, and a "Z" suffix compares after the fractional
            # seconds of the poller timestamp.
            if parsed_at.tzinfo:
                parsed_at = parsed_at.astimezone(_tz.utc).replace(tzinfo=None)
            send_at = parsed_at.isoformat()

            sid = _uuid.uuid4().hex[:16]
            conn = sqlite3.connect(SCHEDULED_DB)
            conn.execute("""
                INSERT INTO scheduled_emails
                (id, to_addr, cc, bcc, subject, body, in_reply_to, references_hdr, attachments, send_at, created_at, status, account_id, odysseus_kind, owner)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """, (
                sid,
                req.get("to", ""),
                req.get("cc") or None,
                req.get("bcc") or None,
                req.get("subject") or "",
                req.get("body") or "",
                req.get("in_reply_to") or None,
                req.get("references") or None,
                json.dumps(req.get("attachments") or []),
                send_at,
                datetime.utcnow().isoformat(),
                req.get("account_id") or None,
                req.get("odysseus_kind") or "scheduled",
                owner or "",
            ))
            conn.commit()
            conn.close()
            logger.info(f"Scheduled email {sid} for {send_at}")
            return {"success": True, "id": sid, "send_at": send_at}
        except Exception as e:
            logger.error(f"Failed to schedule email: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.get("/scheduled")
    async def list_scheduled(owner: str = Depends(require_email_read)):
        """List scheduled emails that are waiting, being sent, or need attention."""
        import sqlite3
        try:
            conn = sqlite3.connect(SCHEDULED_DB)
            rows = conn.execute("""
                SELECT id, to_addr, cc, subject, send_at, created_at, status, error
                FROM scheduled_emails
                WHERE status IN ('pending', 'sending', 'failed', 'unknown') AND owner = ?
                ORDER BY send_at ASC
            """, (owner or "",)).fetchall()
            conn.close()
            return {"scheduled": [
                {
                    "id": r[0], "to": r[1], "cc": r[2], "subject": r[3],
                    "send_at": r[4], "created_at": r[5], "status": r[6], "error": r[7],
                } for r in rows
            ]}
        except Exception as e:
            logger.error(f"list_scheduled failed: {e}")
            return {"scheduled": [], "error": "Mail operation failed"}

    @router.delete("/scheduled/{sid}")
    async def cancel_scheduled(sid: str, owner: str = Depends(require_email_send)):
        """Cancel a scheduled email, or remove one that was not sent."""
        import sqlite3
        try:
            conn = sqlite3.connect(SCHEDULED_DB)
            cur = conn.execute(
                "DELETE FROM scheduled_emails "
                "WHERE id = ? AND status IN ('pending', 'failed', 'unknown') AND owner = ?",
                (sid, owner or ""),
            )
            conn.commit()
            affected = cur.rowcount
            conn.close()
            if not affected:
                return {"success": False, "error": "The message is already being sent or no longer scheduled"}
            return {"success": True}
        except Exception as e:
            logger.error(f"cancel_scheduled {sid!r} failed: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/scheduled/{sid}/send-again")
    async def send_scheduled_again(sid: str, owner: str = Depends(require_email_send)):
        """Queue a message that failed, or whose delivery is not known, for
        the next poll. Only ever done at the user's request."""
        import sqlite3
        try:
            conn = sqlite3.connect(SCHEDULED_DB)
            cur = conn.execute(
                """UPDATE scheduled_emails
                   SET status = 'pending', send_at = ?, error = NULL, claimed_at = NULL
                   WHERE id = ? AND status IN ('failed', 'unknown') AND owner = ?""",
                (datetime.utcnow().isoformat(), sid, owner or ""),
            )
            conn.commit()
            affected = cur.rowcount
            conn.close()
            if not affected:
                return {"success": False, "error": "The message is already being sent or no longer scheduled"}
            return {"success": True}
        except Exception as e:
            logger.error(f"send_scheduled_again {sid!r} failed: {e}")
            return {"success": False, "error": "Mail operation failed"}

    # ── Agent send-confirm: list/approve/cancel ──────────────────────────
    # When `agent_email_confirm` is on, the MCP send_email tool drops the
    # composed email into scheduled_emails with status='agent_draft' (a
    # far-future send_at so the poller never picks it up). These endpoints
    # let the chat UI surface them for the user and either approve (flip
    # to status='pending' with send_at=now so the poller delivers it) or
    # cancel (status='cancelled').
    @router.get("/pending")
    async def list_pending_agent_drafts(owner: str = Depends(require_email_read)):
        import sqlite3
        try:
            conn = sqlite3.connect(SCHEDULED_DB)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT id, to_addr, subject, body, created_at, account_id
                   FROM scheduled_emails
                   WHERE status = 'agent_draft' AND owner = ?
                   ORDER BY created_at DESC""",
                (owner or "",),
            ).fetchall()
            conn.close()
            return {"pending": [dict(r) for r in rows]}
        except Exception as e:
            logger.error(f"list_pending_agent_drafts failed: {e}")
            return {"pending": [], "error": "Mail operation failed"}

    @router.post("/pending/{sid}/approve")
    async def approve_agent_draft(sid: str, owner: str = Depends(require_email_browser_session)):
        """Approve a draft staged by the agent: flip status → pending and
        backdate send_at so the scheduled-send poller picks it up
        immediately."""
        import sqlite3
        try:
            conn = sqlite3.connect(SCHEDULED_DB)
            cur = conn.execute(
                """UPDATE scheduled_emails
                   SET status = 'pending', send_at = ?
                   WHERE id = ? AND status = 'agent_draft' AND owner = ?""",
                (datetime.utcnow().isoformat(), sid, owner or ""),
            )
            conn.commit()
            affected = cur.rowcount
            conn.close()
            if not affected:
                return {"success": False, "error": "Draft not found or already handled"}
            return {"success": True}
        except Exception as e:
            logger.error(f"approve_agent_draft {sid!r} failed: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.delete("/pending/{sid}")
    async def cancel_agent_draft(sid: str, owner: str = Depends(require_email_draft)):
        """Discard a draft the agent staged for approval."""
        import sqlite3
        try:
            conn = sqlite3.connect(SCHEDULED_DB)
            cur = conn.execute(
                """UPDATE scheduled_emails SET status = 'cancelled'
                   WHERE id = ? AND status = 'agent_draft' AND owner = ?""",
                (sid, owner or ""),
            )
            conn.commit()
            affected = cur.rowcount
            conn.close()
            if not affected:
                return {"success": False, "error": "Draft not found or already handled"}
            return {"success": True}
        except Exception as e:
            logger.error(f"cancel_agent_draft {sid!r} failed: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.get("/resolve-contact")
    @on_mail_thread
    def resolve_contact(name: str = Query(..., description="Name to search for"), owner: str = Depends(require_email_read)):
        """Search Sent folder for a contact by name. Returns matching email addresses."""
        try:
            with _imap(owner=owner) as conn:
                matches = {}
                for folder in ["Sent", "INBOX", "Drafts"]:
                    try:
                        if conn.try_select(folder, readonly=True) is None:
                            continue
                        all_uids = _search_uids(conn, "ALL")
                        if not all_uids:
                            continue
                        uids = all_uids[-_CONTACT_RESOLVE_SCAN:]
                        for uid in reversed(uids):
                            try:
                                fetched = _fetch_uids(conn, [uid], ["BODY.PEEK[HEADER.FIELDS (FROM TO CC)]"])
                                if fetched is None:
                                    continue
                                # Servers echo the section in their own spelling
                                # (Gmail quotes the field names); take the literal.
                                raw = next(
                                    (v for k, v in (fetched.get(uid) or {}).items()
                                     if isinstance(k, bytes) and k.upper().startswith(b"BODY[") and isinstance(v, bytes)),
                                    b"",
                                )
                                hdr = email_mod.message_from_bytes(raw)
                                for field in ["From", "To", "Cc"]:
                                    val = _decode_header(hdr.get(field, ""))
                                    if not val:
                                        continue
                                    for part in val.split(","):
                                        part = part.strip()
                                        if name.lower() in part.lower():
                                            addr_match = re.search(r'<([^>]+)>', part)
                                            addr = addr_match.group(1) if addr_match else part
                                            addr = addr.strip().lower()
                                            if addr and "@" in addr:
                                                display = part.split("<")[0].strip().strip('"') or addr
                                                if addr not in matches:
                                                    matches[addr] = display
                            except Exception:
                                continue
                    except Exception:
                        continue
                    if len(matches) >= _CONTACT_RESOLVE_MAX_MATCHES:
                        break
                results = [{"email": addr, "name": display} for addr, display in matches.items()]
                return {"contacts": results[:10], "query": name}
        except Exception as e:
            logger.error(f"resolve_contact {name!r} failed: {e}")
            return {"contacts": [], "error": "Mail operation failed"}

    @router.post("/send")
    async def send_email(req: SendEmailRequest, background_tasks: BackgroundTasks, owner: str = Depends(require_email_send)):
        """Queue an email for SMTP delivery. Returns immediately; send runs in background.

        Uses req.account_id to pick the sending account (falls back to default)."""
        # Body-based account_id — dep can't see it, check here.
        if req.account_id:
            _assert_owns_account(req.account_id, owner)

        try:
            cfg = _resolve_send_config(req.account_id, owner=owner)
        except Exception as e:
            logger.warning(f"No SMTP-capable account resolved: {e}")
            return {"success": False, "error": "No SMTP-capable email account configured"}

        # Use 'mixed' if we have attachments, 'alternative' otherwise
        has_attachments = bool(req.attachments)
        logger.info(
            "Sending email account=%s from=%s via=%s to=%s: subject=%r, attachments=%s",
            cfg.get("account_id") or req.account_id or "default",
            cfg.get("from_address") or cfg.get("smtp_user") or "",
            cfg.get("smtp_host") or "",
            req.to,
            req.subject,
            req.attachments,
        )
        req.to = _normalize_addr_field(req.to or "")
        req.cc = _normalize_addr_field(req.cc or "")
        req.bcc = _normalize_addr_field(req.bcc or "")
        # Plain + HTML body. Escape user content so a `<script>` or
        # `<img onerror=...>` paste in compose doesn't end up as live HTML
        # in the recipient's MUA. HTML part: prefer the WYSIWYG composer's
        # HTML (sanitized via allowlist); otherwise render the markdown body.
        # Both routes escape untrusted text, so neither can introduce live
        # script/handlers.
        _html_part = (_sanitize_email_html(req.body_html) if req.body_html else None) \
            or _md_to_email_html(req.body)
        outer = _mime_build_outbound(
            from_header=(cfg.get("display_name") or "", cfg["from_address"]),
            to=req.to,
            cc=req.cc,
            subject=req.subject,
            date=datetime.utcnow().strftime("%a, %d %b %Y %H:%M:%S +0000"),
            text=req.body,
            html_body=_html_part,
            attachments=_compose_upload_attachments(req.attachments) if has_attachments else (),
        )
        # Use a real domain in the Message-ID: some receiving providers accept
        # SMTP delivery but silently discard local-only domains.
        outer["Message-ID"] = _mime_message_id_for(cfg.get("from_address") or "")

        if req.in_reply_to:
            outer["In-Reply-To"] = req.in_reply_to
        if req.references:
            outer["References"] = req.references
        if req.odysseus_kind:
            _apply_odysseus_headers(outer, req.odysseus_kind)

        # Build recipient list (parse the address grammar so display names with
        # commas don't get split into broken envelope addresses)
        recipients = _envelope_recipients(req.to, req.cc, req.bcc)

        # Serialize what the background task needs so the request object can be GC'd
        outer_bytes = outer.as_bytes()
        outer_str = outer.as_string()
        _from = cfg["from_address"]
        _smtp_host = cfg["smtp_host"]
        _recipients = list(recipients)
        _to_label = req.to
        _cc_label = req.cc
        _bcc_label = req.bcc
        _subject = req.subject
        _atts = list(req.attachments or [])
        _message_id = str(outer["Message-ID"])

        _account_id = cfg.get("account_id") or req.account_id  # capture for the IMAP append in the closure
        _in_reply_to = (req.in_reply_to or "").strip()
        _source_uid = (req.source_uid or "").strip()
        _source_folder = (req.source_folder or "INBOX").strip() or "INBOX"
        _draft_uid = (req.draft_uid or "").strip()
        _draft_folder = (req.draft_folder or "").strip()

        def _deliver():
            try:
                _send_smtp_message(
                    # The whole resolved config: its ``owner`` decides whether
                    # a private (LAN) mail server is allowed (#84).
                    {**cfg, "account_id": _account_id},
                    _from,
                    _recipients,
                    outer_str,
                )
                logger.info(
                    "Email sent account=%s from=%s via=%s to=%s: %s",
                    _account_id or "default",
                    _from,
                    _smtp_host,
                    _to_label,
                    _subject,
                )
                _record_sent_recipients(owner, _to_label, _cc_label, _bcc_label)
                delivery_result = {
                    "success": True,
                    "account_id": cfg.get("account_id") or _account_id,
                    "sent_folder": None,
                    "sent_uid": None,
                    "message_id": _message_id,
                }
                try:
                    with _imap(_account_id, owner=owner) as imap:
                        sent_folder = _detect_sent_folder(imap)
                        sent_uid = None
                        sent_append_ok = False
                        try:
                            sent_uid = imap.append_message(sent_folder, outer_bytes, flags=("\\Seen",))
                            sent_append_ok = True
                        except _email_imap.IMAPClientError as append_exc:
                            if isinstance(append_exc, imaplib.IMAP4.abort):
                                raise
                            logger.warning(f"IMAP APPEND to {sent_folder!r} refused: {append_exc}")
                        if not sent_uid:
                            sent_uid = _find_uid_by_message_id(imap, sent_folder, _message_id)
                        try:
                            _note_sent_message(owner, _account_id, sent_folder, sent_uid, outer_bytes)
                        except Exception:
                            logger.debug("Sent list refresh skipped", exc_info=True)
                        # Auto-mark the source email as Answered/done so it
                        # disappears from "undone" filters.
                        if _source_uid:
                            try:
                                source_selected = imap.try_select(_source_folder, readonly=False) is not None
                                if source_selected and _store_email_flag(imap, _source_uid, "\\Answered", add=True):
                                    _index_update_flags(owner, _account_id, _source_folder, _source_uid, "\\Answered", True)
                                    _clear_done_response_tags(owner, _account_id, _source_folder, _source_uid)
                                    _invalidate_list_cache(_account_id, _source_folder)
                                    logger.info(f"Marked source UID {_source_uid} as \\Answered in {_source_folder}")
                                else:
                                    logger.warning(f"Failed to mark source UID {_source_uid} as answered in {_source_folder}")
                            except Exception as e:
                                logger.warning(f"Failed to mark exact source UID as answered: {e}")
                        if _in_reply_to:
                            try:
                                # Strip any angle brackets and quote for IMAP
                                mid = _in_reply_to.strip().lstrip("<").rstrip(">").replace('"', '\\"')
                                # Search common folders for the source message.
                                folder_candidates = (
                                    "INBOX",
                                    sent_folder,
                                    "Sent",
                                    "[Gmail]/Sent Mail",
                                    "Archive",
                                    "All Mail",
                                    "[Gmail]/All Mail",
                                )
                                for folder_name in dict.fromkeys(folder_candidates):
                                    try:
                                        if imap.try_select(folder_name, readonly=False) is None:
                                            continue
                                        source_matches = _search_uids(imap, f'HEADER Message-ID "{mid}"')
                                        if source_matches:
                                            imap.try_store(source_matches, ["\\Answered"], add=True)
                                            logger.info(f"Marked source {mid[:60]!r} as \\Answered in {folder_name}")
                                            break
                                    except Exception:
                                        continue
                            except Exception as e:
                                logger.warning(f"Failed to auto-mark source as answered: {e}")
                        if _draft_uid and _draft_folder and sent_append_ok:
                            try:
                                draft_selected = imap.try_select(_draft_folder, readonly=False) is not None
                                if draft_selected and _uid_exists(imap, _draft_uid) and imap.delete_uids([_draft_uid]):
                                    logger.info(f"Removed sent draft UID {_draft_uid} from {_draft_folder}")
                                else:
                                    logger.warning(f"Failed to remove sent draft UID {_draft_uid} from {_draft_folder}")
                            except Exception as e:
                                logger.warning(f"Failed to remove sent draft UID {_draft_uid}: {e}")
                        delivery_result = {
                            "success": True,
                            "account_id": cfg.get("account_id") or _account_id,
                            "sent_folder": sent_folder,
                            "sent_uid": sent_uid,
                            "message_id": _message_id,
                        }
                except Exception as e:
                    logger.warning(f"Failed to append to Sent: {e}")
                _cleanup_compose_uploads(_atts)
                return delivery_result
            except Exception as e:
                logger.error(f"Failed to send email to {_to_label}: {e}")
                return {"success": False, "error": str(e) or "Failed to send email"}

        if req.wait_for_delivery:
            result = await run_mail(_deliver)
            if result.get("success"):
                return {"success": True, "queued": False, "message": f"Email sent to {req.to}", **result}
            return result

        background_tasks.add_task(run_mail, _deliver)
        return {
            "success": True,
            "queued": True,
            "account_id": cfg.get("account_id") or req.account_id,
            "message": f"Email queued for {req.to}",
        }

    @router.post("/draft")
    async def save_draft(req: SendEmailRequest, owner: str = Depends(require_email_draft)):
        """Save email as draft in IMAP Drafts folder.

        IMAP append is sync; offload via run_mail so the event loop
        stays responsive on slow remote IMAP servers.
        """
        if req.account_id:
            _assert_owns_account(req.account_id, owner)
        cfg = _get_email_config(req.account_id, owner=owner)

        # Multipart plain+HTML when the WYSIWYG composer supplied HTML, so a
        # reopened draft keeps its formatting; plain text otherwise.
        # Wrap that alternative part in mixed when staged attachments are
        # present so recovery does not silently lose the files.
        _draft_html = _sanitize_email_html(req.body_html) if req.body_html else None
        msg = _mime_build_outbound(
            from_header=(cfg.get("display_name") or "", cfg["from_address"]),
            to=req.to,
            cc=req.cc,
            bcc=req.bcc,
            subject=req.subject,
            date=datetime.utcnow().strftime("%a, %d %b %Y %H:%M:%S +0000"),
            text=req.body,
            html_body=_draft_html or None,
            attachments=_compose_upload_attachments(req.attachments) if req.attachments else (),
        )

        if req.in_reply_to:
            msg["In-Reply-To"] = req.in_reply_to
        if req.references:
            msg["References"] = req.references

        _draft_acct = req.account_id

        def _do_append():
            try:
                with _imap(_draft_acct, owner=owner) as imap:
                    drafts_folder = _detect_drafts_folder(imap)
                    try:
                        draft_uid = imap.append_message(drafts_folder, msg.as_bytes(), flags=("\\Draft",))
                    except _email_imap.IMAPClientError as append_exc:
                        if isinstance(append_exc, imaplib.IMAP4.abort):
                            raise
                        return ("IMAP APPEND failed: NO", None, None)
                    # Resaving an already-open draft creates a new IMAP
                    # message. Remove the previous copy only after the new
                    # append succeeded, so a transient IMAP failure cannot
                    # destroy the user's recovery copy.
                    old_uid = (req.draft_uid or "").strip()
                    old_folder = (req.draft_folder or "").strip()
                    if old_uid and old_folder and old_uid != (draft_uid or ""):
                        try:
                            old_selected = imap.try_select(old_folder, readonly=False) is not None
                            if not (old_selected and _uid_exists(imap, old_uid) and imap.delete_uids([old_uid])):
                                logger.warning(f"Failed to replace previous draft UID {old_uid} in {old_folder}")
                        except Exception as e:
                            logger.warning(f"Failed to replace previous draft UID {old_uid}: {e}")
                return (None, drafts_folder, draft_uid)
            except Exception as e:
                return (str(e), None, None)

        err, draft_folder, draft_uid = await run_mail(_do_append)
        if err:
            logger.error(f"Failed to save draft: {err}")
            return {"success": False, "error": err}
        logger.info(f"Draft saved: {req.subject}")
        return {"success": True, "message": "Draft saved", "draft_folder": draft_folder, "draft_uid": draft_uid}

    @router.post("/extract-style")
    async def extract_writing_style(
        req: ExtractStyleRequest,
        account_id: str | None = Query(None),
        owner: str = Depends(require_email_browser_session_owner),
    ):
        """Extract writing style from sent emails using LLM.

        IMAP fetch is offloaded to a worker thread; the LLM call uses the
        async client. Otherwise this handler froze the event loop for ~5s
        on the IMAP step alone with a remote server.
        """
        _require_style_write_scope(account_id, owner)

        def _gather_samples() -> tuple[list[str], str | None]:
            try:
                with _imap(account_id, owner=owner) as imap:
                    imap.try_select(_detect_sent_folder(imap), readonly=True)
                    sent_uids = _search_uids(imap, "ALL")
                    if not sent_uids:
                        return [], "No sent emails found"
                    uid_list = sent_uids[-req.sample_count:]

                    out = []
                    for uid in uid_list:
                        try:
                            raw = _fetch_message_bytes(imap, uid)
                            if raw is None:
                                continue
                            msg = email_mod.message_from_bytes(raw)
                            body = ""
                            if msg.is_multipart():
                                for part in msg.walk():
                                    if part.get_content_type() == "text/plain":
                                        payload = part.get_payload(decode=True)
                                        if payload:
                                            charset = part.get_content_charset() or "utf-8"
                                            body = payload.decode(charset, errors="replace")
                                            break
                            else:
                                payload = msg.get_payload(decode=True)
                                if payload:
                                    charset = msg.get_content_charset() or "utf-8"
                                    body = payload.decode(charset, errors="replace")
                            if body.strip() and len(body) > _STYLE_MIN_BODY_CHARS:
                                out.append(body[:1000])
                        except Exception:
                            continue
                    return out, None
            except Exception as e:
                return [], str(e)

        try:
            samples, err = await run_mail(_gather_samples)
            if err and not samples:
                return {"success": False, "error": err}

            if len(samples) < _STYLE_MIN_SAMPLES:
                return {"success": False, "error": f"Only found {len(samples)} usable sent emails, need at least 3"}

            # Call LLM to analyze writing style. Prefer the utility model;
            # fall back to the default chat model when utility isn't set
            # (matches how the background email tasks behave).
            from src.endpoint_resolver import resolve_endpoint

            url, model, headers = resolve_endpoint("utility", owner=owner)
            if not url or not model:
                url, model, headers = resolve_endpoint("default", owner=owner)
            if not url or not model:
                return {"success": False, "error": "No LLM endpoint configured — set a Utility or Default Chat model in Settings → AI Defaults."}

            messages = style_messages(samples[:15])

            from src.utility_effort import effort_for_call

            style = await llm_call_async(
                url, model, messages, headers=headers, max_tokens=style_max_tokens(),
                timeout=background_llm_timeout(0, url),
                reasoning_effort=effort_for_call(url, model, owner),
            )
            style = _strip_think(style or "")
            if not style:
                return {"success": False, "error": "LLM failed to generate style description"}

            # Ownership may have changed during asynchronous inference.
            _require_style_write_scope(account_id, owner)
            settings = _load_settings()
            _set_email_writing_style_for_account(settings, style, account_id)
            _save_settings(settings)

            logger.info("Writing style extracted and saved")
            return {"success": True, "style": style}

        except Exception as e:
            logger.error(f"Failed to extract writing style: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/summarize")
    async def summarize_email(data: dict, owner: str = Depends(require_email_read)):
        """Generate a quick AI summary of an email body."""
        try:
            from src.endpoint_resolver import resolve_endpoint

            body = data.get("body", "")
            subject = data.get("subject", "")
            sender = data.get("from", "")
            uid = data.get("uid", "")
            folder = data.get("folder", "INBOX") or "INBOX"
            account_id = data.get("account_id")
            if account_id:
                _assert_owns_account(account_id, owner)
            if not body:
                return {
                    "success": False,
                    "error": "No body provided",
                    "error_code": "email_summary_missing_body",
                }

            url, model, headers = resolve_endpoint("utility", owner=owner)
            if not url:
                url, model, headers = resolve_endpoint("default", owner=owner)
            if not url or not model:
                return {
                    "success": False,
                    "error": "No model configured for email summaries",
                    "error_code": "email_summary_not_configured",
                }

            # If we know which UID this is, fetch the raw message and pull
            # attachment text so the summary can reference invoice totals,
            # contract clauses, etc. — not just the body.
            from src.context_share import model_context_tokens, scaled_chars
            attachment_text_max_chars = scaled_chars(
                model_context_tokens(url, model), _ATTACHMENT_TEXT_MAX_CHARS,
            )
            att_text = ""
            if uid:
                try:
                    def _fetch_atts():
                        with _imap(account_id, owner=owner) as conn:
                            conn.try_select(folder, readonly=True)
                            raw = conn.fetch_message(str(uid))
                            if not raw:
                                return ""
                            msg_obj = email_mod.message_from_bytes(raw)
                            return _extract_attachment_text(msg_obj, max_chars=attachment_text_max_chars)
                    att_text = await run_mail(_fetch_atts)
                except Exception as _ae:
                    logger.debug(f"on-demand summarize attachment fetch failed for uid={uid}: {_ae}")

            body_for_llm = body
            if att_text:
                body_for_llm = body + "\n\n--- ATTACHMENTS ---\n\n" + att_text

            req_headers = {"Content-Type": "application/json"}
            if headers:
                req_headers.update(headers)
            try:
                content = await _generate_email_summary(
                    url=url,
                    model=model,
                    sender=sender,
                    subject=subject,
                    body_for_llm=body_for_llm,
                    headers=req_headers,
                    max_tokens=email_summary_max_tokens(),
                    timeout=SUMMARY_TIMEOUT_SECONDS,
                    owner=owner,
                )
            except Exception as e:
                logger.warning(
                    "Email summary LLM call failed %s",
                    _email_summary_failure_log_detail(e),
                )
                return {
                    "success": False,
                    "error": EMAIL_SUMMARY_ERROR_MESSAGE,
                    "error_code": EMAIL_SUMMARY_ERROR_CODE,
                }

            if not content:
                return {
                    "success": False,
                    "error": "The model returned an empty summary",
                    "error_code": "email_summary_empty",
                }

            # Cache the summary if we have a message_id
            mid = data.get("message_id", "")
            if mid:
                try:
                    import sqlite3 as _sql3
                    _c = _sql3.connect(SCHEDULED_DB)
                    _c.execute("""
                        INSERT OR REPLACE INTO email_summaries
                        (message_id, owner, uid, folder, subject, sender, summary, model_used, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        mid, owner, data.get("uid", ""), data.get("folder", ""),
                        subject, sender, content, model, datetime.utcnow().isoformat(),
                    ))
                    _c.commit()
                    _c.close()
                except Exception as e:
                    logger.warning(f"Failed to cache summary: {e}")

            return {"success": True, "summary": content, "model_used": model}
        except Exception as e:
            logger.error(
                "Email summary route failed %s",
                _email_summary_failure_log_detail(e),
            )
            return {
                "success": False,
                "error": EMAIL_SUMMARY_ERROR_MESSAGE,
                "error_code": EMAIL_SUMMARY_ERROR_CODE,
            }

    @router.post("/translate")
    async def translate_email(data: dict, owner: str = Depends(require_email_read)):
        """Translate an email body into a target language."""
        try:
            from src.endpoint_resolver import (
                resolve_endpoint,
                resolve_utility_fallback_candidates,
            )
            from src.llm_core import llm_call_async_with_fallback

            body = (data.get("body") or "").strip()
            subject = (data.get("subject") or "").strip()
            sender = (data.get("from") or "").strip()
            target_language = (data.get("target_language") or "English").strip() or "English"
            auto = bool(data.get("auto", False))
            if not body:
                return {"success": False, "error": "No body provided"}

            body_hash = email_translation_body_hash(body)
            try:
                _c = _sql3.connect(SCHEDULED_DB)
                owner_clause, owner_params = _email_cache_owner_clause(owner)
                row = _c.execute(
                    f"SELECT translation, same_language, model_used FROM email_translations "
                    f"WHERE body_hash = ? AND target_language = ? AND {owner_clause}",
                    (body_hash, target_language, *owner_params),
                ).fetchone()
                _c.close()
                if row:
                    if int(row[1] or 0):
                        return {
                            "success": True,
                            "same_language": True,
                            "language": target_language,
                            "model_used": row[2] or "cached",
                            "cached": True,
                        }
                    if row[0]:
                        return {
                            "success": True,
                            "translation": row[0],
                            "language": target_language,
                            "model_used": row[2] or "cached",
                            "cached": True,
                        }
            except Exception as e:
                logger.warning(f"Failed to read email translation cache: {e}")

            candidates = []
            seen = set()

            def _add(url, model, headers):
                key = (url or "", model or "")
                if not url or not model or key in seen:
                    return
                seen.add(key)
                candidates.append((url, model, headers))

            try:
                _add(*resolve_endpoint("utility", owner=owner))
            except Exception:
                pass
            try:
                _add(*resolve_endpoint("default", owner=owner))
            except Exception:
                pass
            for cand in resolve_utility_fallback_candidates(owner=owner) or []:
                _add(*cand)
            if not candidates:
                return {"success": False, "error": "No LLM endpoint configured"}

            from src.utility_effort import candidate_effort_factory

            content = await llm_call_async_with_fallback(
                candidates,
                messages=translation_messages(
                    sender=sender, subject=subject, body=_translate_body(body, candidates),
                    target_language=target_language, auto=auto,
                ),
                temperature=_TRANSLATE_TEMPERATURE,
                max_tokens=email_summary_max_tokens(),
                timeout=background_llm_timeout(SUMMARY_TIMEOUT_SECONDS, first_candidate_url(candidates)),
                candidate_request_factory=candidate_effort_factory(owner),
                health_owner=owner,
            )
            model = candidates[0][1] if candidates else ""
            content = (content or "").strip()
            content = _extract_reply(content)
            if "<<<SAME_LANGUAGE>>>" in content:
                try:
                    _c = _sql3.connect(SCHEDULED_DB)
                    _c.execute("""
                        INSERT OR REPLACE INTO email_translations
                        (body_hash, owner, target_language, uid, folder, subject, sender,
                         translation, same_language, model_used, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        body_hash, owner, target_language, data.get("uid", ""), data.get("folder", ""),
                        subject, sender, "", 1, model, datetime.utcnow().isoformat(),
                    ))
                    _c.commit()
                    _c.close()
                except Exception as e:
                    logger.warning(f"Failed to cache same-language email translation: {e}")
                return {"success": True, "same_language": True, "language": target_language, "model_used": model}
            marker = re.search(r"<<<TRANSLATION>>>\s*(.*?)\s*<<<END>>>", content, re.S | re.I)
            if marker:
                content = marker.group(1).strip()
            else:
                content = re.sub(r"^\s*<<<TRANSLATION>>>\s*", "", content, flags=re.I).strip()
                content = re.sub(r"\s*<<<END>>>\s*$", "", content, flags=re.I).strip()
            if not content:
                return {"success": False, "error": "Empty response from model"}
            try:
                _c = _sql3.connect(SCHEDULED_DB)
                _c.execute("""
                    INSERT OR REPLACE INTO email_translations
                    (body_hash, owner, target_language, uid, folder, subject, sender,
                     translation, same_language, model_used, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    body_hash, owner, target_language, data.get("uid", ""), data.get("folder", ""),
                    subject, sender, content, 0, model, datetime.utcnow().isoformat(),
                ))
                _c.commit()
                _c.close()
            except Exception as e:
                logger.warning(f"Failed to cache email translation: {e}")
            return {"success": True, "translation": content, "language": target_language, "model_used": model}
        except Exception as e:
            logger.error(f"Failed to translate email: {e}")
            return {"success": False, "error": "Mail operation failed"}

    @router.post("/ai-reply")
    async def ai_reply(data: dict, owner: str = Depends(require_email_draft)):
        """Generate an AI-drafted reply to an email using the user's writing style."""
        if data.get('stream'):
            async def events():
                queue = asyncio.Queue()
                async def run():
                    result = await ai_reply({**data, 'stream': False, '_emit': queue.put}, owner)
                    await queue.put({'type': 'result', **result})
                task = asyncio.create_task(run())
                try:
                    while not _shutdown.is_shutting_down():
                        item = await queue.get()
                        yield 'data: ' + json.dumps(item) + '\n\n'
                        if item.get('type') == 'result':
                            break
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            return StreamingResponse(events(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
        try:
            from src.endpoint_resolver import resolve_endpoint

            to = data.get("to", "")
            subject = data.get("subject", "")
            original_body = data.get("original_body", "")
            requested_model = str(data.get("model") or "").strip()
            session_id = str(data.get("session_id") or "").strip()
            message_id = (data.get("message_id") or "").strip()
            source_uid = (data.get("uid") or "").strip()
            source_folder = (data.get("folder") or "INBOX").strip()
            account_id = (data.get("account_id") or "").strip() or None
            fast_reply = bool(data.get("fast", False))
            user_hint = (data.get("user_hint") or "").strip()
            if account_id:
                _assert_owns_account(account_id, owner)

            if not original_body:
                return {"success": False, "error": "No email body provided"}

            # Skip cache lookup when the caller supplied a user_hint — the
            # cached generic reply doesn't reflect the instructions and
            # would silently override them.
            if message_id and not user_hint and not account_id and not callable(data.get('_emit')):
                try:
                    _c = _sql3.connect(SCHEDULED_DB)
                    owner_clause, owner_params = _email_cache_owner_clause(owner)
                    _row = _c.execute(
                        f"SELECT reply, model_used FROM email_ai_replies WHERE message_id = ? AND {owner_clause}",
                        (message_id, *owner_params),
                    ).fetchone()
                    _c.close()
                    if _row and _row[0]:
                        cached_reply = _extract_reply(_row[0] or "")
                        # Older failures could be cached as a one-word
                        # fragment (for example "and"). Never surface that
                        # as a finished draft; let the current model generate
                        # a fresh reply instead.
                        cached_reply_is_usable = (
                            len(cached_reply.split()) >= _MIN_REPLY_WORDS
                            or len(original_body.split()) <= _SHORT_ORIGINAL_MAX_WORDS
                        )
                        if cached_reply and cached_reply_is_usable:
                            return {
                                "success": True,
                                "reply": cached_reply,
                                "model_used": _row[1] or "cached",
                                "cached": True,
                            }
                        if cached_reply:
                            logger.warning(
                                "Ignoring unusable cached AI reply message_id=%s words=%s",
                                message_id,
                                len(cached_reply.split()),
                            )
                except Exception as e:
                    logger.warning(f"AI reply cache lookup failed: {e}")

            settings = _load_settings()
            from src.document_writing_style import (
                document_style_for_owner, email_style_for_owner,
            )
            style = email_style_for_owner(settings, account_id, owner)
            general_style = document_style_for_owner(owner, settings=settings)

            # Try session's endpoint first if session_id provided
            url = None
            model = requested_model
            headers = None
            if session_id:
                try:
                    # The chat-session ORM model is `Session`, not `ChatSession`
                    # — the old import threw ImportError, was swallowed by the
                    # except, and left url=None so EVERY reply silently fell back
                    # to the "default" endpoint (wrong model). Its auth lives in
                    # `headers` (JSON), and `endpoint_url` is already the full
                    # chat-completions URL the chat path uses verbatim — so use
                    # those directly rather than rebuilding via a nonexistent
                    # `api_key` field.
                    from core.database import SessionLocal as _SL, Session as _CS
                    _db = _SL()
                    sess = _db.query(_CS).filter(_CS.id == session_id, _CS.owner == owner).first()
                    if sess and sess.endpoint_url:
                        url = sess.endpoint_url
                        # Some sessions stored headers double-encoded (a JSON
                        # string inside the JSON column), so the ORM hands back
                        # a str, not a dict — and llm_call_async's h.update()
                        # then throws "dictionary update sequence element…".
                        # Unwrap until we have a dict (or give up → no headers).
                        _h = sess.headers
                        for _ in range(_REPLY_CONTEXT_ATTEMPTS):
                            if isinstance(_h, str):
                                try:
                                    _h = json.loads(_h)
                                except Exception:
                                    _h = None
                                    break
                            else:
                                break
                        headers = _h if isinstance(_h, dict) and _h else None
                        if not requested_model:
                            model = sess.model
                    _db.close()
                except Exception as e:
                    logger.warning(f"Failed to read session endpoint: {e}")

            if not url:
                # Match the rest of email AI: prefer the caller's Utility
                # model, then fall back to their Default chat model. Using the
                # global default here could hit a stale provider/key even when
                # chat and summaries worked for the current user.
                url, fallback_model, headers = resolve_endpoint("utility", owner=owner)
                if not url:
                    url, fallback_model, headers = resolve_endpoint("default", owner=owner)
                if not model:
                    model = fallback_model

            if not url or not model:
                return {"success": False, "error": "No LLM endpoint configured"}

            # Resolve the model against what the endpoint actually serves. A
            # stored session model can drift from the server's
            # --served-model-name, giving a 404 "model does not exist". Match
            # by exact id, then basename; fall back to the first served model.
            try:
                from src.llm_core import list_model_ids
                _avail = await asyncio.to_thread(list_model_ids, url, headers=headers)
                if _avail and model not in _avail:
                    import os as _os
                    _base = _os.path.basename((model or "").rstrip("/"))
                    _match = next((a for a in _avail if _os.path.basename(a.rstrip("/")) == _base), None)
                    model = _match or _avail[0]
            except Exception as _e:
                logger.warning(f"AI reply model resolve failed: {_e}")

            logger.info(f"AI reply using model={model} url={url}")
            # Email text sent to the model scales with its context window.
            reply_context_tokens = email_context_tokens(url, model)

            # Manual AI Reply should feel immediate. The heavier context mining
            # can involve multiple IMAP folder searches and attachment parsing;
            # reserve that for callers that explicitly opt out of fast mode.
            # Owner-scoped so pre-retrieval never crosses tenants.
            context_snippets, _terms = ([], [])
            if not fast_reply:
                context_snippets, _terms = await run_mail(
                    _pre_retrieve_context, original_body, to, owner=owner,
                    context_tokens=reply_context_tokens,
                )

            # NEW: also pull the last few emails from the original sender +
            # their attachments. The "to" field on this endpoint is the
            # recipient of the *outgoing* reply — that is, the original
            # sender we're answering. So `to` doubles as the address we want
            # the thread context for.
            referenced = ""
            if not fast_reply:
                try:
                    from_addr_for_ctx = email.utils.parseaddr(to or "")[1]
                    # Conversation members from the thread index (any
                    # folder, including the user's own Sent replies).
                    thread_members = await asyncio.to_thread(
                        _email_thread_context_members, owner, account_id, message_id, _REPLY_CONTEXT_LIMIT,
                    )
                    referenced = await run_mail(_fetch_sender_thread_context,
                        sender_addr=from_addr_for_ctx,
                        exclude_uid=source_uid,
                        exclude_folder=source_folder,
                        limit=_REPLY_CONTEXT_LIMIT,
                        max_chars_per_email=email_input_chars(_CONTEXT_MAX_CHARS_PER_EMAIL, reply_context_tokens),
                        max_attachment_chars=email_input_chars(_CONTEXT_MAX_ATTACHMENT_CHARS, reply_context_tokens),
                        account_id=account_id,
                        owner=owner,
                        thread_members=thread_members,
                    )
                except Exception as _e:
                    logger.warning(f"sender-thread-context failed: {_e}")

            config = await asyncio.to_thread(_get_email_config, account_id, owner=owner)
            mailbox = config.get('from_address') or config.get('imap_user') or ''
            reply_prompt_kwargs = {
                "original_body": original_body,
                "subject": subject,
                "recipient": to,
                "mailbox": mailbox,
                "general_style": general_style,
                "email_style": style,
                "email_style_heading": "EMAIL CONVENTIONS",
                "context_snippets": context_snippets,
                "referenced": referenced,
                "user_hint": user_hint,
                "body_limit": _REPLY_BODY_LIMIT,
                "context_tokens": reply_context_tokens,
            }
            _messages = _build_email_reply_messages(**reply_prompt_kwargs, retry=False)

            # Build a candidate chain so a stale session-stored API key
            # (the most common cause of "authentication failed" here)
            # doesn't kill AI Reply outright — fall through to the
            # user's Utility / Default endpoints and active Utility fallback
            # chain. Dedupe by url+model so we don't retry the same endpoint.
            from src.llm_core import llm_call_async_with_fallback
            from src.endpoint_resolver import (
                resolve_utility_fallback_candidates,
            )
            _seen = set()
            _candidates = []
            def _add(_url, _model, _headers):
                key = (_url or "", _model or "")
                if not _url or not _model or key in _seen:
                    return
                _seen.add(key)
                _candidates.append((_url, _model, _headers))
            # Session endpoint first (may be the broken one).
            _add(url, model, headers)
            # Primary utility endpoint — this is what the user has actually
            # configured as their background-task model, with fresh creds.
            try:
                _u_url, _u_model, _u_headers = resolve_endpoint("utility", owner=owner)
                _add(_u_url, _u_model, _u_headers)
            except Exception:
                pass
            # Primary default chat endpoint — last working chat config.
            try:
                _d_url, _d_model, _d_headers = resolve_endpoint("default", owner=owner)
                _add(_d_url, _d_model, _d_headers)
            except Exception:
                pass
            # Active Utility fallbacks last.
            for cand in resolve_utility_fallback_candidates(owner=owner) or []:
                _add(*cand)
            try:
                if callable(data.get('_emit')):
                    from src.email_reply_stream import stream_reply
                    reply_raw, model = await stream_reply(_candidates, _messages, data['_emit'], max_tokens=email_reply_max_tokens(fast=fast_reply))
                else:
                    reply_raw = await llm_call_async_with_fallback(
                        _candidates,
                        messages=_messages,
                        temperature=email_reply_temperature(),
                        max_tokens=email_reply_max_tokens(fast=fast_reply),
                        timeout=background_llm_timeout(_FAST_REPLY_TIMEOUT_SECONDS if fast_reply else _FULL_REPLY_TIMEOUT_SECONDS, first_candidate_url(_candidates)),
                        thinking_mode='off',
                        health_owner=owner,
                    )
            except Exception as e:
                from core.log_safety import sanitize_log_text
                _attempted = ", ".join(f"{m}@{u.split('/')[2] if '/' in u else u}" for u, m, _ in _candidates) or "no candidates"
                logger.error("AI reply call failed (%s) (%s): %s", sanitize_log_text(_attempted), type(e).__name__, sanitize_log_text(e))
                return {"success": False, "error": f"AI reply failed ({_attempted}): {type(e).__name__}"}

            from src.email_reply_stream import reply_body
            reply = reply_body(reply_raw or "", complete=True)
            # Small/local models sometimes satisfy the format request with a
            # one-word acknowledgement ("Thanks.") even though the email
            # needs an actual draft. Treat that as an unusable result and
            # give the retry prompt a chance to produce a complete reply.
            reply_is_too_short = bool(reply) and len(reply.split()) < _MIN_REPLY_WORDS
            if not reply or reply_is_too_short:
                allow_short_reply = reply_is_too_short and len(original_body.split()) <= _SHORT_ORIGINAL_MAX_WORDS
                logger.warning(
                    "AI reply returned %s usable text on first pass model=%s raw_len=%s; retrying candidates",
                    "too-short" if reply_is_too_short else "empty",
                    model,
                    len(reply_raw or ""),
                )
                retry_messages = _build_email_reply_messages(**reply_prompt_kwargs, retry=True)
                for cand_url, cand_model, cand_headers in _candidates:
                    try:
                        raw_retry = await llm_call_async(
                            cand_url,
                            cand_model,
                            retry_messages,
                            headers=cand_headers,
                            temperature=_RETRY_TEMPERATURE,
                            max_tokens=_retry_reply_max_tokens(fast_reply),
                            timeout=background_llm_timeout(_FAST_RETRY_TIMEOUT_SECONDS if fast_reply else _FULL_RETRY_TIMEOUT_SECONDS, cand_url),
                            max_retries=1,
                            thinking_mode='off',
                        )
                        retry_reply = reply_body(raw_retry or "", complete=True)
                        if retry_reply and (len(retry_reply.split()) >= _MIN_REPLY_WORDS or allow_short_reply):
                            reply = retry_reply
                            model = cand_model
                            break
                        logger.warning(
                            "AI reply retry still empty model=%s raw_len=%s",
                            cand_model,
                            len(raw_retry or ""),
                        )
                    except Exception as retry_exc:
                        logger.warning("AI reply retry failed (%s)", type(retry_exc).__name__)
                if reply_is_too_short and not allow_short_reply and len(reply.split()) < _MIN_REPLY_WORDS:
                    reply = ""
            if not reply:
                _attempted = ", ".join(f"{m}@{u.split('/')[2] if '/' in u else u}" for u, m, _ in _candidates) or "no candidates"
                return {"success": False, "error": f"AI reply returned blank text after retrying: {_attempted}"}

            # Cache so next click is instant
            if message_id:
                try:
                    _c = _sql3.connect(SCHEDULED_DB)
                    _c.execute("""
                        INSERT OR REPLACE INTO email_ai_replies
                        (message_id, owner, uid, folder, reply, model_used, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (message_id, owner, source_uid, source_folder, reply, model, datetime.utcnow().isoformat()))
                    _c.commit()
                    _c.close()
                except Exception as e:
                    logger.warning(f"Failed to cache ai_reply: {e}")

            return {"success": True, "reply": reply, "model_used": model}
        except HTTPException as e:
            http_errors = {
                400: "Invalid request",
                401: "Authentication required",
                403: "Access denied",
                404: "Account not found",
            }
            return {"success": False, "error": http_errors.get(e.status_code, "Request rejected")}
        except Exception as e:
            logger.exception("Failed to generate AI reply: %s", e)
            return {"success": False, "error": f"AI reply failed ({type(e).__name__})"}

    @router.get("/style")
    async def get_writing_style(
        response: Response,
        account_id: str | None = Query(None),
        owner: str = Depends(require_email_browser_session_owner),
    ):
        """Get only the caller's authorized writing style prompt."""
        from src.document_writing_style import require_email_style_account
        require_email_style_account(account_id, owner)
        settings = _load_settings()
        response.headers["Cache-Control"] = "no-store"
        return {"style": _get_email_writing_style_for_account(settings, account_id, owner)}

    @router.put("/style")
    async def update_writing_style(
        data: dict,
        account_id: str | None = Query(None),
        owner: str = Depends(require_email_browser_session_owner),
    ):
        """Manually update the writing style prompt."""
        _require_style_write_scope(account_id, owner)
        style = data.get("style", "")
        if not isinstance(style, str):
            raise HTTPException(400, "style must be a string")
        settings = _load_settings()
        _set_email_writing_style_for_account(settings, style, account_id)
        _save_settings(settings)
        return {"success": True}

    @router.get("/config")
    async def get_email_config(
        account_id: str | None = Query(None),
        owner: str = Depends(require_email_browser_session_owner),
    ):
        """Get email configuration (passwords masked)."""
        if account_id is not None and not isinstance(account_id, str):
            account_id = None
        if account_id:
            _assert_owns_account(account_id, owner)
        cfg = _get_email_config(account_id, owner=owner)
        cfg["smtp_password"] = "***" if cfg["smtp_password"] else ""
        cfg["imap_password"] = "***" if cfg["imap_password"] else ""
        # `_get_email_config` includes encrypted OAuth fields for the server's
        # IMAP/SMTP helpers.  They are implementation secrets, not client
        # configuration, so keep them out of this browser-facing response just
        # as the account-list endpoint does.
        cfg.pop("oauth_access_token", None)
        cfg.pop("oauth_refresh_token", None)
        cfg.pop("oauth_token_expiry", None)
        # Include preferences from settings.json
        settings = _load_settings()
        auto_reply_settings = _get_auto_reply_settings_for_account(settings, account_id)
        cfg["email_auto_summarize"] = bool(settings.get("email_auto_summarize", False))
        cfg["email_auto_reply"] = bool(auto_reply_settings.get("email_auto_reply", False))
        cfg["email_auto_tag"] = bool(settings.get("email_auto_tag", False))
        cfg["email_auto_spam"] = bool(settings.get("email_auto_spam", False))
        cfg["email_auto_calendar"] = bool(settings.get("email_auto_calendar", False))
        cfg["email_auto_reply_start"] = auto_reply_settings.get("email_auto_reply_start", "")
        cfg["email_auto_reply_end"] = auto_reply_settings.get("email_auto_reply_end", "")
        cfg["email_auto_reply_subject"] = auto_reply_settings.get("email_auto_reply_subject", "(Away) {subject}")
        cfg["email_auto_reply_message"] = auto_reply_settings.get("email_auto_reply_message", "")
        cfg["email_auto_reply_cooldown"] = auto_reply_settings.get("email_auto_reply_cooldown", "period")
        cfg["email_auto_reply_scope"] = auto_reply_settings.get("email_auto_reply_scope", "account" if account_id else "all")
        cfg["email_auto_reply_account_id"] = auto_reply_settings.get("email_auto_reply_account_id", account_id or "")
        cfg["email_auto_reply_exclude_automated"] = bool(auto_reply_settings.get("email_auto_reply_exclude_automated", True))
        cfg["email_auto_reply_pause_notifications"] = bool(auto_reply_settings.get("email_auto_reply_pause_notifications", False))
        cfg["email_view_inline_images"] = _get_email_view_inline_images(settings, account_id)
        # Email translation is owned by the background task now; opening an email
        # should not trigger reader-side auto-translation from Settings.
        cfg["email_auto_translate"] = False
        cfg["email_translate_language"] = settings.get("email_translate_language", "English")
        return cfg

    @router.put("/config")
    async def update_email_config(
        data: dict,
        account_id: str | None = Query(None),
        owner: str = Depends(require_email_browser_session_owner),
    ):
        """Update email configuration.

        Automation flags (email_auto_*) still live in settings.json. Credentials
        are written to the default EmailAccount row. Passwords are only
        overwritten when a non-empty value is provided, so saving the form
        without retyping the password no longer wipes it.
        """
        if account_id:
            _assert_owns_account(account_id, owner)

        for field, label in (("imap_host", "IMAP"), ("smtp_host", "SMTP")):
            if data.get(field):
                host_error = await run_in_threadpool(_check_mail_host, data[field], owner, label)
                if host_error:
                    return {"ok": False, "error": host_error}

        # Non-reply automation flags stay global. Away/auto-reply settings are
        # account-scoped when an account_id is supplied by the Email Settings UI.
        settings = _load_settings()
        bool_keys = [
            "email_auto_summarize", "email_auto_tag", "email_auto_spam", "email_auto_calendar",
        ]
        for key in bool_keys:
            if key in data:
                settings[key] = bool(data[key])
        if "email_view_inline_images" in data:
            _set_email_view_inline_images(settings, bool(data["email_view_inline_images"]), account_id)
        _set_auto_reply_settings_for_account(settings, data, account_id)
        _save_settings(settings)

        # Credentials go into the default account row
        from core.database import SessionLocal, EmailAccount
        import uuid as _uuid
        db = SessionLocal()
        try:
            _lock_email_account_owner_mutation(db, owner)
            q = db.query(EmailAccount).filter(EmailAccount.is_default == True)  # noqa: E712
            q = _email_account_owner_scope(q, owner)
            row = q.first()
            if row is None:
                row = EmailAccount(id=_uuid.uuid4().hex, owner=owner, name="Default", is_default=True, enabled=True)
                db.add(row)
            field_map = {
                "smtp_host": "smtp_host", "smtp_port": "smtp_port", "smtp_user": "smtp_user",
                "smtp_security": "smtp_security", "imap_host": "imap_host", "imap_port": "imap_port", "imap_user": "imap_user",
                "imap_starttls": "imap_starttls", "email_from": "from_address",
            }
            for in_key, col_name in field_map.items():
                if in_key in data:
                    val = data[in_key]
                    if col_name.endswith("_port") and val in (None, ""):
                        continue
                    if col_name.endswith("_port"):
                        val = int(val)
                    setattr(row, col_name, val)
            # Passwords: only update when a non-empty value is given.
            # Stored encrypted; see src/secret_storage.py.
            from src.secret_storage import encrypt as _enc
            if data.get("imap_password"):
                row.imap_password = _enc(data["imap_password"])
            if data.get("smtp_password"):
                row.smtp_password = _enc(data["smtp_password"])
            clear_q = db.query(EmailAccount).filter(EmailAccount.id != row.id)
            clear_q = _email_account_owner_scope(clear_q, owner)
            clear_q.update({EmailAccount.is_default: False})
            db.commit()
        finally:
            db.close()
        return {"success": True}

    # ═══════════════ Urgency state ═══════════════
    # Read-only state file written by `action_check_email_urgency`. The UI
    # uses this to color the unread email dot by urgency tier (3=red,
    # 2=orange, otherwise default blue) and per-row dots in the inbox list.

    @router.get("/urgency-state")
    async def get_email_urgency_state(owner: str = Depends(require_email_read)):
        from pathlib import Path as _P
        import json as _json
        from src.path_confinement import confine as _confine_path
        _slug = "".join(c if (c.isalnum() or c in "-_.@") else "_" for c in (owner or "default"))
        try:
            path = _P(_confine_path(DATA_DIR, f"email_urgency_state_{_slug}.json", allow_root=False))
        except (ValueError, OSError):
            return {"total_unread": 0, "total_urgent": 0, "max_score": 0, "per_uid": {}}
        if not path.is_file():
            return {"total_unread": 0, "total_urgent": 0, "max_score": 0, "per_uid": {}}
        try:
            data = _json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {"total_unread": 0, "total_urgent": 0, "max_score": 0, "per_uid": {}}
        # Drop `notified_uids` from the payload — it's an internal scheduler
        # debounce, not UI-relevant.
        data.pop("notified_uids", None)
        return data

    # ═══════════════ Email Accounts CRUD ═══════════════
    # Multi-account support. Each row is an independent IMAP/SMTP config.
    # Exactly one row has is_default=True; that account is used when callers
    # don't specify an account_id.

    @router.get("/accounts")
    async def list_email_accounts(owner: str = Depends(require_email_browser_session)):
        """List all email accounts with credentials masked."""
        from core.database import SessionLocal, EmailAccount
        from sqlalchemy import func
        db = SessionLocal()
        try:
            out = []
            # SECURITY: scope to this user's accounts. Previously returned
            # every row in the EmailAccount table, leaking IMAP/SMTP hosts +
            # usernames across users. Unresolved legacy rows are kept private
            # until their owner is established by migration or offline recovery.
            q = db.query(EmailAccount)
            if owner:
                owner_norm = str(owner).strip().lower()
                q = q.filter(func.lower(func.trim(EmailAccount.owner)) == owner_norm)
            for r in q.order_by(
                EmailAccount.is_default.desc(), EmailAccount.created_at.asc()
            ).all():
                out.append({
                    "id": r.id,
                    "name": r.name,
                    "is_default": bool(r.is_default),
                    "enabled": bool(r.enabled),
                    "imap_host": r.imap_host or "",
                    "imap_port": int(r.imap_port or DEFAULT_IMAP_PORT),
                    "imap_user": r.imap_user or "",
                    "imap_starttls": bool(r.imap_starttls),
                    "smtp_host": r.smtp_host or "",
                    "smtp_port": int(r.smtp_port or DEFAULT_SMTP_PORT),
                    "smtp_security": _smtp_security_mode({"smtp_security": getattr(r, "smtp_security", ""), "smtp_port": r.smtp_port}),
                    "smtp_user": r.smtp_user or "",
                    "from_address": r.from_address or "",
                    "has_imap_password": bool(r.imap_password),
                    "has_smtp_password": bool(r.smtp_password),
                    "oauth_provider": r.oauth_provider or "",
                    "display_name": r.display_name or "",
                })
            return {"accounts": out}
        finally:
            db.close()

    @router.post("/accounts")
    async def create_email_account(data: dict, owner: str = Depends(require_email_browser_session)):
        """Create a new email account."""
        from core.database import SessionLocal, EmailAccount
        from src.secret_storage import encrypt as _enc
        import uuid as _uuid
        name = (data.get("name") or "").strip()
        if not name:
            return {"ok": False, "error": "name required"}
        imap_port, port_err = _coerce_port(data.get("imap_port"), DEFAULT_IMAP_PORT)
        if port_err:
            return {"ok": False, "error": port_err}
        smtp_port, port_err = _coerce_port(data.get("smtp_port"), 465)
        if port_err:
            return {"ok": False, "error": port_err}
        for field, label in (("imap_host", "IMAP"), ("smtp_host", "SMTP")):
            if data.get(field):
                host_error = await run_in_threadpool(_check_mail_host, data[field], owner, label)
                if host_error:
                    return {"ok": False, "error": host_error}
        db = SessionLocal()
        try:
            _lock_email_account_owner_mutation(db, owner)
            row = EmailAccount(
                id=_uuid.uuid4().hex,
                name=name,
                is_default=bool(data.get("is_default", False)),
                enabled=bool(data.get("enabled", True)),
                imap_host=(data.get("imap_host") or "").strip(),
                imap_port=imap_port,
                imap_user=(data.get("imap_user") or "").strip(),
                imap_password=_enc(data.get("imap_password") or ""),
                imap_starttls=bool(data.get("imap_starttls", True)),
                smtp_host=(data.get("smtp_host") or "").strip(),
                smtp_port=smtp_port,
                smtp_security=_smtp_security_mode({"smtp_security": data.get("smtp_security"), "smtp_port": smtp_port}),
                smtp_user=(data.get("smtp_user") or "").strip(),
                smtp_password=_enc(data.get("smtp_password") or ""),
                from_address=(data.get("from_address") or "").strip(),
                display_name=(data.get("display_name") or "").strip(),
                # SECURITY: stamp the creator so all subsequent reads / mutations
                # can filter by user. Without this every new account leaks to
                # every other user.
                owner=owner,
            )
            # If there are no accounts yet OR caller asked for default, enforce
            # the one-default invariant — but scope it to THIS user's accounts,
            # otherwise creating a default would clear every other user's
            # default flag too.
            scope_q = _email_account_owner_scope(db.query(EmailAccount), owner)
            existing_count = scope_q.count()
            if row.is_default or existing_count == 0:
                scope_q.update({EmailAccount.is_default: False})
                row.is_default = True
            db.add(row)
            db.commit()
            return {"ok": True, "id": row.id}
        finally:
            db.close()

    @router.put("/accounts/{account_id}")
    async def update_email_account(account_id: str, data: dict, owner: str = Depends(require_email_browser_session)):
        """Update an email account. Passwords only overwrite if non-empty."""
        # Path param account_id — dep validated via Query, re-check the path-param value.
        _assert_owns_account(account_id, owner)
        for field, label in (("imap_host", "IMAP"), ("smtp_host", "SMTP")):
            if data.get(field):
                host_error = await run_in_threadpool(_check_mail_host, data[field], owner, label)
                if host_error:
                    return {"ok": False, "error": host_error}
        from core.database import SessionLocal, EmailAccount
        db = SessionLocal()
        try:
            row = db.get(EmailAccount, account_id)
            if not row:
                return {"ok": False, "error": "Account not found"}
            # Simple fields
            for key in ("name", "imap_host", "imap_user", "smtp_host", "smtp_user", "from_address", "display_name"):
                if key in data:
                    setattr(row, key, (data[key] or "").strip())
            for key in ("imap_port", "smtp_port"):
                if data.get(key) not in (None, ""):
                    port, port_err = _coerce_port(data.get(key), None)
                    if port_err:
                        return {"ok": False, "error": port_err}
                    setattr(row, key, port)
            if "smtp_security" in data:
                row.smtp_security = _smtp_security_mode({"smtp_security": data.get("smtp_security"), "smtp_port": data.get("smtp_port") or row.smtp_port})
            for key in ("imap_starttls", "enabled"):
                if key in data:
                    setattr(row, key, bool(data[key]))
            # Passwords — only overwrite when a non-empty value is
            # provided. Stored encrypted; see src/secret_storage.py.
            from src.secret_storage import encrypt as _enc
            if data.get("imap_password"):
                row.imap_password = _enc(data["imap_password"])
            if data.get("smtp_password"):
                row.smtp_password = _enc(data["smtp_password"])
            db.commit()
            return {"ok": True, "id": row.id}
        finally:
            db.close()

    @router.delete("/accounts/{account_id}")
    async def delete_email_account(account_id: str, owner: str = Depends(require_email_browser_session)):
        initial_scope = _discover_email_account_mutation_scope(account_id, owner)
        from core.database import SessionLocal, EmailAccount
        db = SessionLocal()
        try:
            row = _lock_and_reload_email_account(
                db, account_id, owner, initial_scope
            )
            row_scope = row.owner or ""
            was_default = bool(row.is_default)
            db.delete(row)
            # Flush the removal before staging a replacement default.  The
            # partial unique index is checked statement-by-statement, and the
            # ORM is otherwise free to UPDATE the promoted row before DELETE.
            db.flush()
            # If the deleted row was default, promote the next-oldest enabled
            # row owned by THIS user. Without the owner filter we'd promote
            # another user's account and the deleter would silently inherit
            # it as their default.
            if was_default:
                promote_q = db.query(EmailAccount).filter(
                    EmailAccount.id != account_id,
                    EmailAccount.enabled == True,  # noqa: E712
                )
                promote_q = _email_account_owner_scope(promote_q, row_scope)
                promote = promote_q.order_by(
                    EmailAccount.created_at.asc(), EmailAccount.id.asc()
                ).first()
                if promote:
                    promote.is_default = True
            # Deletion and any replacement promotion are one durable state
            # transition, so another worker can never observe or race the old
            # split-commit gap.
            db.commit()
            return {"ok": True}
        finally:
            db.close()

    def _test_mail_connections(body: dict, owner: str) -> dict:
        """Blocking IMAP/SMTP connection test for /accounts/test.

        Runs in the threadpool: each probe can block for its full socket
        timeout, which on the event loop stalled every other request. The
        connections go through the outbound mail address policy for `owner`
        (the user who chose the hosts)."""
        imap_result = {"ok": False}
        smtp_result = None

        imap_host = (body.get("imap_host") or "").strip()
        imap_port, imap_port_err = _coerce_port(body.get("imap_port"), DEFAULT_IMAP_PORT)
        imap_user = (body.get("imap_user") or "").strip()
        imap_pass = body.get("imap_password") or ""
        imap_starttls = bool(body.get("imap_starttls"))
        oauth_provider = body.get("oauth_provider") or ""

        google_token = None
        google_token_loaded = False
        tls_ssl_context = ssl.create_default_context()

        def _google_token():
            nonlocal google_token, google_token_loaded
            if not google_token_loaded:
                google_token = _get_valid_google_token(body.get("account_id"), body)
                google_token_loaded = True
            if not google_token:
                raise RuntimeError("Google OAuth token unavailable — reconnect the account")
            return google_token

        if imap_port_err:
            imap_result = {"ok": False, "error": imap_port_err}
        elif not (imap_host and imap_user and (imap_pass or oauth_provider == "google")):
            imap_result = {"ok": False, "error": "Need IMAP host, username, and password"}
        elif oauth_provider == "google" and _normalized_mail_host(imap_host) != _GOOGLE_OAUTH_IMAP_HOST:
            imap_result = {"ok": False, "error": "Google OAuth IMAP requires imap.gmail.com"}
        elif oauth_provider == "google" and not _google_oauth_imap_transport_allowed(imap_port, imap_starttls):
            imap_result = {"ok": False, "error": "Google OAuth IMAP requires TLS on port 993 or STARTTLS on port 143"}
        else:
            # Connection mode resolution:
            #   STARTTLS on  → plain IMAP4 + .starttls() (upgrade)
            #   STARTTLS off + port 993 → IMAP4_SSL (implicit SSL, "IMAPS")
            #   STARTTLS off + any other port → plain IMAP4 (no encryption)
            # Without the last branch, local servers exposed on a non-993
            # port (Dovecot on 31143, etc.) would always fail the SSL
            # handshake because they're not actually wrapped in TLS.
            try:
                imap_kwargs = {
                    "starttls": imap_starttls,
                    "timeout": _IMAP_TIMEOUT_SECONDS,
                    "owner": owner,
                    "ssl_context": tls_ssl_context,
                }
                conn = _open_imap_connection(
                    imap_host,
                    imap_port,
                    **imap_kwargs,
                )
                try:
                    token = _google_token() if oauth_provider == "google" else None
                    _email_imap.authenticate(conn, imap_user, password=imap_pass, oauth_token=token)
                    imap_result = {"ok": True}
                finally:
                    try: conn.logout()
                    except Exception: pass
            except Exception as e:
                imap_result = {"ok": False, "error": _mail_connection_test_error("IMAP", imap_host, e)}

        smtp_host = (body.get("smtp_host") or "").strip()
        smtp_port, smtp_port_err = _coerce_port(body.get("smtp_port"), 465)
        if smtp_host and smtp_port_err:
            smtp_result = {"ok": False, "error": smtp_port_err}
        elif oauth_provider == "google" and smtp_host and _normalized_mail_host(smtp_host) != _GOOGLE_OAUTH_SMTP_HOST:
            smtp_result = {"ok": False, "error": "Google OAuth SMTP requires smtp.gmail.com"}
        elif (
            oauth_provider == "google"
            and smtp_host
            and not _google_oauth_smtp_transport_allowed(
                smtp_port,
                _smtp_security_mode({"smtp_security": body.get("smtp_security"), "smtp_port": smtp_port}),
            )
        ):
            smtp_result = {"ok": False, "error": "Google OAuth SMTP requires TLS on port 465 or STARTTLS on port 587"}
        elif smtp_host:
            smtp_security = _smtp_security_mode({"smtp_security": body.get("smtp_security"), "smtp_port": smtp_port})
            smtp_user = (body.get("smtp_user") or imap_user).strip()
            smtp_pass = body.get("smtp_password") or imap_pass
            smtp = None
            try:
                if smtp_security == "ssl":
                    smtp = _PolicySMTP_SSL(
                        smtp_host,
                        smtp_port,
                        timeout=_MAIL_TEST_TIMEOUT_SECONDS,
                        block_private=_mail_private_blocked(owner),
                        context=tls_ssl_context,
                    )
                else:
                    smtp = _PolicySMTP(smtp_host, smtp_port, timeout=_MAIL_TEST_TIMEOUT_SECONDS, block_private=_mail_private_blocked(owner))
                    if smtp_security == "starttls":
                        try:
                            smtp.starttls(context=tls_ssl_context)
                        except Exception:
                            # STARTTLS failed before the auth cleanup block.
                            # Close the still-open plaintext socket explicitly.
                            try:
                                smtp.close()
                            except Exception:
                                pass
                            smtp = None
                            raise
                if oauth_provider == "google":
                    token = _google_token()
                    smtp.ehlo()
                    smtp.auth("XOAUTH2", lambda challenge=None: _xoauth2_raw(smtp_user, token), initial_response_ok=True)
                else:
                    smtp.login(smtp_user, smtp_pass)
                smtp_result = {"ok": True}
            except Exception as e:
                smtp_result = {"ok": False, "error": _mail_connection_test_error("SMTP", smtp_host, e)}
            finally:
                if smtp is not None:
                    try:
                        smtp.quit()
                    except Exception:
                        try:
                            smtp.close()
                        except Exception:
                            pass

        return {
            "ok": imap_result["ok"] and (smtp_result is None or smtp_result["ok"]),
            "imap": imap_result,
            "smtp": smtp_result,
        }

    @router.post("/accounts/test")
    async def test_account_config(req: Request, owner: str = Depends(require_email_browser_session)):
        """Try to actually connect to the provided IMAP (and optionally SMTP)
        server with the given credentials. Lets the user verify a config
        BEFORE saving it. Returns per-protocol status so the UI can show
        which half failed.

        If `account_id` is provided (instead of inline credentials), load
        the saved row's stored creds and test those — used by the
        clickable test-dot in the integrations list, where the form has
        no live values."""
        try:
            body = await req.json()
        except Exception:
            return {"ok": False, "imap": {"ok": False, "error": "invalid request body"}}

        # Saved-account shortcut — hydrate missing credentials from the DB row,
        # while keeping any edited form fields from the request. This lets the UI
        # test unsaved host/port changes without forcing the user to retype the
        # stored password.
        # `imap_password` / `smtp_password` are Fernet-encrypted at rest
        # (see _migrate_encrypt_email_passwords); decrypt before use so
        # the test actually sends the real password to the server.
        acc_id = body.get("account_id")
        if acc_id:
            _assert_owns_account(acc_id, owner)
            from core.database import SessionLocal, EmailAccount
            from src.secret_storage import decrypt as _decrypt
            db = SessionLocal()
            try:
                row = db.get(EmailAccount, acc_id)
                if not row:
                    return {"ok": False, "imap": {"ok": False, "error": "Account not found"}}
                saved_body = {
                    "imap_host": row.imap_host or "",
                    "imap_port": row.imap_port or DEFAULT_IMAP_PORT,
                    "imap_user": row.imap_user or "",
                    "imap_password": _decrypt(row.imap_password or ""),
                    "imap_starttls": bool(row.imap_starttls),
                    "smtp_host": row.smtp_host or "",
                    "smtp_port": row.smtp_port or DEFAULT_SMTP_PORT,
                    "smtp_security": _smtp_security_mode({"smtp_security": getattr(row, "smtp_security", ""), "smtp_port": row.smtp_port}),
                    "smtp_user": row.smtp_user or "",
                    "smtp_password": _decrypt(row.smtp_password or ""),
                    "oauth_provider": row.oauth_provider or "",
                    "oauth_access_token": row.oauth_access_token or "",
                    "oauth_refresh_token": row.oauth_refresh_token or "",
                    "oauth_token_expiry": row.oauth_token_expiry or "",
                    "account_id": acc_id,
                }
                for key, value in body.items():
                    if key == "account_id" or key in _SERVER_OWNED_OAUTH_FIELDS:
                        continue
                    if value not in (None, ""):
                        saved_body[key] = value
                body = saved_body
            finally:
                db.close()
        else:
            # OAuth state belongs to a saved, owner-checked account. Do not let
            # inline test payloads select the OAuth branch or supply token data.
            body = {key: value for key, value in body.items() if key not in _SERVER_OWNED_OAUTH_FIELDS}

        return await run_in_threadpool(_test_mail_connections, body, owner)

    @router.post("/accounts/{account_id}/set-default")
    async def set_default_account(account_id: str, owner: str = Depends(require_email_browser_session)):
        initial_scope = _discover_email_account_mutation_scope(account_id, owner)
        from core.database import SessionLocal, EmailAccount
        db = SessionLocal()
        try:
            row = _lock_and_reload_email_account(
                db, account_id, owner, initial_scope
            )
            # Scope the sweep to the target row's normalized owner partition;
            # this also handles visible legacy NULL/empty-owner accounts.
            clear_q = _email_account_owner_scope(
                db.query(EmailAccount), row.owner or ""
            )
            clear_q.update({EmailAccount.is_default: False})
            row.is_default = True
            db.commit()
            return {"ok": True}
        finally:
            db.close()

    # ── Google OAuth2 routes ──

    @router.get("/oauth/google/authorize")
    async def google_oauth_authorize(account_id: str = Query(...), request: Request = None, owner: str = Depends(require_email_browser_session_owner)):
        import urllib.parse
        _assert_owns_account(account_id, owner)
        client_id = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "")
        if not client_id:
            raise HTTPException(400, "GOOGLE_OAUTH_CLIENT_ID not set — add it to .env")
        redirect_uri = (
            os.environ.get("GOOGLE_OAUTH_REDIRECT_URI")
            or f"{request.url.scheme}://{request.headers.get('host', 'localhost:7000')}/api/email/oauth/google/callback"
        )
        state = make_oauth_state(account_id, owner)
        params = urllib.parse.urlencode({
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "https://mail.google.com/ email",
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        })
        from fastapi.responses import RedirectResponse as _RR
        return _RR(f"https://accounts.google.com/o/oauth2/v2/auth?{params}")

    @router.get("/oauth/google/callback")
    async def google_oauth_callback(
        code: str = Query(None),
        state: str = Query(None),
        error: str = Query(None),
        request: Request = None,
    ):
        import urllib.parse
        from fastapi.responses import RedirectResponse as _RR
        if error:
            return _RR("/?section=integrations&email_oauth_error=google_error")
        if not code or not state:
            return _RR("/?section=integrations&email_oauth_error=missing_code")
        state_data = verify_oauth_state(state)
        if not state_data:
            return _RR("/?section=integrations&email_oauth_error=invalid_state")
        account_id = state_data.get("a", "")
        owner = state_data.get("o", "")
        client_id = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "")
        client_secret = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "")
        redirect_uri = (
            os.environ.get("GOOGLE_OAUTH_REDIRECT_URI")
            or f"{request.url.scheme}://{request.headers.get('host', 'localhost:7000')}/api/email/oauth/google/callback"
        )
        import httpx as _httpx
        try:
            resp = _httpx.post("https://oauth2.googleapis.com/token", data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            }, timeout=_OAUTH_TIMEOUT_SECONDS)
            resp.raise_for_status()
            data = resp.json()
        except Exception:
            logger.warning("Google token exchange failed")
            return _RR("/?section=integrations&email_oauth_error=token_exchange_failed")
        access_token = data.get("access_token", "")
        refresh_token = data.get("refresh_token", "")
        if not access_token or not refresh_token:
            logger.warning("Google token exchange omitted required offline credentials")
            return _RR("/?section=integrations&email_oauth_error=token_exchange_failed")
        expiry = str(int(time.time()) + data.get("expires_in", _DEFAULT_TOKEN_LIFETIME_SECONDS))
        # Fetch the email address from userinfo so we can auto-fill imap_user.
        email_addr = ""
        display_name = ""
        try:
            ui = _httpx.get("https://www.googleapis.com/oauth2/v1/userinfo",
                            headers={"Authorization": f"Bearer {access_token}"}, timeout=_OAUTH_TIMEOUT_SECONDS)
            if ui.is_success:
                ui_data = ui.json()
                email_addr = ui_data.get("email", "")
                display_name = ui_data.get("name", "")
        except Exception:
            pass
        from core.database import SessionLocal, EmailAccount
        from src.secret_storage import encrypt as _enc
        db = SessionLocal()
        try:
            row = db.query(EmailAccount).filter(EmailAccount.id == account_id).first()
            if not row:
                return _RR("/?section=integrations&email_oauth_error=account_not_found")
            # SECURITY: verify the account belongs to the initiating user (including legacy ownerless rows).
            if owner and not _account_visible_to_owner(row, owner):
                logger.warning("OAuth callback owner mismatch - rejecting token write")
                return _RR("/?section=integrations&email_oauth_error=ownership_error")

            # A reconnect must prove that the token belongs to the mailbox
            # already configured on this row. Otherwise authenticating a
            # different Google account leaves the saved IMAP/SMTP usernames
            # paired with credentials for another identity.
            verified_email = (
                email_addr.strip().casefold()
                if isinstance(email_addr, str)
                else ""
            )
            configured_logins = {
                value.strip().casefold()
                for value in (row.imap_user or "", row.smtp_user or "")
                if value.strip()
            }
            if not verified_email or any(
                login != verified_email for login in configured_logins
            ):
                logger.warning(
                    "Google OAuth mailbox identity verification failed for account %s",
                    account_id,
                )
                return _RR("/?section=integrations&email_oauth_error=identity_verification_failed")

            row.oauth_provider = "google"
            row.oauth_access_token = _enc(access_token)
            row.oauth_refresh_token = _enc(refresh_token)
            row.oauth_token_expiry = expiry
            # Auto-fill Google IMAP/SMTP settings if not already configured.
            if not row.imap_host:
                row.imap_host = "imap.gmail.com"
                row.imap_port = _GMAIL_IMAP_PORT
                row.imap_starttls = False
            if not row.smtp_host:
                row.smtp_host = "smtp.gmail.com"
                row.smtp_port = _GMAIL_SMTP_PORT
            if email_addr:
                if not row.imap_user:
                    row.imap_user = email_addr
                if not row.smtp_user:
                    row.smtp_user = email_addr
                if not row.from_address:
                    row.from_address = email_addr
                if not row.name or row.name == row.id:
                    row.name = email_addr
            if display_name and not row.display_name:
                row.display_name = display_name
            db.commit()
        finally:
            db.close()
        return _RR("/?section=integrations&email_oauth_success=1")

    from routes.email.email_reminder_routes import register_reply_reminder_routes
    register_reply_reminder_routes(router)

    return router
