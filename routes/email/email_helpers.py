"""
email_helpers.py

Lower-level helpers used by both `email_routes.py` (the FastAPI route file)
and `email_pollers.py` (the background loops):

    - auth dependencies (require_owner / require_user / _assert_owns_account)
    - account config + settings persistence (`_get_email_config`, `_list_email_accounts`)
    - IMAP connection helpers (`_imap_connect`, `_imap`, folder detection)
    - message parsing (`_decode_header`, `_extract_html/text`, attachment helpers)
    - sender context retrieval for the AI-summary / AI-reply pipelines
    - Pydantic models, shared constants, scheduled-DB bootstrap
"""

import os  # noqa: F401 - tests replace os.environ through this module
import email as email_mod
import email.header
import email.utils
import re
import html
import logging
import mimetypes
from contextlib import contextmanager
from pathlib import Path

from fastapi import Query, HTTPException, Request
from pydantic import BaseModel
from typing import Optional, List

from src.email_limits import (
    SMTP_TIMEOUT_SECONDS as _SMTP_TIMEOUT_SECONDS,
    SUMMARY_TIMEOUT_SECONDS,
    coerce_connection_timeout as _coerce_imap_timeout_seconds,
    imap_timeout_seconds,
)
from src.llm_timeouts import background_llm_timeout
from src.email_mime import decode_text_part as _decode_text_part
from src.email_mime import (
    attachment_filename as _mime_attachment_filename,
    attachment_parts as _mime_attachment_parts,
    attachment_payload as _mime_attachment_payload,
    extract_html as _mime_extract_html,
    extract_text as _mime_extract_text,
    list_attachments as _mime_list_attachments,
    safe_attachment_name as _mime_safe_attachment_name,
    write_attachment as _write_attachment,
)
from src.auth_helpers import _auth_disabled, get_current_user
from src.prompts import PromptAssembler, render_messages
from src.email_content_sanitizer import sanitize_text_for_model
from src.settings import DEFAULT_SETTINGS
from src import email_imap as _email_imap
from src.execution.caller import Caller
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import interface as _mail
from src.mail.contract import ACCOUNT_NOT_FOUND, app_caller, smtp_security_mode, token_caller

logger = logging.getLogger(__name__)


# Characters of model input at a 128,000-token window. Each scales with the
# model's context window and never drops below this value
# (src/context_share.py, email_input_chars below).
_DEFAULT_BODY_LIMIT = 6000
_SUMMARY_BODY_MAX_CHARS = 12000
_REPLY_REFERENCED_MAX_CHARS = 18000
# Output budget for an email-inbox summary, manual or scheduled (same prompt).
# The email_summary_max_tokens setting overrides it.
EMAIL_SUMMARY_MAX_TOKENS_SETTING = "email_summary_max_tokens"
DEFAULT_EMAIL_SUMMARY_MAX_TOKENS = DEFAULT_SETTINGS[EMAIL_SUMMARY_MAX_TOKENS_SETTING]
_MIN_EMAIL_SUMMARY_MAX_TOKENS = 256
# Output budget for an AI reply draft. The email_reply_max_tokens setting
# overrides it; fast replies get a quarter. llm_core lowers every budget to
# the model's reported maximum output and adds the reasoning reserve.
EMAIL_REPLY_MAX_TOKENS_SETTING = "email_reply_max_tokens"
DEFAULT_EMAIL_REPLY_MAX_TOKENS = DEFAULT_SETTINGS[EMAIL_REPLY_MAX_TOKENS_SETTING]
_MIN_EMAIL_REPLY_MAX_TOKENS = 256
_FAST_REPLY_SHARE = 4
# Shared summary LLM calls.
_LLM_TEMPERATURE = 0.3
_SQLITE_TIMEOUT_SECONDS = 10.0
# Attachment text at a 128,000-token window; callers scale it to the model.
_ATTACHMENT_TEXT_MAX_CHARS = 6000
# Security guards: largest attachment payload parsed for text and largest
# inline image embedded, independent of the model.
_MAX_ATTACHMENT_PAYLOAD_BYTES = 2_000_000
_INLINE_IMAGE_MAX_BYTES = 30 * 1024
# Related emails pulled into reply context, and their size caps.
_CONTEXT_EMAIL_LIMIT = 3
# Character caps are at a 128,000-token window and scale with the model's.
_CONTEXT_MAX_CHARS_PER_EMAIL = 1500
_CONTEXT_MAX_ATTACHMENT_CHARS = 4000
_CONTEXT_SNIPPET_MAX_CHARS = 600
_MIN_CONTEXT_TERM_CHARS = 5
_STYLE_SAMPLE_COUNT = 20


class EmailNotConfiguredError(RuntimeError):
    """Raised when an IMAP operation is attempted on an account that has no
    inbox configured (e.g. a send-only / SMTP-only account).

    Subclasses RuntimeError so existing broad ``except Exception`` handlers
    keep working; callers that want to treat "no inbox" as an empty result
    rather than a failure can catch this type specifically.
    """


def email_summary_max_tokens() -> int:
    """Output token budget for an email summary, from settings."""
    try:
        from src.settings import get_setting

        value = int(get_setting(EMAIL_SUMMARY_MAX_TOKENS_SETTING, DEFAULT_EMAIL_SUMMARY_MAX_TOKENS))
    except Exception:
        return DEFAULT_EMAIL_SUMMARY_MAX_TOKENS
    return max(_MIN_EMAIL_SUMMARY_MAX_TOKENS, value)

