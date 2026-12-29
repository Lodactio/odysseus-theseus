"""Research background task routes — /api/research/*."""

import asyncio
import json
import logging
import os
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field
from core.account_operations import AccountBusy, account_lifecycle
from core.middleware import INTERNAL_TOOL_USER
from src.endpoint_resolver import resolve_endpoint
from src.auth_helpers import _auth_disabled, get_current_user
from src.owner_identity import REQUEST_SENTINEL_OWNERS
from src.constants import DEEP_RESEARCH_DIR
from src.research_handler import (
    MAX_RUN_TIMEOUT_SECONDS,
    RESEARCH_STATUS_DONE,
    RESEARCH_STATUS_ERROR,
    RESEARCH_STATUS_RUNNING,
)
from src import shutdown as _shutdown
from src.execution.caller import CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.research_jobs import (
    DELIVER_SUMMARY, RESEARCH_ACCOUNT_ID, RESEARCH_OWNER_CREATED_HEADER,
    _valid_account_id, admitted_research_account_id, finished_research_ids_for_account,
    research_identity_matches,
    research_start_account, research_subject_has_jobs, research_subject_has_report_artifact,
)
from src.deep_research import (
    DEFAULT_MIN_ROUNDS,
    MAX_EXTRACTION_CONCURRENCY,
    MAX_STAGE_TIMEOUT_SECONDS,
    MIN_STAGE_TIMEOUT_SECONDS,
)

_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9-]{1,128}$")


_DEFAULT_LIST_LIMIT = 50
# Research request bounds. 0 rounds means auto, capped at the maximum;
# research launched from a chat defaults to 2 rounds.
_MAX_RESEARCH_ROUNDS = 20
_CHAT_ORIGIN_DEFAULT_ROUNDS = 2
_MIN_MAX_TIME_SECONDS = 60
# The research time may go as high as the run timeout setting allows.
_MAX_MAX_TIME_SECONDS = MAX_RUN_TIMEOUT_SECONDS
_POLL_DELAY_SECONDS = 1.5
_MAX_TITLE_QUERY_CHARS = 60
_MAX_REPEAT_KEY_CHARS = 200


def _validate_session_id(session_id: str) -> str:
    if not _SESSION_ID_RE.fullmatch(session_id):
        raise HTTPException(400, "Invalid session ID format")
    return session_id


def _research_storage_root() -> Path:
    return Path(DEEP_RESEARCH_DIR).resolve()


def _find_research_path(session_id: str) -> Path | None:
    """Find a persisted research file without deriving its path from input."""
    expected_name = f"{_validate_session_id(session_id)}.json"
    root = _research_storage_root()
    for stored_path in root.glob("*.json"):
        if stored_path.name != expected_name:
            continue
        resolved = stored_path.resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            return None
        if not resolved.is_file():
            return None
        return resolved
    return None


def _require_research_path(session_id: str) -> Path:
    path = _find_research_path(session_id)
    if path is None:
        raise HTTPException(404, "Research not found")
    return path


def _stored_report_account(path: Path) -> str | None:
    """The report's server-written account UUID, or None when it cannot delete."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or RESEARCH_ACCOUNT_ID not in data:
        return None
    stored = data[RESEARCH_ACCOUNT_ID]
    if not _valid_account_id(stored):
        return None
    return stored


def _internal_owner_generation(request: Request):
    """Generation carried by a trusted internal tool call. Not a request body field."""
    import secrets
    from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN

    supplied = request.headers.get(INTERNAL_TOOL_HEADER)
    if not supplied or not secrets.compare_digest(str(supplied), str(INTERNAL_TOOL_TOKEN)):
        return None
    raw = (request.headers.get(RESEARCH_OWNER_CREATED_HEADER) or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


def _research_identity_visible(data: object, account_id: str) -> bool:
    """Match report or in-memory job identity without a username fallback."""
    if not isinstance(data, dict):
        return False
    if RESEARCH_ACCOUNT_ID in data:
        stored_id = data[RESEARCH_ACCOUNT_ID]
        if not _valid_account_id(stored_id):
            return False
    else:
        stored_id = None
    return research_identity_matches(data.get("owner"), stored_id, account_id)


def _find_owned_research_path(session_id: str, account_id: str) -> Path | None:
    path = _find_research_path(session_id)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not _research_identity_visible(data, account_id):
        return None
    return path


logger = logging.getLogger(__name__)

# Model-name substrings that are NOT chat/generation models — research must
# never pick these as its model. An OpenAI-style endpoint often lists
# `text-embedding-ada-002` etc. first in its model list, which is why research
# was failing with "Cannot reach model 'text-embedding-ada-002'".
_NON_CHAT_MODEL = (
    "text-embedding", "embedding", "tts-", "whisper", "dall-e",
    "moderation", "rerank", "reranker", "clip", "stable-diffusion",
)

_RESEARCH_IMAGE_BLOCKLIST = {
    "cdn.shopify.com/s/files/1/0179/4388/7926/files/icon.png",
}


def _is_research_icon_or_logo_url(url: str) -> bool:
    path = url.lower().split("?")[0]
    return any(token in path for token in (
        "/logo", "logo_", "-logo", "favicon", "apple-touch-icon",
        "sprite", "icon-", "_icon", "/icons/", "badge",
    ))


def _research_thumbnail(data: dict) -> str:
    """Pick the same first visible image the visual report uses as hero."""
    hidden = set(data.get("hidden_images") or [])
    seen = set()

    def usable(image: str) -> bool:
        image = str(image or "").strip()
        if not image or image in seen or image in hidden:
            return False
        if not image.startswith("https://"):
            return False
        if image.endswith((".svg", ".ico", ".gif")):
            return False
        if any(blocked in image for blocked in _RESEARCH_IMAGE_BLOCKLIST):
            return False
        if _is_research_icon_or_logo_url(image):
            return False
        return True

    for source in data.get("sources") or []:
        if not isinstance(source, dict):
            continue
        image = str(source.get("image") or source.get("og_image") or "").strip()
        if usable(image):
            seen.add(image)
            return image
    for finding in data.get("raw_findings") or data.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        image = str(finding.get("image") or finding.get("og_image") or "").strip()
        if usable(image):
            seen.add(image)
            return image
    return ""


def _first_chat_model(models) -> str:
    """First model that isn't an embedding/tts/etc. — falls back to models[0]."""
    for m in (models or []):
        if not any(p in str(m).lower() for p in _NON_CHAT_MODEL):
            return m
    return (models[0] if models else "")