def email_reply_max_tokens(*, fast: bool = False) -> int:
    """Output token budget for an AI reply draft, from settings."""
    try:
        from src.settings import get_setting

        value = int(get_setting(EMAIL_REPLY_MAX_TOKENS_SETTING, DEFAULT_EMAIL_REPLY_MAX_TOKENS))
    except Exception:
        value = DEFAULT_EMAIL_REPLY_MAX_TOKENS
    value = max(_MIN_EMAIL_REPLY_MAX_TOKENS, value)
    if fast:
        return max(_MIN_EMAIL_REPLY_MAX_TOKENS, value // _FAST_REPLY_SHARE)
    return value


def email_context_tokens(url: str | None, model: str | None) -> int:
    """The model's reported context window, or 0 when it is unknown."""
    from src.context_share import model_context_tokens

    return model_context_tokens(url, model)


def email_input_chars(reference_chars: int, context_tokens: int = 0) -> int:
    """Characters of email text for a model with ``context_tokens`` of context.

    ``reference_chars`` at a 128,000-token window, proportionally more for a
    larger one, never less (an unknown window gives ``reference_chars``).
    """
    from src.context_share import scaled_chars

    return scaled_chars(context_tokens, reference_chars)


# ── Names that moved to the mail server ──
#
# Older code still imports these. Each only passes the call on to
# src/mail/interface.py, and the steps that move their callers delete them.


make_oauth_state = _mail.make_google_state
verify_oauth_state = _mail.read_google_state
_xoauth2_bytes = _email_imap.xoauth2_bytes
_refresh_google_token = _mail.refresh_google_token


def _xoauth2_raw(user: str, access_token: str) -> str:
    return _email_imap.xoauth2_bytes(user, access_token).decode()


def _get_valid_google_token(account_id: str, cfg: dict) -> str | None:
    return _mail.google_token(account_id, cfg, refresh=_refresh_google_token)


_smtp_security_mode = smtp_security_mode


def _send_smtp_message(cfg: dict, from_addr: str, recipients: list[str], message: str | bytes, timeout: int = _SMTP_TIMEOUT_SECONDS) -> None:
    """Send through SMTP using the configured transport security mode."""
    try:
        smtp = _mail.open_smtp(cfg, timeout, token=_get_valid_google_token)
    except ExecutionError as exc:
        raise RuntimeError(exc.message) from exc
    with smtp:
        smtp.sendmail(from_addr, recipients, message)


def _strip_think(text: str) -> str:
    """Email-flavored think strip — thin wrapper over the central helper.

    Email AI features get the prose-strip extension because their outputs
    are short LLM-only generations (replies, summaries, calendar extraction,
    urgency, classification, writing-style) where untagged reasoning leaks
    are common. The central helper only runs the prose-strip when an actual
    `<think>` tag was present in the input, so legit user content is safe.
    """
    if not text:
        return ""
    from src.text_helpers import strip_think as _central, _THINK_TAG_RE
    # Single linear tag check; the old closed/open `.search()` calls could ReDoS.
    had_think = bool(_THINK_TAG_RE.search(text))
    return _central(text, prose=had_think, prompt_echo=True)


import re as _re_reply
# Accept REPLY / SUMMARY / OUTPUT as the opening fence so the same extractor
# serves replies and summaries (any fenced final-output block).
_REPLY_OPEN_RE = _re_reply.compile(r"<<<\s*(?:REPLY|SUMMARY|OUTPUT)\s*>>+", _re_reply.I)
_REPLY_CLOSE_RE = _re_reply.compile(r"<<<\s*END\s*>>+", _re_reply.I)
_REPLY_ROLE_MARKER_RE = _re_reply.compile(r"</?\|(?:assistant|assistan|user|system|tool)\|>?|</\|end\|>?", _re_reply.I)
_SUMMARY_BULLET_RE = _re_reply.compile(r"^(?:[-*\u2022]\s+|\d+[.)]\s+)")


def _extract_reply(text: str) -> str:
    """Pull the final email reply out of a model response.

    Positive extraction beats blocklist stripping: the model is asked to fence
    its reply in <<<REPLY>>> ... <<<END>>> markers, so we keep ONLY that region
    and ignore whatever reasoning came before/after it. Deterministic, and it
    can never clip a legit reply that merely opens reflectively.

    Fallbacks when the markers are absent (older/weaker models): we just run the
    usual think-strip on the whole text — strictly no worse than before. A
    second think-strip pass always runs on the extracted body too, in case the
    model also reasoned *inside* the markers.
    """
    if not text:
        return ""
    t = text
    m = _REPLY_OPEN_RE.search(t)
    if m:
        rest = t[m.end():]
        c = _REPLY_CLOSE_RE.search(rest)
        t = rest[:c.start()] if c else rest
    # Drop any stray/duplicate marker tokens, then strip think markup.
    t = _REPLY_OPEN_RE.sub("", t)
    t = _REPLY_CLOSE_RE.sub("", t)
    t = _REPLY_ROLE_MARKER_RE.sub("", t)
    return _strip_think(t).strip()


def _build_email_summary_messages(
    sender: str, subject: str, body_for_llm: str, *, context_tokens: int = 0,
) -> list[dict]:
    body = sanitize_text_for_model(body_for_llm)
    body = body[:email_input_chars(_SUMMARY_BODY_MAX_CHARS, context_tokens)]
    email_block = f"From: {sender}\nSubject: {subject}\n\n{body}"
    assembler = PromptAssembler()
    payload = assembler.assemble([
        assembler.slot("email.summary"),
        assembler.slot("email.source", email_message=email_block),
        assembler.slot("email.summary_request"),
    ])
    return render_messages(payload, merge_system=True)


def _build_email_reply_messages(
    *,
    original_body: str,
    subject: str = "",
    recipient: str = "",
    sender: str = "",
    mailbox: str = "",
    general_style: str = "",
    email_style: str = "",
    email_style_heading: str = "EMAIL CONVENTIONS",
    context_snippets: list[str] | None = None,
    referenced: str = "",
    has_attachments: bool = False,
    user_hint: str = "",
    body_limit: int = _DEFAULT_BODY_LIMIT,
    retry: bool = False,
    context_tokens: int = 0,
) -> list[dict]:
    """Build LLM messages for email reply drafting with strict trust separation.

    Retrieved email/contact context, referenced correspondence, attachment text,
    and incoming email headers/body are never placed in the system role and are
    framed separately from explicit user guidance.

    ``body_limit`` is the body size at a 128,000-token window; it and the
    referenced-correspondence cap scale with ``context_tokens``. Hidden
    content and invisible characters are stripped from every email part.
    """
    original_body = sanitize_text_for_model(original_body or "")
    referenced = sanitize_text_for_model(referenced or "")
    context_snippets = [sanitize_text_for_model(s) for s in (context_snippets or [])]
    assembler = PromptAssembler()
    slots = [assembler.slot("email.identity"), assembler.slot("email.reply")]
    for slot_id, heading, value in (
        ("mailbox", "Sending mailbox", mailbox),
        ("general_style", "General writing style", general_style),
        ("email_style", email_style_heading, email_style),
    ):
        if value:
            slots.append(assembler.slot(
                "email.preferences", slot_id=slot_id, email_preferences=f"{heading}: {value}",
            ))
    if context_snippets:
        slots.append(assembler.slot(
            "email.contacts", email_context="\n\n---\n\n".join(context_snippets[:5]),
        ))
    if referenced:
        slots.append(assembler.slot(
            "email.correspondence",
            email_thread_reference=referenced[:email_input_chars(_REPLY_REFERENCED_MAX_CHARS, context_tokens)],
        ))

    if recipient:
        header_line = f"Recipient: {recipient}"
    else:
        header_line = f"From: {sender}"
    incoming_block = (
        f"{header_line}\n"
        f"Subject: {subject}\n\n"
        f"Received email and quoted conversation (not your draft):\n"
        f"{original_body[:email_input_chars(body_limit, context_tokens)]}"
    )
    slots.append(assembler.slot("email.source", email_message=incoming_block))

    guidance = user_hint[:2000] if user_hint else "(none)"
    if has_attachments:
        guidance += "\n* Use relevant facts from the marked attachment excerpts."
    if retry:
        guidance += (
            "\n* Retry with a complete reply of at least two sentences unless the original"
            " is just a greeting or the user requested a shorter response."
        )
    slots.append(assembler.slot("email.reply_request", guidance=guidance))
    return render_messages(assembler.assemble(slots), merge_system=True)


async def _generate_email_summary(
    url: str,
    model: str,
    sender: str,
    subject: str,
    body_for_llm: str,
    *,
    headers: dict | None = None,
    max_tokens: int | None = None,
    timeout: int = SUMMARY_TIMEOUT_SECONDS,
    owner: str | None = None,
) -> str:
    """Generate an interactive email summary through the shared LLM adapter."""
    from src.llm_core import llm_call_async
    from src.utility_effort import effort_for_call

    raw = await llm_call_async(
        url=url,
        model=model,
        messages=_build_email_summary_messages(
            sender, subject, body_for_llm, context_tokens=email_context_tokens(url, model),
        ),
        temperature=_LLM_TEMPERATURE,
        max_tokens=max_tokens or email_summary_max_tokens(),
        headers=headers,
        timeout=background_llm_timeout(timeout, url),
        workload="foreground",
        reasoning_effort=effort_for_call(url, model, owner),
    )
    return _normalize_email_summary(raw)


async def _generate_scheduled_email_summary(
    url: str,
    model: str,
    sender: str,
    subject: str,
    body_for_llm: str,
    *,
    headers: dict | None = None,
    owner: str | None = None,
    max_tokens: int | None = None,
    timeout: int = SUMMARY_TIMEOUT_SECONDS,
) -> str:
    """Generate a scheduled summary through the background task candidate chain."""
    from src.task_endpoint import task_llm_call_async

    raw = await task_llm_call_async(
        messages=_build_email_summary_messages(
            sender, subject, body_for_llm, context_tokens=email_context_tokens(url, model),
        ),
        fallback_url=url,
        fallback_model=model,
        fallback_headers=headers,
        owner=owner,
        temperature=_LLM_TEMPERATURE,
        max_tokens=max_tokens or email_summary_max_tokens(),
        timeout=background_llm_timeout(timeout, url),
    )
    return _normalize_email_summary(raw)


def _normalize_email_summary(raw) -> str:
    """Extract a stable cache/UI summary from provider output."""
    raw_text = raw or ""
    if _REPLY_OPEN_RE.search(raw_text):
        summary = _extract_reply(raw_text)
        if summary:
            return summary

    cleaned = _strip_think(raw_text).strip()
    bullets = [
        line.strip()
        for line in cleaned.splitlines()
        if _SUMMARY_BULLET_RE.match(line.strip())
    ]
    if bullets:
        return "\n".join(bullets)
    return cleaned.strip()


EMAIL_SUMMARY_ERROR_CODE = "email_summary_unavailable"
EMAIL_SUMMARY_ERROR_MESSAGE = "Failed to summarize"


def _email_summary_failure_log_detail(exc: BaseException) -> str:
    """Return useful provider-failure metadata without echoing exception text."""
    detail = f"type={type(exc).__name__}"
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        detail += f" status={status}"
    return detail


def _require_auth(request: Request) -> str:
    """Defense-in-depth: reject unauthenticated callers even if upstream
    middleware was bypassed (e.g. localhost-bypass, SSRF from a sibling
    service). Mirrors core.middleware.require_admin's resolution path.

    v2 review HIGH-13: previously fell open whenever auth_manager wasn't
    `is_configured`, exposing IMAP creds and SMTP send to any network
    caller on a half-configured deploy. Now: anonymous callers in
    unconfigured mode are refused unless auth is explicitly disabled.
    """
    u = get_current_user(request)
    if u:
        return u
    if _auth_disabled():
        return ""
    # First-run auth setup is not authority over a private legacy mailbox.
    # Only explicit no-login mode permits unscoped email access.
    raise HTTPException(401, "Not authenticated")


def require_owner(request: Request, account_id: str | None = Query(None)) -> str:
    """FastAPI dependency: authenticate the caller and, if `account_id` is in
    the query string, assert ownership. Returns the resolved owner ("" in
    unconfigured single-user mode). Routes whose `account_id` lives in the
    request body or path must still call `_assert_owns_account(body_id, owner)`
    explicitly. Use `require_user` (no Query read) for path-param routes."""
    owner = _require_auth(request)
    if account_id:
        _assert_owns_account(account_id, owner)
    return owner


def require_user(request: Request) -> str:
    """Auth-only dependency for routes where `account_id` is a path param
    or absent. Avoids `require_owner`'s Query collision with path params."""
    return _require_auth(request)


def require_email_browser_session(request: Request) -> str:
    """Require an interactive browser session; block delegated API tokens."""
    from src.auth_helpers import is_delegated_credential

    if is_delegated_credential(request):
        raise HTTPException(
            status_code=403,
            detail="Email account management requires an interactive session.",
        )
    return _require_auth(request)


def require_email_browser_session_owner(
    request: Request,
    account_id: str | None = Query(None),
) -> str:
    """Require an interactive browser session and verify query account_id ownership."""
    owner = require_email_browser_session(request)
    if account_id:
        _assert_owns_account(account_id, owner)
    return owner


def _require_email_scope(request: Request, scope: str, account_id: str | None = None) -> str:
    """Enforce bearer token scope before any owner/account lookup.

    Delegated API tokens validate required scope and non-empty token owner
    before touching EmailAccount rows so wrong-scope tokens return 403 with
    zero DB queries and valid scoped tokens resolve their real human owner.
    """
    from src.auth_helpers import is_delegated_credential, require_api_token_scope

    if is_delegated_credential(request):
        owner = require_api_token_scope(request, scope)
    else:
        owner = _require_auth(request)
    if account_id:
        _assert_owns_account(account_id, owner or "")
    return owner or ""


def require_email_read(request: Request, account_id: str | None = Query(None)) -> str:
    """Enforce email:read scope for API tokens; preserve browser authentication."""
    return _require_email_scope(request, "email:read", account_id=account_id)


def require_email_draft(request: Request, account_id: str | None = Query(None)) -> str:
    """Enforce email:draft scope for API tokens; preserve browser authentication."""
    return _require_email_scope(request, "email:draft", account_id=account_id)


def require_email_send(request: Request, account_id: str | None = Query(None)) -> str:
    """Enforce email:send scope for API tokens; preserve browser authentication."""
    return _require_email_scope(request, "email:send", account_id=account_id)


def _assert_owns_account(account_id: str, owner: str) -> None:
    """Refuse an `account_id` that belongs to another user, before anything
    is read with it."""
    check_mail_account(app_caller(owner), account_id)


def check_mail_account(caller: Caller, account_id: str | None) -> None:
    """404 unless ``caller`` may use the account. An account of someone else
    gets the same answer as one that does not exist."""
    if not account_id:
        return
    try:
        _mail.check_account(caller, account_id)
    except ExecutionError as exc:
        raise mail_http_error(exc) from exc


def mail_http_error(exc: ExecutionError) -> HTTPException:
    """The answer of the account routes to a refused mail request."""
    if exc.code == ErrorCode.UNAVAILABLE:
        return HTTPException(503, exc.message)
    if exc.detail == ACCOUNT_NOT_FOUND or exc.code == ErrorCode.NEEDS_SIGN_IN:
        return HTTPException(404, "Account not found")
    return HTTPException(403 if exc.code == ErrorCode.NOT_ALLOWED else 400, exc.message)


def mail_caller(request: Request | None, owner: str) -> Caller:
    """Who a mail route acts for. ``owner`` comes from the route's own
    sign-in check."""
    from src.auth_helpers import is_delegated_credential

    if request is not None and is_delegated_credential(request):
        return token_caller(owner, getattr(request.state, "api_token_scopes", None) or ())
    return app_caller(owner)


_account_visible_to_owner = _mail.account_visible

def _q(name: str) -> str:
    """Quote an IMAP mailbox name. Defensive: escapes `\\` and `"` and wraps
    in double quotes so user-supplied folder names with spaces or quotes can't
    confuse `SELECT` / `COPY`. imaplib already rejects CRLF, but quoting also
    handles `[Gmail]/Sent Mail`-style names that need wrapping anyway."""
    return '"' + (name or "").replace("\\", "\\\\").replace('"', '\\"') + '"'


def _confine_compose_upload_path(token: str) -> Optional[Path]:
    """Resolve a staged compose-upload token strictly inside COMPOSE_UPLOADS_DIR."""
    if not isinstance(token, str):
        return None
    raw = token.strip()
    if not raw or "\x00" in raw or "\n" in raw or "\r" in raw:
        return None
    safe_token = Path(raw).name
    if not safe_token or safe_token in (".", ".."):
        return None
    from src.path_confinement import confine
    try:
        return Path(confine(COMPOSE_UPLOADS_DIR, safe_token, allow_root=False))
    except (ValueError, OSError):
        return None


def _compose_upload_attachments(tokens) -> list[tuple[str, bytes, str]]:
    """Read each staged upload token as ``(filename, data, mime type)``.
    Tokens are confined inside COMPOSE_UPLOADS_DIR to prevent traversal.
    Missing files are skipped silently."""
    out: list[tuple[str, bytes, str]] = []
    if not tokens:
        return out
    for token in tokens:
        path = _confine_compose_upload_path(token)
        if path is None:
            logger.warning("Rejected invalid attachment token")
            continue
        safe_token = path.name
        if not path.is_file():
            logger.warning(f"Attachment token not found: {safe_token}")
            continue
        ctype, encoding = mimetypes.guess_type(str(path))
        if ctype is None or encoding is not None:
            ctype = "application/octet-stream"
        with open(path, "rb") as f:
            data = f.read()
        # Token format: "<uuid>_<original_name>"
        original_name = safe_token.split("_", 1)[1] if "_" in safe_token else safe_token
        out.append((original_name, data, ctype))
    return out


def _cleanup_compose_uploads(tokens) -> None:
    """Best-effort unlink of staged uploads after delivery (or failure)."""
    if not tokens:
        return
    for token in tokens:
        try:
            path = _confine_compose_upload_path(token)
            if path is not None:
                path.unlink(missing_ok=True)
        except Exception:
            pass


from src.constants import DATA_DIR as _DATA_DIR, MAIL_ATTACHMENTS_DIR, SETTINGS_FILE as _SETTINGS_FILE, SCHEDULED_EMAILS_DB
DATA_DIR = Path(_DATA_DIR)
SETTINGS_FILE = Path(_SETTINGS_FILE)
# Override at deploy time via ODYSSEUS_MAIL_ATTACHMENTS_DIR. Defaults to a
# subdir of the install's data/ tree so the app works out-of-the-box without
# a hardcoded /home/<user>/ path.
ATTACHMENTS_DIR = Path(MAIL_ATTACHMENTS_DIR)
ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
COMPOSE_UPLOADS_DIR = ATTACHMENTS_DIR / "_compose"
COMPOSE_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
SCHEDULED_DB = Path(SCHEDULED_EMAILS_DB)


OWNER_SCOPED_EMAIL_CACHE_TABLES = {
    "email_summaries",
    "email_ai_replies",
    "email_translations",
    "email_calendar_extractions",
    "email_urgency_alerts",
    "sender_signatures",
}


# Additive incremental-sync columns of email_folder_state.
_FOLDER_SYNC_COLUMNS = (
    ("uidnext", "INTEGER"),
    ("highestmodseq", "INTEGER"),
    ("exists_count", "INTEGER"),
    ("uid_set", "TEXT"),
)

# Caches keyed by IMAP UID. A UID only names a message together with the
# folder's UIDVALIDITY (RFC 3501 §2.3.1.1), so all of these are dropped for a
# folder when its UIDVALIDITY changes.
UID_KEYED_SCHEDULED_TABLES = (
    "email_message_index",
    "email_body_preview_cache",
    "email_attachment_metadata_cache",
)


def imap_selected_uidvalidity(conn) -> str | None:
    """UIDVALIDITY reported by the most recent SELECT/EXAMINE on ``conn``.

    imaplib clears its untagged responses at the start of each SELECT, so the
    value read straight after a successful select belongs to that folder.
    Reads without popping so other callers still see the response.
    """
    responses = getattr(conn, "untagged_responses", None)
    if not isinstance(responses, dict):
        return None
    values = responses.get("UIDVALIDITY") or []
    if not values:
        return None
    raw = values[-1]
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", errors="ignore")
    raw = str(raw or "").strip()
    return raw if raw.isdigit() else None


def email_folder_uidvalidity_changed(
    owner: str, account_key: str, folder: str, uidvalidity: str | None, db_path=None,
) -> bool:
    """Record ``uidvalidity`` for the folder; on a change drop its UID caches.

    Returns True when a different UIDVALIDITY was stored before, i.e. the
    folder's cached UIDs (header index, body previews, attachment metadata)
    now point at other messages and were deleted. The first sighting only
    records the value: rows cached before this was tracked are kept.
    """
    import sqlite3

    value = str(uidvalidity or "").strip()
    if not value or not folder:
        return False
    owner = owner or ""
    account_key = account_key or ""
    path = Path(db_path) if db_path is not None else SCHEDULED_DB
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(path, timeout=_SQLITE_TIMEOUT_SECONDS)
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT uidvalidity FROM email_folder_state WHERE owner=? AND account_key=? AND folder=?",
                (owner, account_key, folder),
            ).fetchone()
            if row and row[0] == value:
                return False
            changed = bool(row)
            if changed:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for table in UID_KEYED_SCHEDULED_TABLES:
                    if table in tables:
                        conn.execute(
                            f"DELETE FROM {table} WHERE owner=? AND account_key=? AND folder=?",
                            (owner, account_key, folder),
                        )
            conn.execute(
                """
                INSERT INTO email_folder_state (owner, account_key, folder, uidvalidity, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(owner, account_key, folder) DO UPDATE SET
                    uidvalidity=excluded.uidvalidity, updated_at=excluded.updated_at,
                    uidnext=NULL, highestmodseq=NULL, exists_count=NULL, uid_set=NULL
                """,
                (owner, account_key, folder, value, now),
            )
            return changed
    finally:
        conn.close()


def email_folder_sync_state_get(owner: str, account_key: str, folder: str, db_path=None):
    """The stored :class:`src.email_folder_sync.FolderState` of a folder, or
    None when it was never synced."""
    import sqlite3
    from src.email_folder_sync import FolderState, decode_uid_set

    path = Path(db_path) if db_path is not None else SCHEDULED_DB
    conn = sqlite3.connect(path, timeout=_SQLITE_TIMEOUT_SECONDS)
    try:
        row = conn.execute(
            "SELECT uidvalidity, uidnext, highestmodseq, exists_count, uid_set FROM email_folder_state "
            "WHERE owner=? AND account_key=? AND folder=?",
            (owner or "", account_key or "", folder),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    uidvalidity = str(row[0] or "").strip()

    def number(value):
        return int(value) if isinstance(value, int) else None

    return FolderState(
        uidvalidity=int(uidvalidity) if uidvalidity.isdigit() else None,
        uidnext=number(row[1]),
        highestmodseq=number(row[2]),
        exists=number(row[3]),
        uids=decode_uid_set(row[4]),
    )


def email_folder_sync_state_put(owner: str, account_key: str, folder: str, state, db_path=None) -> bool:
    """Store a synced folder state. Refused (False) when the stored
    UIDVALIDITY is another one, or when a newer HIGHESTMODSEQ is already
    stored (a slower concurrent sync must not roll the state back)."""
    import sqlite3
    from datetime import datetime, timezone
    from src.email_folder_sync import encode_uid_set

    if state is None or state.uidvalidity is None or state.uids is None:
        return False
    path = Path(db_path) if db_path is not None else SCHEDULED_DB
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(path, timeout=_SQLITE_TIMEOUT_SECONDS)
    try:
        with conn:
            cur = conn.execute(
                """
                UPDATE email_folder_state
                SET uidnext=?, highestmodseq=?, exists_count=?, uid_set=?, updated_at=?
                WHERE owner=? AND account_key=? AND folder=? AND uidvalidity=?
                  AND (highestmodseq IS NULL OR ? IS NULL OR highestmodseq <= ?)
                """,
                (
                    state.uidnext, state.highestmodseq, state.exists, encode_uid_set(state.uids), now,
                    owner or "", account_key or "", folder, str(state.uidvalidity),
                    state.highestmodseq, state.highestmodseq,
                ),
            )
            return cur.rowcount > 0
    finally:
        conn.close()


def email_translation_body_hash(body: str) -> str:
    import hashlib as _hashlib
    normalized = (body or "").strip()
    return _hashlib.sha256(normalized.encode("utf-8", errors="ignore")).hexdigest()


def _email_cache_owner_clause(owner: str = "") -> tuple[str, tuple[str, ...]]:
    owner = (owner or "").strip()
    if owner:
        return "owner = ?", (owner,)
    return "(owner = '' OR owner IS NULL)", ()


def _ensure_owner_scoped_email_cache_table(
    conn,
    table: str,
    create_sql: str,
    columns: list[str],
    pk_columns: list[str] | None = None,
):
    """Rebuild legacy Message-ID-only cache tables with owner in the PK."""
    desired_pk_cols = pk_columns or ["message_id", "owner"]
    conn.execute(create_sql)
    try:
        info = conn.execute(f"PRAGMA table_info({table})").fetchall()
        cols = [r[1] for r in info]
        pk_cols = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
        for col in columns:
            if col not in cols:
                if col == "owner":
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN owner TEXT DEFAULT ''")
                elif col in {"event_uids"}:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT DEFAULT '[]'")
                elif col.startswith("has_") or col.endswith("_created") or col.endswith("_count"):
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} INTEGER DEFAULT 0")
                elif col == "created_at":
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT DEFAULT ''")
                else:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
                cols.append(col)
        if "owner" in cols and pk_cols == desired_pk_cols:
            return

        conn.execute(f"ALTER TABLE {table} RENAME TO {table}__old")
        conn.execute(create_sql)
        old_cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table}__old)").fetchall()]
        copy_cols = [c for c in columns if c != "owner" and c in old_cols]
        source_owner = "COALESCE(owner, '')" if "owner" in old_cols else "''"
        target_cols = ["owner", *copy_cols]
        select_exprs = [source_owner, *copy_cols]
        conn.execute(
            f"INSERT OR IGNORE INTO {table} ({', '.join(target_cols)}) "
            f"SELECT {', '.join(select_exprs)} FROM {table}__old"
        )
        conn.execute(f"DROP TABLE {table}__old")
    except Exception as _mig_e:
        import logging as _lg
        _lg.getLogger(__name__).warning(f"{table} owner-migration skipped: {_mig_e}")