def _resolve_research_endpoint(sess, owner: Optional[str] = None) -> tuple:
    """Return (endpoint_url, model, headers) for Deep Research, checking admin overrides."""
    owner = owner or getattr(sess, "owner", None) or None
    url, model, headers = resolve_endpoint(
        "research",
        fallback_url=sess.endpoint_url,
        fallback_model=sess.model,
        fallback_headers=sess.headers,
        owner=owner,
    )
    return url, model, headers


def _owned_enabled_endpoint(db, owner, endpoint_id=None):
    """An enabled ModelEndpoint VISIBLE to `owner` (their own rows + legacy
    null-owner "shared" rows), optionally narrowed to a specific endpoint_id;
    None if nothing visible matches.

    Owner-scoped on purpose. ModelEndpoint is per-user (core/database.py: non-null
    owner = private, "the model picker only shows the endpoint to that user") and
    holds a decrypted `api_key`. /api/research/start feeds the resolved row's
    api_key + base_url into research_handler.start_research(llm_endpoint=,
    llm_headers=), so an UNSCOPED lookup — by the caller-supplied endpoint_id, or
    via the bare first-enabled fallback — would let a research-privileged user
    spend ANOTHER user's API key/quota and reach whatever internal base_url they
    configured. Mirrors webhook_routes._first_enabled_endpoint and
    session_routes._owned_endpoint. A null/empty owner is a no-op (single-user /
    legacy mode).
    """
    from src.database import ModelEndpoint
    from src.auth_helpers import owner_filter
    q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)  # noqa: E712
    if endpoint_id:
        q = q.filter(ModelEndpoint.id == endpoint_id)
    return owner_filter(q, ModelEndpoint, owner).first()


def _resolve_endpoint_runtime(ep, owner=None, model: Optional[str] = None):
    """Resolve a ModelEndpoint row into (chat_url, model, headers).

    Mirrors endpoint_resolver.resolve_endpoint's provider-auth handling for
    panel-selected research endpoints. ChatGPT Subscription endpoints keep
    OAuth tokens in ProviderAuthSession, so ep.api_key is intentionally empty.
    """
    from src.endpoint_resolver import (
        _endpoint_enabled_models,
        build_chat_url,
        build_headers,
        resolve_endpoint_runtime as resolve_model_endpoint_runtime,
    )

    try:
        base, api_key = resolve_model_endpoint_runtime(ep, owner=owner)
    except Exception as e:
        logger.warning("Could not resolve endpoint credentials for research: %s", e)
        return None

    ep_model = (model or "").strip()
    if not ep_model:
        try:
            models = _endpoint_enabled_models(ep)
            if models:
                ep_model = _first_chat_model(models)
        except Exception:
            pass
    if not ep_model:
        return None
    return build_chat_url(base), ep_model, build_headers(api_key, base)