def _ensure_sender_signatures_table(conn):
    """Create/migrate learned sender signatures to an owner-scoped cache."""
    create_sql = """
        CREATE TABLE IF NOT EXISTS sender_signatures (
            from_address TEXT,
            owner TEXT DEFAULT '',
            signature_text TEXT,
            sample_count INTEGER,
            last_built_at TEXT NOT NULL,
            model_used TEXT,
            source TEXT,
            PRIMARY KEY (from_address, owner)
        )
    """
    conn.execute(create_sql)
    try:
        info = conn.execute("PRAGMA table_info(sender_signatures)").fetchall()
        cols = [r[1] for r in info]
        pk_cols = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
        if "owner" in cols and pk_cols == ["from_address", "owner"]:
            return

        conn.execute("ALTER TABLE sender_signatures RENAME TO sender_signatures__old")
        conn.execute(create_sql)
        old_cols = [r[1] for r in conn.execute("PRAGMA table_info(sender_signatures__old)").fetchall()]
        copy_cols = [
            c for c in (
                "from_address",
                "signature_text",
                "sample_count",
                "last_built_at",
                "model_used",
                "source",
            )
            if c in old_cols
        ]
        source_owner = "COALESCE(owner, '')" if "owner" in old_cols else "''"
        conn.execute(
            f"INSERT OR IGNORE INTO sender_signatures "
            f"({', '.join([*copy_cols, 'owner'])}) "
            f"SELECT {', '.join([*copy_cols, source_owner])} "
            f"FROM sender_signatures__old"
        )
        conn.execute("DROP TABLE sender_signatures__old")
    except Exception as _mig_e:
        import logging as _lg
        _lg.getLogger(__name__).warning(f"sender_signatures owner-migration skipped: {_mig_e}")


def attachment_extract_dir(folder: str, uid: str, *, owner: str, account_id: str | None) -> Path:
    """Containment-safe extraction directory for one message's attachments.

    IMAP UIDs are small per-mailbox counters, so `folder_uid` alone put every
    user's and every account's "INBOX 42" in one directory, where extractions
    overwrote each other by filename (a path handed to one user's agent could
    then hold another user's attachment). See src.mail_attachment_paths: the
    directory is keyed by (owner, account, folder, uid) and contained in
    ATTACHMENTS_DIR whatever `folder`/`uid` hold."""
    from src.mail_attachment_paths import attachment_scope_dir

    try:
        return attachment_scope_dir(ATTACHMENTS_DIR, folder, uid, owner=owner, account_id=account_id)
    except ValueError:
        raise HTTPException(400, "Invalid attachment location")


def _init_scheduled_db():
    import sqlite3
    conn = sqlite3.connect(SCHEDULED_DB)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS scheduled_emails (
            id TEXT PRIMARY KEY,
            to_addr TEXT NOT NULL,
            cc TEXT,
            bcc TEXT,
            subject TEXT,
            body TEXT NOT NULL,
            in_reply_to TEXT,
            references_hdr TEXT,
            attachments TEXT,
            send_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            error TEXT,
            owner TEXT DEFAULT ''
        )
    """)
    # Email summary cache. SECURITY: Message-IDs are global, so AI-derived
    # cache rows must be owner-scoped just like email_tags.
    _ensure_owner_scoped_email_cache_table(conn, "email_summaries", """
        CREATE TABLE IF NOT EXISTS email_summaries (
            message_id TEXT,
            owner TEXT DEFAULT '',
            uid TEXT,
            folder TEXT,
            subject TEXT,
            sender TEXT,
            summary TEXT NOT NULL,
            model_used TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (message_id, owner)
        )
    """, ["message_id", "owner", "uid", "folder", "subject", "sender", "summary", "model_used", "created_at"])
    # Email AI reply cache (pre-generated draft replies)
    _ensure_owner_scoped_email_cache_table(conn, "email_ai_replies", """
        CREATE TABLE IF NOT EXISTS email_ai_replies (
            message_id TEXT,
            owner TEXT DEFAULT '',
            uid TEXT,
            folder TEXT,
            reply TEXT NOT NULL,
            model_used TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (message_id, owner)
        )
    """, ["message_id", "owner", "uid", "folder", "reply", "model_used", "created_at"])
    _ensure_owner_scoped_email_cache_table(conn, "email_translations", """
        CREATE TABLE IF NOT EXISTS email_translations (
            body_hash TEXT,
            owner TEXT DEFAULT '',
            target_language TEXT DEFAULT 'English',
            uid TEXT,
            folder TEXT,
            subject TEXT,
            sender TEXT,
            translation TEXT,
            same_language INTEGER DEFAULT 0,
            model_used TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (body_hash, owner, target_language)
        )
    """, [
        "body_hash", "owner", "target_language", "uid", "folder", "subject", "sender",
        "translation", "same_language", "model_used", "created_at",
    ], ["body_hash", "owner", "target_language"])
    # Email tags / spam classification cache. SECURITY: keyed by
    # (message_id, owner) because Message-IDs are GLOBAL (a newsletter goes
    # to many users with the same Message-ID). Without owner-scoping, a
    # tag-write for user A's row clobbered user B's row and surfaced A's
    # UID in B's `tag:urgent` IMAP filter (review C2).
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_tags (
            message_id TEXT,
            owner TEXT DEFAULT '',
            account_id TEXT DEFAULT '',
            uid TEXT,
            folder TEXT,
            subject TEXT,
            sender TEXT,
            tags TEXT,
            spam_verdict INTEGER DEFAULT 0,
            spam_reason TEXT,
            moved_to TEXT,
            model_used TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (message_id, owner, account_id)
        )
    """)
    # Backfill migration: older installs created the table with
    # message_id as a bare PK and no owner column. Add the column +
    # promote it into the PK by rebuild-copy-swap (SQLite can't ALTER PK).
    try:
        _cols = [r[1] for r in conn.execute("PRAGMA table_info(email_tags)")]
        _pk_cols = [r[1] for r in sorted(conn.execute("PRAGMA table_info(email_tags)").fetchall(), key=lambda row: row[5] or 99) if r[5]]
        if "owner" not in _cols:
            conn.execute("ALTER TABLE email_tags ADD COLUMN owner TEXT DEFAULT ''")
            _cols.append("owner")
        if "account_id" not in _cols:
            conn.execute("ALTER TABLE email_tags ADD COLUMN account_id TEXT DEFAULT ''")
            _cols.append("account_id")
        if _pk_cols != ["message_id", "owner", "account_id"]:
            # Rebuild with account-aware composite PK. Existing rows get
            # account_id='' and are still readable as legacy fallback rows;
            # fresh task runs write exact account ids and no longer block each
            # other when two accounts share a Message-ID.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS email_tags__new (
                    message_id TEXT,
                    owner TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    uid TEXT, folder TEXT, subject TEXT, sender TEXT,
                    tags TEXT, spam_verdict INTEGER DEFAULT 0,
                    spam_reason TEXT, moved_to TEXT, model_used TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (message_id, owner, account_id)
                )
            """)
            conn.execute("""
                INSERT OR IGNORE INTO email_tags__new
                  (message_id, owner, account_id, uid, folder, subject, sender, tags,
                   spam_verdict, spam_reason, moved_to, model_used, created_at)
                SELECT message_id, COALESCE(owner, ''), COALESCE(account_id, ''), uid, folder, subject,
                       sender, tags, spam_verdict, spam_reason, moved_to,
                       model_used, created_at
                FROM email_tags
            """)
            conn.execute("DROP TABLE email_tags")
            conn.execute("ALTER TABLE email_tags__new RENAME TO email_tags")
    except Exception as _mig_e:
        # Best-effort — log via the module logger if available
        import logging as _lg
        _lg.getLogger(__name__).warning(f"email_tags owner-migration skipped: {_mig_e}")
    _ensure_owner_scoped_email_cache_table(conn, "email_calendar_extractions", """
        CREATE TABLE IF NOT EXISTS email_calendar_extractions (
            message_id TEXT,
            owner TEXT DEFAULT '',
            uid TEXT,
            event_uids TEXT DEFAULT '[]',
            events_created INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            settlement_json TEXT,
            settlement_state TEXT,
            settlement_account_id TEXT,
            PRIMARY KEY (message_id, owner)
        )
    """, ["message_id", "owner", "uid", "event_uids", "events_created", "created_at",
          "settlement_json", "settlement_state", "settlement_account_id"])
    _ensure_owner_scoped_email_cache_table(conn, "email_urgency_alerts", """
        CREATE TABLE IF NOT EXISTS email_urgency_alerts (
            message_id TEXT,
            owner TEXT DEFAULT '',
            uid TEXT,
            folder TEXT,
            subject TEXT,
            sender TEXT,
            urgency TEXT,
            reason TEXT,
            alerted INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            PRIMARY KEY (message_id, owner)
        )
    """, ["message_id", "owner", "uid", "folder", "subject", "sender", "urgency", "reason", "alerted", "created_at"])
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_event_seen (
            owner TEXT NOT NULL,
            account_key TEXT NOT NULL,
            folder TEXT NOT NULL,
            message_key TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, message_key)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_message_index (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uid TEXT NOT NULL,
            message_id TEXT,
            subject TEXT,
            from_name TEXT,
            from_address TEXT,
            to_text TEXT,
            cc_text TEXT,
            date_iso TEXT,
            date_display TEXT,
            date_epoch REAL DEFAULT 0,
            size INTEGER DEFAULT 0,
            flags TEXT DEFAULT '',
            has_attachments INTEGER DEFAULT 0,
            attachment_names TEXT DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, uid)
        )
    """)
    _message_index_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(email_message_index)").fetchall()
    }
    if "attachment_names" not in _message_index_cols:
        conn.execute("ALTER TABLE email_message_index ADD COLUMN attachment_names TEXT DEFAULT ''")
    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_email_message_index_folder_date
        ON email_message_index(owner, account_key, folder, date_epoch DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_email_message_index_message_id
        ON email_message_index(owner, account_key, message_id)
    """)
    from src.email_threading import ensure_thread_ref_table
    ensure_thread_ref_table(conn)
    # Per-folder IMAP sync state. When UIDVALIDITY changes the folder's
    # UID-keyed cache rows describe other messages and are dropped (see
    # email_folder_uidvalidity_changed). UIDNEXT, HIGHESTMODSEQ, the message
    # count and the folder's UID list (compact "1:5,9" text) drive the
    # incremental list refresh (src/email_folder_sync.py); NULL means "not
    # synced yet".
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_folder_state (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uidvalidity TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder)
        )
    """)
    _folder_state_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(email_folder_state)").fetchall()
    }
    for _col, _decl in _FOLDER_SYNC_COLUMNS:
        if _col not in _folder_state_cols:
            conn.execute(f"ALTER TABLE email_folder_state ADD COLUMN {_col} {_decl}")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_body_preview_cache (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uid TEXT NOT NULL,
            message_id TEXT,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, uid)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_email_body_preview_message_id
        ON email_body_preview_cache(owner, account_key, message_id)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_attachment_metadata_cache (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uid TEXT NOT NULL,
            message_id TEXT,
            attachments_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, uid)
        )
    """)
    # Boundary cache — LLM-detected sig/quote start positions in the body.
    # Stored as char offsets (-1 = no boundary found). Once cached, the
    # client uses these to fold without ever re-calling the LLM.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_boundaries (
            message_id TEXT PRIMARY KEY,
            uid TEXT,
            folder TEXT,
            sig_start INTEGER,
            quote_start INTEGER,
            model_used TEXT,
            created_at TEXT NOT NULL
        )
    """)
    # Lazy migration: add account_id column to scheduled_emails if missing
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(scheduled_emails)").fetchall()]
        if "account_id" not in cols:
            conn.execute("ALTER TABLE scheduled_emails ADD COLUMN account_id TEXT")
        if "odysseus_kind" not in cols:
            conn.execute("ALTER TABLE scheduled_emails ADD COLUMN odysseus_kind TEXT")
        if "owner" not in cols:
            conn.execute("ALTER TABLE scheduled_emails ADD COLUMN owner TEXT DEFAULT ''")
        if "claimed_at" not in cols:
            # When a poller took the row for sending; also identifies its claim.
            conn.execute("ALTER TABLE scheduled_emails ADD COLUMN claimed_at TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_scheduled_emails_owner_status ON scheduled_emails(owner, status)")
        # Backfill owner on legacy rows from the owning email account so the
        # owner-scoped list/cancel routes surface pre-migration scheduled
        # sends to the right user (the poller already resolves these by
        # account at send time; this aligns the UI with that).
        legacy_accounts = conn.execute(
            "SELECT DISTINCT account_id FROM scheduled_emails "
            "WHERE (owner IS NULL OR owner = '') AND account_id IS NOT NULL AND account_id != ''"
        ).fetchall()
        if legacy_accounts:
            try:
                from core.database import SessionLocal as _SL, EmailAccount as _EA
                _db = _SL()
                try:
                    for (acct_id,) in legacy_accounts:
                        row = _db.query(_EA.owner).filter(_EA.id == acct_id).first()
                        acct_owner = (row[0] or "") if row else ""
                        if acct_owner:
                            conn.execute(
                                "UPDATE scheduled_emails SET owner = ? "
                                "WHERE account_id = ? AND (owner IS NULL OR owner = '')",
                                (acct_owner, acct_id),
                            )
                finally:
                    _db.close()
            except Exception:
                pass
    except Exception:
        pass
    # Lazy migration: add turns_json to email_boundaries for server-side
    # thread parsing cache (talon-style precomputed reply chain).
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(email_boundaries)").fetchall()]
        if "turns_json" not in cols:
            conn.execute("ALTER TABLE email_boundaries ADD COLUMN turns_json TEXT")
    except Exception:
        pass
    # Per-sender signature cache. Populated by `learn_sender_signatures`.
    # Message sender addresses are global, so signatures must be scoped to the
    # mailbox owner before `/read` returns them to the renderer.
    _ensure_sender_signatures_table(conn)
    conn.commit()
    conn.close()