def setup_research_routes(research_handler, session_manager=None) -> APIRouter:
    router = APIRouter(tags=["research"])

    def _require_user(request: Request) -> str:
        """All research endpoints require an interactive authenticated user
        (or explicit AUTH_ENABLED=false local mode). Delegated API tokens
        are rejected with HTTP 403 because research has no API-token scope."""
        from src.auth_helpers import is_delegated_credential
        if is_delegated_credential(request):
            raise HTTPException(403, "API tokens cannot access research routes")
        user = get_current_user(request)
        if not user:
            if _auth_disabled():
                return ""
            raise HTTPException(401, "Not authenticated")
        return user

    def _account_id_for_request(user, generation):
        if _auth_disabled():
            return ""
        return admitted_research_account_id(user, generation)

    def _guarded_research(user, generation, operation):
        """Run a research read or mutation for the current account generation."""
        try:
            with account_lifecycle(user, generation):
                account_id = _account_id_for_request(user, generation)
                if account_id is None:
                    raise HTTPException(404, "No research found for this session")
                return operation(account_id)
        except AccountBusy as exc:
            raise HTTPException(404, "No research found for this session") from exc

    def _owns_in_memory(session_id: str, account_id: str) -> bool:
        """Check the UUID-bound active job, then its persisted report."""
        entry = research_handler._active_tasks.get(session_id)
        if entry is not None:
            return _research_identity_visible(entry, account_id)
        # Task no longer in memory — check the persisted JSON.
        try:
            return _find_owned_research_path(session_id, account_id) is not None
        except HTTPException:
            return False

    def _guarded_read(user, generation, operation):
        try:
            with account_lifecycle(user, generation):
                return operation()
        except AccountBusy as exc:
            raise HTTPException(404, "No research found for this session") from exc

    def _require_owned_or_active_research_path(session_id: str, account_id: str) -> Path | None:
        """Validate ownership once and return the completed on-disk path.

        Active running research has no completed disk path yet. Completed
        tasks can remain in _active_tasks after persistence, so prefer their
        owned disk path when available. Completed disk lookups still reuse the
        path after the ownership gate.
        """
        entry = research_handler._active_tasks.get(session_id)
        if entry is not None:
            if not _research_identity_visible(entry, account_id):
                raise HTTPException(404, "No research found for this session")
            if entry.get("status") != RESEARCH_STATUS_RUNNING:
                path = _find_owned_research_path(session_id, account_id)
                if path is not None:
                    return path
            return None

        path = _find_owned_research_path(session_id, account_id)
        if path is None:
            raise HTTPException(404, "No research found for this session")
        return path

    @router.get("/api/research/active")
    async def research_active(request: Request):
        """List all currently active (running) research tasks."""
        user = _require_user(request)
        generation = getattr(request.state, "owner_created", None)

        def read_active(account_id):
            active = []
            for sid, entry in list(research_handler._active_tasks.items()):
                if not _research_identity_visible(entry, account_id):
                    continue
                if entry.get("status") == RESEARCH_STATUS_RUNNING:
                    active.append({
                        "session_id": sid,
                        "query": entry.get("query", ""),
                        "status": RESEARCH_STATUS_RUNNING,
                        "progress": entry.get("progress", {}),
                        "source_state": research_handler.get_source_state(sid),
                        "source_coverage": research_handler.get_source_coverage(sid),
                        "navigation_trace": research_handler.get_navigation_trace(sid),
                        "action_trace": research_handler.get_action_trace(sid),
                        "started_at": entry.get("started_at", 0),
                        "category": research_handler.get_category(sid),
                        "mode": research_handler.get_mode(sid),
                    })
            return {"active": active}

        return await asyncio.to_thread(_guarded_research, user, generation, read_active)

    @router.get("/api/research/status/{session_id}")
    async def research_status(session_id: str, request: Request):
        user = _require_user(request)
        _validate_session_id(session_id)
        generation = getattr(request.state, "owner_created", None)
        # No in-flight or persisted research for this session is a normal state
        # (most sessions have none), not an error. Return HTTP 200 with an
        # explicit empty status so loading a session does not log a spurious
        # 404; every client treats a non-"running" status as idle anyway.
        # Research owned by ANOTHER user answers identically, so the response
        # does not reveal whether that research exists.

        def read_status(account_id):
            if not _owns_in_memory(session_id, account_id):
                return {"status": "none"}
            status = research_handler.get_status(session_id)
            if status is None:
                return {"status": "none"}
            try:
                source_state = research_handler.get_source_state(session_id)
                if isinstance(source_state, str) and source_state:
                    status["source_state"] = source_state
                source_coverage = research_handler.get_source_coverage(session_id)
                if isinstance(source_coverage, dict) and source_coverage:
                    status["source_coverage"] = source_coverage
            except Exception:
                pass
            try:
                navigation_trace = research_handler.get_navigation_trace(session_id)
                if isinstance(navigation_trace, list) and navigation_trace:
                    status["navigation_trace"] = navigation_trace
                action_trace = research_handler.get_action_trace(session_id)
                if isinstance(action_trace, list) and action_trace:
                    status["action_trace"] = action_trace
            except Exception:
                pass
            return status

        return await asyncio.to_thread(_guarded_research, user, generation, read_status)

    @router.post("/api/research/cancel/{session_id}")
    async def research_cancel(session_id: str, request: Request):
        user = _require_user(request)
        _validate_session_id(session_id)
        generation = getattr(request.state, "owner_created", None)

        def cancel(account_id):
            if not _owns_in_memory(session_id, account_id):
                raise HTTPException(404, "No research found for this session")
            return {"cancelled": research_handler.cancel_research(session_id)}

        return await asyncio.to_thread(_guarded_research, user, generation, cancel)

    @router.post("/api/research/result/{session_id}")
    async def research_result(session_id: str, request: Request):
        user = _require_user(request)
        _validate_session_id(session_id)
        generation = getattr(request.state, "owner_created", None)

        def read_result(account_id):
            if not _owns_in_memory(session_id, account_id):
                raise HTTPException(404, "No research result available")
            result = research_handler.get_result(session_id)
            if result is None:
                raise HTTPException(404, "No research result available")
            response = {
                "result": result,
                "sources": research_handler.get_sources(session_id) or [],
                "raw_findings": research_handler.get_raw_findings(session_id) or [],
                "analyzed_urls": research_handler.get_analyzed_urls(session_id) or [],
                "source_state": research_handler.get_source_state(session_id),
                "source_coverage": research_handler.get_source_coverage(session_id),
                "navigation_trace": research_handler.get_navigation_trace(session_id),
                "action_trace": research_handler.get_action_trace(session_id),
                "unavailable_sources": research_handler.get_unavailable_sources(session_id),
                "category": research_handler.get_category(session_id),
                "mode": research_handler.get_mode(session_id),
            }
            research_handler.clear_result(session_id)
            return response

        return await asyncio.to_thread(_guarded_research, user, generation, read_result)

    def _assert_owns_research(session_id: str, account_id: str) -> None:
        """404-not-403 ownership gate for a research session's on-disk JSON.
        Use BEFORE returning any data or mutating the file."""
        path = _require_research_path(session_id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            raise HTTPException(404, "Research not found")
        if not _research_identity_visible(data, account_id):
            raise HTTPException(404, "Research not found")

    @router.get("/api/research/report/{session_id}")
    async def research_report(session_id: str, request: Request):
        """Serve the visual HTML report for a completed research session."""
        user = _require_user(request)
        _validate_session_id(session_id)
        generation = getattr(request.state, "owner_created", None)

        def read_report(account_id):
            _assert_owns_research(session_id, account_id)
            logger.info(f"Visual report requested for session {session_id}")
            try:
                html_content = research_handler.get_report_html(session_id)
            except Exception as e:
                logger.error(f"Visual report generation error: {e}", exc_info=True)
                raise HTTPException(500, f"Report generation failed: {e}")
            if html_content is None:
                logger.warning(f"No report data found for session {session_id}")
                raise HTTPException(404, "No visual report available for this session")
            return HTMLResponse(content=html_content)

        return await asyncio.to_thread(_guarded_research, user, generation, read_report)

    class HideImageRequest(BaseModel):
        url: str

    @router.post("/api/research/{session_id}/hide-image")
    async def research_hide_image(session_id: str, body: HideImageRequest, request: Request):
        """Mark an image URL as hidden for this research's visual report.
        Persisted to the research JSON so subsequent /report renders skip it."""
        user = _require_user(request)
        _validate_session_id(session_id)
        generation = getattr(request.state, "owner_created", None)

        def hide(account_id):
            _assert_owns_research(session_id, account_id)
            if not research_handler.hide_image(session_id, body.url):
                raise HTTPException(404, "Research not found")
            return {"ok": True}

        return await asyncio.to_thread(_guarded_research, user, generation, hide)

    @router.post("/api/research/{session_id}/unhide-images")
    async def research_unhide_images(session_id: str, request: Request):
        """Clear the hidden-images list for a research session."""
        user = _require_user(request)
        _validate_session_id(session_id)
        generation = getattr(request.state, "owner_created", None)

        def unhide(account_id):
            _assert_owns_research(session_id, account_id)
            if not research_handler.unhide_all_images(session_id):
                raise HTTPException(404, "Research not found")
            return {"ok": True}

        return await asyncio.to_thread(_guarded_research, user, generation, unhide)

    @router.get("/api/research/library")
    async def research_library(
        request: Request,
        search: Optional[str] = Query(None),
        sort: str = Query("recent"),
        limit: int = Query(_DEFAULT_LIST_LIMIT),
        archived: bool = Query(False),
    ):
        user = _require_user(request)
        """List all completed research for the Library panel."""
        generation = getattr(request.state, "owner_created", None)

        def list_reports(account_id):
            data_dir = Path(DEEP_RESEARCH_DIR)
            items = []
            for p in data_dir.glob("*.json"):
                try:
                    d = json.loads(p.read_text(encoding="utf-8"))
                    if not _research_identity_visible(d, account_id):
                        continue
                    if bool(d.get("archived")) != archived:
                        continue
                    query = d.get("query", "")
                    if search and search.lower() not in query.lower():
                        continue
                    sources = d.get("sources", [])
                    items.append({
                        "id": p.stem,
                        "query": query,
                        "category": d.get("category") or "",
                        "mode": d.get("mode") or "research",
                        "source_count": len(sources),
                        "status": d.get("status", RESEARCH_STATUS_DONE),
                        "duration": d.get("stats", {}).get("Duration", ""),
                        "rounds": d.get("stats", {}).get("Rounds", ""),
                        "started_at": d.get("started_at", 0),
                        "completed_at": d.get("completed_at", 0),
                        "archived": bool(d.get("archived")),
                        "thumbnail": _research_thumbnail(d),
                    })
                except Exception:
                    continue

            if sort == "recent":
                items.sort(key=lambda x: x["completed_at"] or 0, reverse=True)
            elif sort == "oldest":
                items.sort(key=lambda x: x["completed_at"] or 0)
            elif sort == "most-messages":
                items.sort(key=lambda x: x["source_count"], reverse=True)
            elif sort == "alpha":
                items.sort(key=lambda x: x["query"].lower())
            return {"research": items[:limit], "total": len(items)}

        return await asyncio.to_thread(_guarded_research, user, generation, list_reports)

    @router.get("/api/research/detail/{session_id}")
    async def research_detail(session_id: str, request: Request):
        """Return the full JSON for a single research result — sources,
        summary, stats — used by the Library preview panel."""
        user = _require_user(request)
        _validate_session_id(session_id)
        generation = getattr(request.state, "owner_created", None)

        def read_detail(account_id):
            path = _require_research_path(session_id)
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as e:
                raise HTTPException(500, f"Failed to read research: {e}")
            if not _research_identity_visible(data, account_id):
                raise HTTPException(404, "Research not found")
            return data

        return await asyncio.to_thread(_guarded_research, user, generation, read_detail)

    @router.post("/api/research/{session_id}/archive")
    async def research_archive(session_id: str, request: Request, archived: bool = Query(True)):
        """Soft-archive / restore a research report (sets `archived` in its JSON)."""
        user = _require_user(request)
        _validate_session_id(session_id)
        generation = getattr(request.state, "owner_created", None)

        def update_archive(account_id):
            path = _require_research_path(session_id)
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not _research_identity_visible(data, account_id):
                    raise HTTPException(404, "Research not found")
                data["archived"] = bool(archived)
                path.write_text(json.dumps(data), encoding="utf-8")
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(500, f"Failed to update research: {e}")
            return {"ok": True, "id": session_id, "archived": bool(archived)}

        return await asyncio.to_thread(_guarded_research, user, generation, update_archive)

    @router.delete("/api/research/{session_id}")
    async def research_delete(session_id: str, request: Request):
        """Delete a research result whose stored account UUID is the caller's.

        The report is atomically detached from its live path under the account
        lifecycle guard after the named-job transaction commits. Physical
        cleanup of that unique tombstone happens after releasing the guard, so
        it cannot unlink a replacement report at the original path.
        """
        from src.job_store import JobStore

        user = _require_user(request)
        _validate_session_id(session_id)
        generation = getattr(request.state, "owner_created", None)
        json_path = _find_research_path(session_id)
        if json_path is None:
            return {"deleted": False}

        def _detach_report():
            with account_lifecycle(user, generation):
                account_id = admitted_research_account_id(user, generation)
                live_path = _find_research_path(session_id)
                if live_path is None:
                    return ("missing", None)
                if account_id is None or _stored_report_account(live_path) != account_id:
                    return ("deny", None)
                job_ids = finished_research_ids_for_account(session_id, account_id)
                if job_ids is None:
                    return ("keep", None)
                if job_ids:
                    JobStore().delete_named_finished_research(job_ids, account_id)
                if (
                    research_subject_has_jobs(session_id)
                    or research_subject_has_report_artifact(session_id, live_path.name)
                    or _stored_report_account(live_path) != account_id
                ):
                    return ("keep", None)

                tombstone = None
                for _attempt in range(8):
                    candidate = live_path.with_name(
                        f".{live_path.name}.{uuid.uuid4().hex}.tombstone"
                    )
                    try:
                        descriptor = os.open(
                            candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600,
                        )
                    except FileExistsError:
                        continue
                    except OSError:
                        return ("rename-failed", None)
                    try:
                        os.close(descriptor)
                    except OSError:
                        return ("rename-failed", candidate)
                    tombstone = candidate
                    break
                if tombstone is None:
                    return ("rename-failed", None)
                try:
                    os.replace(live_path, tombstone)
                except OSError:
                    return ("rename-failed", tombstone)
                return ("detached", tombstone)

        try:
            decision, tombstone = await asyncio.to_thread(_detach_report)
        except AccountBusy as exc:
            raise HTTPException(404, "Research not found") from exc
        if decision == "deny":
            raise HTTPException(404, "Research not found")
        if decision == "rename-failed":
            if tombstone is not None:
                try:
                    tombstone.unlink()
                except OSError:
                    logger.warning(
                        "Research deletion left a tombstone reservation for %s",
                        session_id,
                    )
            return {"deleted": False}
        if decision != "detached":
            return {"deleted": False}
        try:
            tombstone.unlink()
        except OSError:
            logger.warning(
                "Research report %s was detached but tombstone cleanup failed",
                session_id,
            )
        return {"deleted": True}

    # ------------------------------------------------------------------
    # Panel endpoints — launch research without a chat session
    # ------------------------------------------------------------------

    class ResearchStartRequest(BaseModel):
        query: str
        origin_chat_id: Optional[str] = None
        # max_rounds=0 means "Auto" — let the AI decide when to stop, capped at 20.
        max_rounds: int = Field(default=0, ge=0, le=_MAX_RESEARCH_ROUNDS)
        search_provider: Optional[str] = None
        endpoint_id: Optional[str] = None
        model: Optional[str] = None
        # None derives the round budget from research_run_timeout_seconds.
        max_time: Optional[int] = Field(default=None, ge=_MIN_MAX_TIME_SECONDS, le=_MAX_MAX_TIME_SECONDS)
        extraction_timeout: Optional[int] = Field(default=None, ge=MIN_STAGE_TIMEOUT_SECONDS, le=MAX_STAGE_TIMEOUT_SECONDS)
        extraction_concurrency: Optional[int] = Field(default=None, ge=1, le=MAX_EXTRACTION_CONCURRENCY)
        category: Optional[Literal["product", "comparison", "howto", "factcheck"]] = None
        # Chosen by the client. Sending the same request again with the same key
        # returns the research that the first one started.
        repeat_key: Optional[str] = Field(default=None, min_length=1, max_length=_MAX_REPEAT_KEY_CHARS)

    @router.post("/api/research/start")
    async def research_start(body: ResearchStartRequest, request: Request):
        """Launch a research job from the dedicated panel."""
        from src.auth_helpers import require_privilege
        user = require_privilege(request, "can_use_research")
        caller_kind = CallerKind.AGENT if user == INTERNAL_TOOL_USER else CallerKind.APP
        if user == INTERNAL_TOOL_USER:
            tool_owner = (request.headers.get("X-Odysseus-Owner") or "").strip().lower()
            if tool_owner and tool_owner not in REQUEST_SENTINEL_OWNERS:
                auth_mgr = getattr(request.app.state, "auth_manager", None)
                if auth_mgr is not None and getattr(auth_mgr, "is_configured", False):
                    try:
                        privs = auth_mgr.get_privileges(tool_owner) or {}
                        if not privs.get("can_use_research", True):
                            raise HTTPException(403, f"Your account is not allowed to can use research.")
                    except HTTPException:
                        raise
                    except Exception:
                        pass
                user = tool_owner
        session_id = f"rp-{uuid.uuid4().hex[:12]}"
        if body.origin_chat_id:
            from core.database import SessionLocal, Session as DbSession
            with SessionLocal() as db:
                origin = db.get(DbSession, body.origin_chat_id)
                if origin is None or (origin.owner or '') != (user or ''):
                    raise HTTPException(404, 'Origin chat not found')
            if getattr(request.app.state, 'background_tool_jobs', None) is None:
                raise HTTPException(503, 'Background chat delivery is unavailable')

        if body.endpoint_id:
            from src.database import SessionLocal
            db = SessionLocal()
            try:
                # Owner-scoped: never resolve another user's private endpoint
                # (and its decrypted api_key / internal base_url). A scoped miss
                # reads as 404 so the endpoint's existence isn't revealed.
                ep = _owned_enabled_endpoint(db, user, body.endpoint_id)
                if not ep:
                    raise HTTPException(404, "Endpoint not found or disabled")
                resolved = _resolve_endpoint_runtime(ep, owner=user, model=body.model)
                if not resolved:
                    raise HTTPException(400, "Endpoint is not configured with a usable model.")
                ep_url, ep_model, ep_headers = resolved
            finally:
                db.close()
        else:
            ep_url, ep_model, ep_headers = resolve_endpoint("research", owner=user)
            if not ep_url:
                ep_url, ep_model, ep_headers = resolve_endpoint("utility", owner=user)
            # When neither research nor utility is configured, use the user's
            # configured DEFAULT model (default_endpoint_id/default_model) rather
            # than arbitrarily grabbing the first enabled endpoint's first model
            # (which surfaced gpt-3.5). "Default" should mean the default model.
            if not ep_url:
                ep_url, ep_model, ep_headers = resolve_endpoint("default", owner=user)
            if not ep_url:
                ep_url, ep_model, ep_headers = resolve_endpoint("chat", owner=user)
            if not ep_url:
                from src.database import SessionLocal
                db = SessionLocal()
                try:
                    # Owner-scoped first-enabled fallback: the caller's own rows
                    # + legacy null-owner shared rows only — never borrow another
                    # user's private endpoint/api_key. Same fix as the
                    # /api/v1/chat fallback (webhook_routes._first_enabled_endpoint).
                    ep = _owned_enabled_endpoint(db, user)
                    if ep:
                        resolved = _resolve_endpoint_runtime(ep, owner=user)
                        if resolved:
                            ep_url, ep_model, ep_headers = resolved
                finally:
                    db.close()
            if not ep_url:
                raise HTTPException(400, "No endpoints configured. Add one in Settings first.")
            if body.model:
                ep_model = body.model

        # Enforce per-user allowed_models / block_all_models policy on research runs.
        from src.model_policy import require_model_allowed_for_owner
        require_model_allowed_for_owner(
            user,
            ep_model,
            auth_manager=getattr(request.app.state, "auth_manager", None),
        )

        generation = getattr(request.state, "owner_created", None)
        if generation is None:
            generation = _internal_owner_generation(request)

        def _resolve_start_account():
            with account_lifecycle(user, generation):
                return research_start_account(user, generation)

        try:
            may_start, account_id = await asyncio.to_thread(_resolve_start_account)
        except AccountBusy as exc:
            raise HTTPException(404, "Research is not available for this account.") from exc
        if not may_start:
            raise HTTPException(404, "Research is not available for this account.")

        # 0 = auto research capped at 20. Auto lets the model stop after the
        # normal minimum rounds instead of max_rounds - 2.
        effective_max_rounds = body.max_rounds if body.max_rounds != 0 else _MAX_RESEARCH_ROUNDS
        effective_min_rounds = DEFAULT_MIN_ROUNDS if body.max_rounds == 0 else None
        if body.origin_chat_id and 'max_rounds' not in body.model_fields_set:
            effective_max_rounds = _CHAT_ORIGIN_DEFAULT_ROUNDS
            effective_min_rounds = None
        try:
            started = research_handler.start_research(
                session_id=session_id,
                query=body.query,
                llm_endpoint=ep_url,
                llm_model=ep_model,
                max_time=body.max_time,
                llm_headers=ep_headers,
                max_rounds=effective_max_rounds,
                min_rounds=effective_min_rounds,
                search_provider=body.search_provider or None,
                category=body.category or None,
                extraction_timeout=body.extraction_timeout,
                extraction_concurrency=body.extraction_concurrency,
                owner=user,
                chat_id=body.origin_chat_id or None,
                delivery=DELIVER_SUMMARY if body.origin_chat_id else None,
                caller_kind=caller_kind,
                repeat_key=body.repeat_key,
                account_id=account_id,
                owner_created=generation,
            )
        except ExecutionError as e:
            raise HTTPException(400 if e.code is ErrorCode.INVALID_REQUEST else 404, e.message)
        return {
            # With a repeat key this can be research that an earlier request started.
            "session_id": started["session_id"],
            "status": started["status"],
            "query": body.query,
            "category": body.category or "",
            "mode": "research",
        }

    @router.get('/api/research/chat-jobs/{chat_id}')
    async def chat_research_jobs(chat_id: str, request: Request):
        user = _require_user(request)
        generation = getattr(request.state, "owner_created", None)
        delivery = getattr(request.app.state, 'background_tool_jobs', None)
        jobs = await asyncio.to_thread(
            _guarded_read, user, generation,
            lambda: delivery.list_for_chat(chat_id, user) if delivery else [],
        )
        return {'jobs': jobs}

    @router.get("/api/research/events/{session_id}")
    async def research_events(session_id: str, request: Request, after: int = Query(default=0, ge=0)):
        """Saved progress of the newest run, for a reader that was away.

        Pass the last number seen as ``after``. The numbers go on after a restart.
        """
        user = _require_user(request)
        generation = getattr(request.state, "owner_created", None)
        _validate_session_id(session_id)
        events = await asyncio.to_thread(
            _guarded_research, user, generation,
            lambda account_id: research_handler.events_after(
                session_id, after, user, account_id,
            ),
        )
        if events is None:
            raise HTTPException(404, "No research found for this session")
        return events

    @router.get("/api/research/stream/{session_id}")
    async def research_stream(session_id: str, request: Request):
        """SSE stream of research progress events."""
        user = _require_user(request)
        generation = getattr(request.state, "owner_created", None)
        _validate_session_id(session_id)
        def read_payload():
            def read_owned(account_id):
                if not _owns_in_memory(session_id, account_id):
                    raise HTTPException(404, "No research found for this session")
                status = research_handler.get_status(session_id)
                if status is None:
                    return json.dumps({'status': 'not_found'}), ""
                st = status.get("status", "")
                progress = status.get("progress", {})
                payload = {
                    **progress,
                    'status': st,
                    'category': research_handler.get_category(session_id),
                    'mode': research_handler.get_mode(session_id),
                }
                try:
                    source_state = research_handler.get_source_state(session_id)
                    if source_state:
                        payload["source_state"] = source_state
                    source_coverage = research_handler.get_source_coverage(session_id)
                    if source_coverage:
                        payload["source_coverage"] = source_coverage
                    navigation_trace = research_handler.get_navigation_trace(session_id)
                    if navigation_trace:
                        payload["navigation_trace"] = navigation_trace
                    action_trace = research_handler.get_action_trace(session_id)
                    if action_trace:
                        payload["action_trace"] = action_trace
                except Exception:
                    pass
                final = None
                if st != RESEARCH_STATUS_RUNNING:
                    final = {'status': st, 'final': True}
                    task = research_handler._active_tasks.get(session_id, {})
                    if st == RESEARCH_STATUS_ERROR and task.get("result"):
                        final['error'] = str(task["result"])[:500]
                return json.dumps(payload), json.dumps(final) if final is not None else None
            return _guarded_research(user, generation, read_owned)

        initial = await asyncio.to_thread(read_payload)

        async def _generate():
            last_payload = None
            current = initial
            while not _shutdown.is_shutting_down():
                payload, final = current
                if payload != last_payload:
                    last_payload = payload
                    yield f"data: {payload}\n\n"
                if final is not None:
                    if final:
                        yield f"data: {final}\n\n"
                    return
                await asyncio.sleep(_POLL_DELAY_SECONDS)
                try:
                    current = await asyncio.to_thread(read_payload)
                except HTTPException:
                    return

        return StreamingResponse(
            _generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/api/research/result-peek/{session_id}")
    async def research_result_peek(session_id: str, request: Request):
        """Get research result without clearing it (for panel use)."""
        user = _require_user(request)
        _validate_session_id(session_id)
        generation = getattr(request.state, "owner_created", None)

        def read_snapshot(account_id):
            owned_disk_path = _require_owned_or_active_research_path(session_id, account_id)
            result = research_handler.get_result(session_id)
            if result is None:
                if owned_disk_path is None:
                    raise HTTPException(404, "No research result available")
                disk = json.loads(owned_disk_path.read_text(encoding="utf-8"))
                return {
                    "result": disk.get("result", ""),
                    "sources": disk.get("sources", []),
                    "raw_findings": disk.get("raw_findings", []),
                    "analyzed_urls": disk.get("analyzed_urls", []),
                    "source_state": disk.get("source_state", ""),
                    "source_coverage": disk.get("source_coverage", {}),
                    "navigation_trace": disk.get("navigation_trace", []),
                    "action_trace": disk.get("action_trace", []),
                    "category": disk.get("category") or "",
                }
            return {
                "result": result,
                "sources": research_handler.get_sources(session_id) or [],
                "raw_findings": research_handler.get_raw_findings(session_id) or [],
                "analyzed_urls": research_handler.get_analyzed_urls(session_id) or [],
                "source_state": research_handler.get_source_state(session_id),
                "source_coverage": research_handler.get_source_coverage(session_id),
                "navigation_trace": research_handler.get_navigation_trace(session_id),
                "action_trace": research_handler.get_action_trace(session_id),
                "unavailable_sources": research_handler.get_unavailable_sources(session_id),
                "category": research_handler.get_category(session_id),
                "mode": research_handler.get_mode(session_id),
            }

        return await asyncio.to_thread(_guarded_research, user, generation, read_snapshot)

    @router.post("/api/research/spinoff/{session_id}")
    async def research_spinoff(session_id: str, request: Request):
        """Create a new chat session pre-seeded with this research as context.

        Reads the persisted research result + sources for `session_id`, creates
        a fresh session (inheriting endpoint/model/headers from the source
        session if available, otherwise from the resolved chat endpoint), and
        injects a single system message containing the report and sources so
        the user can ask follow-up questions in a clean conversation.
        """
        user = _require_user(request)
        _validate_session_id(session_id)
        # SECURITY: gate on ownership before reading the persisted research —
        # otherwise any authenticated user could spin off (and thereby read)
        # another user's report by guessing its session ID. Mirrors every other
        # endpoint in this file (see result_peek above).
        generation = getattr(request.state, "owner_created", None)
        if session_manager is None:
            raise HTTPException(500, "session_manager not configured")

        def read_snapshot(account_id):
            path = _require_owned_or_active_research_path(session_id, account_id)
            result = research_handler.get_result(session_id)
            sources = research_handler.get_sources(session_id) or []
            query = ""
            ep_url, ep_model, ep_headers = "", "", {}
            try:
                src_sess = session_manager.get_session(session_id)
                ep_url = src_sess.endpoint_url or ""
                ep_model = src_sess.model or ""
                ep_headers = dict(src_sess.headers or {})
            except KeyError:
                pass
            if path is not None:
                try:
                    disk = json.loads(path.read_text(encoding="utf-8"))
                    if not result:
                        result = disk.get("result")
                    if not sources:
                        sources = disk.get("sources", []) or []
                    query = disk.get("query", "") or ""
                except Exception as e:
                    logger.warning(f"Could not read research JSON for spinoff: {e}")
            return account_id, result, sources, query, ep_url, ep_model, ep_headers

        (
            snapshot_account_id, result, sources, query,
            ep_url, ep_model, ep_headers,
        ) = await asyncio.to_thread(
            _guarded_research, user, generation, read_snapshot,
        )

        if not result:
            raise HTTPException(404, "No research result available for this session")

        def create_spinoff(account_id):
            if account_id != snapshot_account_id:
                raise HTTPException(404, "No research found for this session")

            # Endpoint configuration and credentials are protected account
            # data. Resolve them only after the second admission, while the
            # same lifecycle guard also protects the session/primer write.
            resolved_url, resolved_model = ep_url, ep_model
            resolved_headers = dict(ep_headers or {})

            def _merge(r_url, r_model, r_headers):
                nonlocal resolved_url, resolved_model, resolved_headers
                if not resolved_url and r_url:
                    resolved_url = r_url
                if not resolved_model and r_model:
                    resolved_model = r_model
                if not resolved_headers and r_headers:
                    resolved_headers = dict(r_headers)

            def _merge_endpoint(prefix):
                resolution = resolve_endpoint(prefix, owner=user)
                if resolution is not None:
                    _merge(*resolution)

            if not resolved_url or not resolved_model:
                _merge_endpoint("chat")
            if not resolved_url or not resolved_model:
                _merge_endpoint("research")
            if not resolved_url or not resolved_model:
                _merge_endpoint("utility")
            if not resolved_url or not resolved_model:
                # Last resort: this user's enabled endpoint, plus legacy shared rows.
                from src.database import SessionLocal
                db = SessionLocal()
                try:
                    ep = _owned_enabled_endpoint(db, user)
                    if ep:
                        resolved = _resolve_endpoint_runtime(ep, owner=user)
                        if resolved:
                            _merge(*resolved)
                finally:
                    db.close()

            if not resolved_url or not resolved_model:
                raise HTTPException(400, "No endpoint configured — add one in Settings first")

            new_sid = str(uuid.uuid4())
            title_query = (query or "research").strip()
            if len(title_query) > _MAX_TITLE_QUERY_CHARS:
                title_query = title_query[:57] + "…"
            new_name = f"Follow-up: {title_query}"

            new_sess = session_manager.create_session(
                session_id=new_sid,
                name=new_name,
                endpoint_url=resolved_url,
                model=resolved_model,
                rag=False,
                owner=user,
            )
            if resolved_headers:
                new_sess.headers = resolved_headers
                session_manager.save_sessions()
            try:
                from src.event_bus import fire_event
                fire_event("session_created", user)
            except Exception:
                logger.debug("session_created event dispatch failed", exc_info=True)

            # Persist the immutable snapshot in the new chat before releasing
            # the lifecycle guard so account deletion can purge the whole write.
            date_str = datetime.utcnow().strftime("%Y-%m-%d")
            primer = (
                f"[Research context — {date_str}]\n\n"
                f"The user previously ran a deep research investigation. Use the "
                f"report below as your primary knowledge base when answering "
                f"follow-up questions. If the user asks something not covered, "
                f"say so plainly rather than guessing.\n\n"
                f"=== ORIGINAL QUERY ===\n{query or '(not recorded)'}\n\n"
                f"=== REPORT ===\n{result}"
            )
            from core.models import ChatMessage
            new_sess.add_message(ChatMessage(
                role="system",
                content=primer,
                metadata={"research_spinoff_from": session_id},
            ))
            session_manager.save_sessions()
            return {
                "session_id": new_sid,
                "name": new_name,
                "source_count": len(sources),
            }

        return await asyncio.to_thread(
            _guarded_research, user, generation, create_spinoff,
        )

    return router