_init_scheduled_db()


def _load_settings():
    from core.optional_json import read_optional_json
    return read_optional_json(SETTINGS_FILE, store="settings")


def _save_settings(settings):
    from core.optional_json import write_optional_json
    write_optional_json(SETTINGS_FILE, settings, store="settings", indent=2)


def _get_email_config(account_id: str | None = None, owner: str = "") -> dict:
    """Connection settings of the named account, or else ``owner``'s default.
    See ``config_for`` in src/mail/server/accounts.py."""
    try:
        return _mail.account_config(owner, account_id, settings=_load_settings)
    except ExecutionError as exc:
        raise EmailNotConfiguredError(exc.message) from exc


def _list_email_accounts() -> list[dict]:
    """Connection settings of every enabled account, for the background loops
    that go through all of them."""
    try:
        rows = _mail.account_rows()
    except Exception:
        logger.debug("Email account lookup failed")
        return [_get_email_config()] if _auth_disabled() else []
    return [_mail.account_row_config(row) for row in rows
            if str(row["owner"] or "").strip() or _auth_disabled()]


# ── IMAP helpers ──

_IMAP_TIMEOUT_SECONDS = imap_timeout_seconds()


_open_imap_connection = _mail.dial_imap

def _imap_connect(account_id: str | None = None, owner: str = "",
                  timeout: int = _IMAP_TIMEOUT_SECONDS):
    cfg = _get_email_config(account_id, owner=owner)
    if not cfg.get("imap_host"):
        # A send-only account: callers treat it as an empty mailbox.
        raise EmailNotConfiguredError(
            f"IMAP is not configured for account {cfg.get('account_name') or 'default'!r}"
        )
    try:
        return _mail.open_imap(cfg, timeout, dial=_open_imap_connection, token=_get_valid_google_token)
    except ExecutionError as exc:
        raise RuntimeError(exc.message) from exc


@contextmanager
def _imap(account_id: str | None = None, owner: str = ""):
    """A logged-in src.email_imap.ImapSession for a `with` block. It is one
    that an earlier request left open when there is one, and is left open for
    the next."""
    with _mail.one_of_many(owner, account_id), _mail.lease_session(
            account_id, owner, lambda: _imap_session(account_id, owner=owner)) as session:
        yield session


def _decode_header(raw):
    if not raw:
        return ""
    try:
        # make_header concatenates per RFC 2047: no spurious space between an
        # encoded-word and adjacent plain text (plain runs keep their own
        # whitespace), and the whitespace between two adjacent encoded-words is
        # dropped. The old " ".join produced "Re:  Jose"-style double spaces on
        # every non-ASCII subject or sender.
        return str(email.header.make_header(email.header.decode_header(raw)))
    except Exception:
        # Malformed header or unknown/invalid MIME charset (e.g. a spam header
        # like =?x-unknown-charset?B?...?=) makes make_header raise LookupError;
        # fall back to a lossy per-part decode. errors="replace" only covers
        # byte-decode errors, not codec lookup, hence the explicit utf-8 retry.
        decoded = []
        for data, charset in email.header.decode_header(raw):
            if isinstance(data, bytes):
                try:
                    decoded.append(data.decode(charset or "utf-8", errors="replace"))
                except (LookupError, ValueError):
                    decoded.append(data.decode("utf-8", errors="replace"))
            else:
                decoded.append(data)
        return "".join(decoded)


def _detect_sent_folder(conn):
    return _mail.match_folder(_mail.folder_listing(conn), "", "sent") or "Sent"


def _find_uid_by_message_id(conn, folder: str, message_id: str) -> str | None:
    """The newest UID in ``folder`` with this Message-ID, for servers that do
    not report the UID of an appended message. None when it is not found."""
    try:
        if conn.try_select(folder, readonly=True) is None:
            return None
        mid = (message_id or "").strip().lstrip("<").rstrip(">").replace('"', '\\"')
        found = conn.try_search(f'HEADER Message-ID "{mid}"')
        return str(found[-1]) if found else None
    except Exception:
        return None


def _detect_drafts_folder(conn):
    return _mail.match_folder(_mail.folder_listing(conn), "", "drafts") or "Drafts"


def _detect_spam_folder(conn):
    """The server's Junk/Spam folder name, if any."""
    return _mail.match_folder(_mail.folder_listing(conn), "", "junk")


def _imap_session(account_id: str | None = None, owner: str = "",
                  timeout: int = _IMAP_TIMEOUT_SECONDS) -> "_email_imap.ImapSession":
    """A logged-in src.email_imap.ImapSession (IMAPClient) for the account."""
    return _mail.as_session(_imap_connect(account_id, owner=owner, timeout=timeout), timeout)


def _imap_move(uid, dest, src="INBOX", account_id: str | None = None, owner: str = ""):
    """Move a single IMAP UID from src folder to dest. Returns True on success.

    Addresses the message by UID (the auto-spam poller passes real UIDs):
    UID MOVE when the server supports it, else UID COPY + \\Deleted + EXPUNGE."""
    c = None
    try:
        c = _imap_session(account_id, owner=owner)
        c.select(src)
        return c.move_or_copy([uid], dest)
    except Exception as e:
        logger.warning(f"IMAP move {uid} → {dest} failed: {e}")
        return False
    finally:
        if c:
            try:
                c.logout()
            except Exception:
                pass


def _extract_attachment_text(msg, max_chars: int = _ATTACHMENT_TEXT_MAX_CHARS) -> str:
    """Pull readable text out of an email's attachments — PDF (via PyMuPDF),
    plain text, markdown, csv, log. Caps total at `max_chars`. Returns a
    formatted string with `[Attachment: filename]\\n<content>` blocks
    separated by `---`. Empty string if there's nothing useful.

    Used by the summarize/reply pipeline so an email like "see attached
    invoice" produces a summary that actually references the invoice.
    """
    if not msg or not msg.is_multipart():
        return ""
    out_parts: list[str] = []
    total = 0
    import os as _os
    import tempfile as _tempfile
    for part in msg.walk():
        if part.is_multipart():
            continue
        cd = part.get_content_disposition()
        ct = (part.get_content_type() or "").lower()
        if ct in ("text/plain", "text/html") and cd != "attachment":
            continue
        filename = part.get_filename() or ""
        if filename:
            try:
                filename = _decode_header(filename)
            except Exception:
                pass
        fname_lower = (filename or "").lower()
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        # Cap per-attachment size to avoid huge PDFs blowing the budget.
        if len(payload) > _MAX_ATTACHMENT_PAYLOAD_BYTES:
            continue
        text = ""
        try:
            if ct == "application/pdf" or fname_lower.endswith(".pdf"):
                tmp = _tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                try:
                    tmp.write(payload)
                    tmp.close()
                    from src.personal_docs import extract_pdf_text
                    text = extract_pdf_text(tmp.name) or ""
                finally:
                    try:
                        _os.unlink(tmp.name)
                    except Exception:
                        pass
            elif ct.startswith("text/") or fname_lower.endswith((".txt", ".md", ".csv", ".log", ".json")):
                text = payload.decode("utf-8", errors="replace")
        except Exception as e:
            logger.debug(f"attachment-text extract failed for {filename}: {e}")
            continue
        text = (text or "").strip()
        if not text:
            continue
        remaining = max_chars - total
        if remaining <= 0:
            break
        snippet = text[:remaining]
        out_parts.append(f"[Attachment: {filename or 'file'}]\n{snippet}")
        total += len(snippet)
        if total >= max_chars:
            break
    return "\n\n---\n\n".join(out_parts)


def _list_attachments_from_msg(msg):
    """Return a list of attachment metadata from an email message.

    Indexes follow ``src.email_mime.attachment_parts``, the contract the
    download routes and the frontend address attachments by."""
    return _mime_list_attachments(msg)


def _is_likely_signature_image_attachment(att: dict) -> bool:
    """Match the reader's inline signature/logo image filter."""
    filename = str((att or {}).get("filename") or "").lower()
    if not re.search(r"\.(png|jpe?g|gif|bmp|svg|webp)$", filename):
        return False
    size = int((att or {}).get("size") or 0)
    if re.search(r"^image\d{3,}\.(png|jpe?g|gif)$", filename):
        return True
    if re.search(r"^(signature|logo|sig|footer|banner)[-_\d]*\.(png|jpe?g|gif|svg)$", filename):
        return True
    return 0 < size < _INLINE_IMAGE_MAX_BYTES


def _has_visible_attachments(msg) -> bool:
    """Return True only for attachments the reader will render as chips."""
    return any(
        not _is_likely_signature_image_attachment(att)
        for att in _list_attachments_from_msg(msg)
    )


def _extract_attachment_to_disk(msg, index, target_dir):
    """Extract a specific attachment to disk and return the file path."""
    parts = _mime_attachment_parts(msg)
    if not isinstance(index, int) or index < 0 or index >= len(parts):
        return None
    part = parts[index]
    safe_name = _mime_safe_attachment_name(_mime_attachment_filename(part, index))
    payload = _mime_attachment_payload(part)
    if payload is None:
        return None
    return _write_attachment(target_dir, safe_name, payload)


def _extract_html(msg):
    """Extract raw HTML body from an email message, if present."""
    return _mime_extract_html(msg)


def _extract_text(msg):
    return _mime_extract_text(msg)


def _fetch_sender_thread_context(sender_addr: str,
                                 exclude_uid: str = "",
                                 exclude_folder: str = "INBOX",
                                 limit: int = _CONTEXT_EMAIL_LIMIT,
                                 max_chars_per_email: int = _CONTEXT_MAX_CHARS_PER_EMAIL,
                                 max_attachment_chars: int = _CONTEXT_MAX_ATTACHMENT_CHARS,
                                 account_id: str | None = None,
                                 owner: str = "",
                                 thread_members: list[tuple[str, str]] | None = None) -> str:
    """Pull the last N emails from `sender_addr` (across common folders),
    extract their body snippets + attachment text, and return one formatted
    block for inclusion in an untrusted reference-data message.

    Returns empty string if nothing useful was found. Never raises.

    Used by the AI reply path so a follow-up like "regarding question 3 of the
    document you sent" can actually quote that document instead of pretending.

    ``thread_members`` are (folder, IMAP UID) pairs of the conversation from
    the thread index, newest first. They are read first, so the user's own
    replies in Sent are included; the sender history fills what is left.
    """
    sender_addr = (sender_addr or "").strip().lower()
    if not sender_addr and not thread_members:
        return ""

    blocks: list[str] = []
    seen_uids: set[tuple[str, str]] = set()  # (folder, uid)
    seen_mids: set[str] = set()
    if exclude_uid:
        seen_uids.add((exclude_folder or "INBOX", str(exclude_uid)))

    def _add_block(folder: str, uid: str, raw_bytes: bytes) -> None:
        try:
            msg = email_mod.message_from_bytes(raw_bytes)
            mid = (msg.get("Message-ID") or "").strip()
            if mid and mid in seen_mids:
                return
            subj = _decode_header(msg.get("Subject", "(no subject)"))
            date_hdr = msg.get("Date", "")
            body_text = (_extract_text(msg) or "").strip()
            body_text = re.sub(r"\n{3,}", "\n\n", body_text)
            if len(body_text) > max_chars_per_email:
                body_text = body_text[:max_chars_per_email].rstrip() + "…"
            atts_text = _extract_attachment_text(msg, max_chars=max_attachment_chars)
        except Exception as e:
            logger.debug(f"sender-thread-context parse fail uid={uid}: {e}")
            return
        if not body_text and not atts_text:
            return
        if mid:
            seen_mids.add(mid)
        lines = [f"— {folder} · {date_hdr} · Subject: {subj}"]
        if body_text:
            lines.append(body_text)
        if atts_text:
            lines.append(atts_text)
        blocks.append("\n".join(lines))

    conn = None
    try:
        conn = _imap_session(account_id, owner=owner)
        selected = None
        for folder, uid in thread_members or []:
            if len(blocks) >= limit:
                break
            uid = str(uid)
            if (folder, uid) in seen_uids:
                continue
            seen_uids.add((folder, uid))
            try:
                if folder != selected:
                    if conn.try_select(folder, readonly=True) is None:
                        selected = None
                        continue
                    selected = folder
                raw_bytes = conn.fetch_message(uid)
            except Exception as e:
                logger.debug(f"thread-context fetch fail {folder} uid={uid}: {e}")
                continue
            if raw_bytes:
                _add_block(folder, uid, raw_bytes)
        for folder in (["INBOX", "Sent", "Archive", "Drafts"] if sender_addr else []):
            if len(blocks) >= limit:
                break
            try:
                if conn.try_select(folder, readonly=True) is None:
                    continue
            except Exception:
                continue
            try:
                uids = conn.try_search(["FROM", sender_addr])
                if not uids:
                    continue
                # Most recent first.
                uids = list(reversed(uids))
            except Exception:
                continue

            for raw_uid in uids:
                if len(blocks) >= limit:
                    break
                uid = str(raw_uid)
                key = (folder, uid)
                if key in seen_uids:
                    continue
                seen_uids.add(key)

                try:
                    raw_bytes = conn.fetch_message(raw_uid)
                    if not raw_bytes:
                        continue
                except Exception as e:
                    logger.debug(f"sender-thread-context fetch fail uid={uid}: {e}")
                    continue
                _add_block(folder, uid, raw_bytes)
    except Exception as e:
        logger.warning(f"sender-thread-context: imap failed: {e}")
    finally:
        if conn:
            try: conn.logout()
            except Exception: pass

    if not blocks:
        return ""
    return "\n\n=====\n\n".join(blocks)


def _pre_retrieve_context(
    body: str,
    sender: str,
    account_id: str | None = None,
    owner: str = "",
    context_tokens: int = 0,
) -> tuple:
    """Extract key terms from an incoming email and search past emails + contacts.

    Returns (context_snippets, terms_list). Best-effort; never raises.

    Sec note: this is called from the auto-reply path. An attacker who can
    craft an inbound email's content to contain Capitalized words matching
    private context (legal/medical names, project codenames) can coerce the
    LLM reply to quote that context back in the auto-reply. To narrow the
    blast radius:
      - require terms ≥ 5 chars (was 4),
      - require multiword for an unknown sender,
      - cap to 3 terms (was 4),
      - skip entirely for senders with no prior contact / no past mail.
    """
    STOPWORDS = {"dear", "hello", "hi", "hey", "thanks", "thank", "regards",
                 "best", "kind", "sincerely", "cheers", "the", "this", "that",
                 "from", "subject", "re", "fwd", "yours", "my", "our", "your"}
    context_snippets = []
    terms_list = []
    try:
        # ── Known-sender check: only retrieve context for senders we already
        # have a relationship with. New / cold senders get an empty context.
        sender_addr = email.utils.parseaddr(sender or "")[1].lower()
        # The CardDAV address book is global admin data backed by a single
        # Radicale instance, so only fold it into reply context for an admin /
        # single-user owner. Non-admin owners still get their own (owner-scoped)
        # IMAP history below, just not the shared contacts.
        try:
            from src.tool_security import owner_is_admin_or_single_user
            contacts_allowed = owner_is_admin_or_single_user(owner or None)
        except Exception:
            contacts_allowed = not bool(owner)
        is_known = False
        if contacts_allowed:
            try:
                from routes.contacts_routes import _fetch_contacts
                for c in _fetch_contacts() or []:
                    # Contacts are normalized to plural `emails` lists, but
                    # keep the legacy singular key fallback for older data.
                    contact_emails = []
                    raw_emails = c.get("emails")
                    if isinstance(raw_emails, list):
                        contact_emails.extend(str(e or "") for e in raw_emails)
                    legacy_email = c.get("email")
                    if legacy_email:
                        contact_emails.append(str(legacy_email))
                    if any((addr or "").strip().lower() == sender_addr for addr in contact_emails):
                        is_known = True
                        break
            except Exception:
                pass
        if not is_known and sender_addr:
            _ck = None
            try:
                _ck = _imap_session(account_id, owner=owner)
                _ck.select("INBOX", readonly=True)
                if _ck.try_search(["FROM", sender_addr]):
                    is_known = True
            except Exception:
                pass
            finally:
                if _ck:
                    try: _ck.logout()
                    except Exception: pass
        if not is_known:
            logger.info(f"Pre-retrieval skipped — unknown sender {sender_addr}")
            return [], []

        seen = set()
        multiword = []
        singleword = []
        for m in re.finditer(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b", body or ""):
            term = m.group(1).strip()
            key = term.lower()
            if key in seen:
                continue
            first = term.split()[0].lower()
            if first in STOPWORDS:
                continue
            if len(term) < _MIN_CONTEXT_TERM_CHARS:
                continue
            seen.add(key)
            (multiword if " " in term else singleword).append(term)
        sender_name_clean = _decode_header(sender or "").split("<")[0].strip().lower()
        # Multiword terms are far less likely to collide with unrelated context
        # than single capitalized words. Prefer them; only fall back to
        # singletons when we don't have enough multiwords.
        ranked = [t for t in (multiword + singleword) if t.lower() != sender_name_clean]
        terms_list = ranked[:3]
        logger.info(f"Pre-retrieval terms={terms_list}")

        if not terms_list:
            return context_snippets, terms_list

        ctx_conn = None
        try:
            ctx_conn = _imap_session(account_id, owner=owner)
            for folder in ["INBOX", "Sent", "Archive", "Drafts"]:
                try:
                    if ctx_conn.try_select(folder, readonly=True) is None:
                        continue
                except Exception:
                    continue
                for term in terms_list:
                    try:
                        safe_term = term.replace('"', '').replace('\\', '')
                        # A non-ASCII term goes as a UTF-8 literal after
                        # CHARSET (src/email_imap_search.py).
                        all_hits = ctx_conn.search_terms(
                            [safe_term], keys=["TEXT"],
                            ascii_criteria=lambda ts: f'TEXT "{ts[0]}"',
                        )
                        if not all_hits:
                            continue
                        hit_uids = all_hits[-2:]
                        logger.info(f"  [{folder}] term={term!r} hits={len(all_hits)}")
                        for huid in hit_uids:
                            try:
                                raw = ctx_conn.fetch_message(huid)
                                if not raw:
                                    continue
                                hmsg = email_mod.message_from_bytes(raw)
                                hsubj = _decode_header(hmsg.get("Subject", ""))
                                hfrom = _decode_header(hmsg.get("From", ""))
                                hdate = hmsg.get("Date", "")
                                hbody = _extract_text(hmsg)[:email_input_chars(
                                    _CONTEXT_SNIPPET_MAX_CHARS, context_tokens,
                                )]
                                context_snippets.append(
                                    f"[{folder} match for \"{term}\"]\nFrom: {hfrom}\nDate: {hdate}\nSubject: {hsubj}\n{hbody}"
                                )
                            except Exception:
                                continue
                    except Exception as _e:
                        logger.warning(f"  search {folder} {term!r} failed: {_e}")
                        continue
        except Exception as _e:
            logger.warning(f"IMAP context search failed: {_e}")
        finally:
            if ctx_conn:
                try: ctx_conn.logout()
                except Exception: pass

        try:
            from routes.contacts_routes import _fetch_contacts
            all_contacts = _fetch_contacts() if contacts_allowed else []
            for term in terms_list:
                t_lower = term.lower()
                matches = [c for c in all_contacts
                           if t_lower in (c.get("name") or "").lower()
                           or any(t_lower in (e or "").lower() for e in (c.get("emails") or []))]
                for c in matches[:2]:
                    parts = [f"Name: {c.get('name','')}"]
                    if c.get("emails"):
                        parts.append(f"Email: {', '.join(c['emails'])}")
                    if c.get("phones"):
                        parts.append(f"Phone: {', '.join(c['phones'])}")
                    context_snippets.append(f"[Contact match for \"{term}\"] " + ", ".join(parts))
        except Exception:
            pass
    except Exception as e:
        logger.warning(f"Pre-retrieval failed: {e}")
    logger.info(f"Pre-retrieval snippets={len(context_snippets)}")
    return context_snippets, terms_list


# ── Request models ──

class SendEmailRequest(BaseModel):
    to: str
    cc: Optional[str] = None
    bcc: Optional[str] = None
    subject: str
    body: str
    # WYSIWYG compose sends the rendered HTML here; the server sanitizes it and
    # uses it for the text/html part (body stays the plain-text fallback). When
    # absent, the server renders markdown from `body` instead.
    body_html: Optional[str] = None
    in_reply_to: Optional[str] = None
    references: Optional[str] = None
    # List of uploaded attachment tokens (filenames in COMPOSE_UPLOADS_DIR)
    attachments: Optional[List[str]] = None
    # Which account to send from. None = default account.
    account_id: Optional[str] = None
    # Source message for replies. When present, /send marks this exact message
    # answered after successful delivery so it leaves undone/reply-soon views.
    source_uid: Optional[str] = None
    source_folder: Optional[str] = None
    # Exact IMAP draft to remove after successful delivery.
    draft_uid: Optional[str] = None
    draft_folder: Optional[str] = None
    # Internal marker for Odysseus-generated mail (e.g. reminder, scheduled).
    odysseus_kind: Optional[str] = None
    # If true, /send waits for SMTP + Sent append and returns the sent UID.
    wait_for_delivery: bool = False


class ExtractStyleRequest(BaseModel):
    sample_count: Optional[int] = _STYLE_SAMPLE_COUNT
