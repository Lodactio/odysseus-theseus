"""HTTP/SSE routes for server-owned group chat turn orchestration."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from typing import Any, Awaitable, Callable, Literal, Optional
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.agent_runtime.authority import (
    AUTHORITY_TICKET_HEADER,
    RequestAuthority,
    is_internal_tool_request,
    issue_delegated_authority_ticket,
    request_authority_for_http,
    revoke_delegated_authority_ticket,
)
from src.agent_runs import stop as stop_agent_run
from src.auth_helpers import require_user
from core.constants import internal_api_base
from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from services.group.orchestrator import GroupParticipant, run_group_round

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT_SECONDS = 120.0
_MAX_PARTICIPANTS = 32
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_FORWARDED_TOOL_EVENTS = frozenset(("tool_start", "tool_output", "approval_required", "generated_image"))


def _validate_safe_id(value: str, field_name: str) -> str:
    text = str(value or "").strip()
    if not _SAFE_ID_RE.match(text) or ".." in text:
        raise HTTPException(400, f"Invalid {field_name}")
    return text


class GroupParticipantIn(BaseModel):
    participant_id: str
    session_id: str
    display_name: str = ""
    model: str = ""


_EVENT_QUEUE_MAXSIZE = 1024


class GroupTurnCreate(BaseModel):
    participants: list[GroupParticipantIn] = Field(default_factory=list)
    message: str
    mode: Literal["round_robin", "parallel"] = "round_robin"
    shuffle: bool = False
    turn_id: Optional[str] = None
    allow_bash: Optional[bool] = None
    allow_web_search: Optional[bool] = None
    use_web: Optional[bool] = None
    workspace: str = ""
    # Retained for JSON payload compatibility only; untrusted client claims
    # MUST NOT be used to mint or widen RequestAuthority.
    active_document: bool = False
    image_attachment: bool = False
    capabilities: list[str] = Field(default_factory=list)


def _require_owner(request: Request) -> str:
    return require_user(request)


def _internal_headers(owner: str, *, authority_ticket: str = "") -> dict[str, str]:
    headers = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}
    if owner:
        headers["X-Odysseus-Owner"] = owner
    if authority_ticket:
        headers[AUTHORITY_TICKET_HEADER] = authority_ticket
    return headers


def _extract_sse_text(payload: dict[str, Any], accumulated: str) -> str:
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        delta = (choices[0] or {}).get("delta") or {}
        text = delta.get("content")
        if text:
            return accumulated + str(text)
    if "delta" in payload and payload["delta"] is not None:
        chunk = str(payload["delta"])
        if payload.get("thinking"):
            if "<think>" not in accumulated:
                chunk = "<think>" + chunk
        elif "<think>" in accumulated and "</think>" not in accumulated:
            chunk = "</think>" + chunk
        return accumulated + chunk
    return accumulated


def _tool_event_from_sse(
    payload: dict[str, Any],
    *,
    turn_id: str,
    participant: GroupParticipant,
) -> Optional[dict[str, Any]]:
    ev_type = str(payload.get("type") or "").strip()
    if ev_type not in _FORWARDED_TOOL_EVENTS:
        return None
    ask_user = payload.get("ask_user")
    if (
        ev_type == "tool_output"
        and isinstance(ask_user, dict)
        and ask_user.get("kind") == "tool_approval"
        and ask_user.get("approval_id")
    ):
        return {
            "event": "approval_required",
            "turn_id": turn_id,
            "participant_id": participant.participant_id,
            "session_id": participant.session_id,
            "approval_id": ask_user["approval_id"],
            "tool": payload.get("tool") or ask_user.get("tool") or ask_user.get("tool_name") or "tool",
            "reason": ask_user.get("reason") or ask_user.get("question") or ask_user.get("message") or "",
        }
    event: dict[str, Any] = {
        "event": ev_type,
        "turn_id": turn_id,
        "participant_id": participant.participant_id,
        "session_id": participant.session_id,
    }
    for key in ("tool", "command", "output", "url", "approval_id", "message", "reason"):
        if key in payload and payload[key] is not None:
            event[key] = payload[key]
    return event


def setup_group_routes(
    *,
    generate_reply_factory: Optional[
        Callable[[str], Callable[[GroupParticipant, str], Awaitable[str]]]
    ] = None,
    inject_peer_factory: Optional[
        Callable[[str], Callable[[str, dict[str, Any]], Awaitable[None]]]
    ] = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/group", tags=["group"])
    active_turns: dict[tuple[str, str], asyncio.Event] = {}

    def _default_generate_reply(
        owner: str,
        *,
        turn_id: str,
        tickets: dict[str, str],
        event_queue: asyncio.Queue[Optional[dict[str, Any]]],
        tool_form: Optional[dict[str, str]] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ):
        extra_form = dict(tool_form or {})

        async def _generate(participant: GroupParticipant, message: str) -> str:
            if cancel_event is not None and cancel_event.is_set():
                return ""
            ticket = tickets.get(participant.participant_id, "")
            headers = _internal_headers(owner, authority_ticket=ticket)
            form_data = {"message": message, "session": participant.session_id, **extra_form}
            accumulated = ""
            async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT_SECONDS) as client:
                async with client.stream(
                    "POST",
                    f"{internal_api_base()}/api/chat_stream",
                    data=form_data,
                    headers=headers,
                ) as resp:
                    if resp.status_code >= 400:
                        raise RuntimeError(f"chat_stream returned HTTP {resp.status_code}")
                    resp_headers = getattr(resp, "headers", None)
                    run_id = (
                        (resp_headers.get("x-odysseus-run-id") or "")
                        if resp_headers is not None
                        else ""
                    )
                    stream_finished = False
                    line_iter = resp.aiter_lines().__aiter__()
                    line_task: Optional[asyncio.Task[str]] = None
                    cur_task = asyncio.current_task()
                    base_cancelling = cur_task.cancelling() if cur_task is not None else 0
                    cancel_task = (
                        asyncio.create_task(cancel_event.wait())
                        if cancel_event is not None
                        else None
                    )
                    try:
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                break
                            if cancel_task is None:
                                try:
                                    line = await line_iter.__anext__()
                                except StopAsyncIteration:
                                    stream_finished = True
                                    break
                            else:
                                line_task = asyncio.create_task(line_iter.__anext__())
                                done, _pending = await asyncio.wait(
                                    (line_task, cancel_task),
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                                if cancel_task in done:
                                    break
                                try:
                                    line = line_task.result()
                                except StopAsyncIteration:
                                    stream_finished = True
                                    break
                                finally:
                                    line_task = None
                            if not line or not line.startswith("data: "):
                                continue
                            if line == "data: [DONE]":
                                stream_finished = True
                                break
                            try:
                                data = json.loads(line[6:])
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(data, dict):
                                continue
                            tool_ev = _tool_event_from_sse(
                                data, turn_id=turn_id, participant=participant
                            )
                            if tool_ev is not None:
                                await event_queue.put(tool_ev)
                                continue
                            accumulated = _extract_sse_text(data, accumulated)
                    finally:
                        try:
                            if not stream_finished and run_id:
                                stop_agent_run(participant.session_id, run_id)
                        finally:
                            try:
                                if line_task is not None:
                                    if not line_task.done():
                                        line_task.cancel()
                                    try:
                                        await line_task
                                    except asyncio.CancelledError:
                                        if (
                                            cur_task is not None
                                            and cur_task.cancelling() > base_cancelling
                                        ):
                                            raise
                                    except (StopAsyncIteration, Exception):
                                        pass
                            finally:
                                if cancel_task is not None:
                                    if not cancel_task.done():
                                        cancel_task.cancel()
                                    try:
                                        await cancel_task
                                    except asyncio.CancelledError:
                                        if (
                                            cur_task is not None
                                            and cur_task.cancelling() > base_cancelling
                                        ):
                                            raise
            return accumulated

        return _generate

    def _default_inject_peer(owner: str):
        headers = _internal_headers(owner)

        async def _inject(target_session_id: str, payload: dict[str, Any]) -> None:
            safe_sid = _validate_safe_id(target_session_id, "session_id")
            encoded_sid = quote(safe_sid, safe="")
            async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT_SECONDS) as client:
                resp = await client.post(
                    f"{internal_api_base()}/api/session/{encoded_sid}/inject_messages",
                    json={"messages": [payload]},
                    headers=headers,
                )
                if resp.status_code >= 400:
                    raise RuntimeError(
                        f"inject_messages for {safe_sid} returned HTTP {resp.status_code}"
                    )

        return _inject

    @router.post("/turns")
    async def create_group_turn(request: Request, req: GroupTurnCreate):
        """Run one group round server-side and stream ordered participant events."""
        owner = _require_owner(request)
        if not req.participants:
            raise HTTPException(400, "At least one participant is required")
        if len(req.participants) > _MAX_PARTICIPANTS:
            raise HTTPException(400, f"At most {_MAX_PARTICIPANTS} participants are allowed per round")
        if not (req.message or "").strip():
            raise HTTPException(400, "Message is required")

        raw_turn_id = (req.turn_id or "").strip()
        turn_id = _validate_safe_id(raw_turn_id, "turn_id") if raw_turn_id else f"grp-{uuid.uuid4().hex[:12]}"
        turn_key = (owner, turn_id)
        if turn_key in active_turns:
            raise HTTPException(409, "Turn ID is already active")

        workspace = str(req.workspace or "").strip()
        if "\x00" in workspace or len(workspace) > 1024:
            raise HTTPException(400, "Invalid workspace")
        # Resolve and authorize workspace server-side so untrusted client paths
        # cannot mint unverified filesystem roots or leak host path existence.
        resolved_workspace = ""
        if workspace:
            from routes.chat_routes import _resolve_request_workspace

            resolved_workspace, _ws_rejected = _resolve_request_workspace(request, workspace)
        tool_form: dict[str, str] = {}
        if req.allow_bash is not None:
            tool_form["allow_bash"] = "true" if req.allow_bash else "false"
        if req.allow_web_search is not None:
            tool_form["allow_web_search"] = "true" if req.allow_web_search else "false"
        if req.use_web is not None:
            tool_form["use_web"] = "true" if req.use_web else "false"
        if resolved_workspace:
            tool_form["workspace"] = resolved_workspace

        seen_ids: set[str] = set()
        members: list[GroupParticipant] = []
        for p in req.participants:
            pid = _validate_safe_id(p.participant_id, "participant_id")
            if pid in seen_ids:
                raise HTTPException(400, f"Duplicate participant_id: {pid}")
            seen_ids.add(pid)
            members.append(
                GroupParticipant(
                    participant_id=pid,
                    session_id=_validate_safe_id(p.session_id, "session_id"),
                    display_name=p.display_name or p.model or pid,
                    model=p.model,
                )
            )

        # Derive originating user authority per participant from the real HTTP request
        # so session-bound resources never cross between participants. Internal-tool
        # callers cannot mint delegated authority tickets from a group turn.
        # Client-supplied capabilities/active_document/image_attachment claims are
        # never trusted here; only server-owned defaults are passed.
        is_internal = is_internal_tool_request(request)
        tickets: dict[str, str] = {}
        event_queue: asyncio.Queue[Optional[dict[str, Any]]] = asyncio.Queue(
            maxsize=_EVENT_QUEUE_MAXSIZE
        )
        cancel_event = asyncio.Event()
        active_turns[turn_key] = cancel_event
        try:
            if not is_internal:
                for m in members:
                    member_authority = request_authority_for_http(
                        request,
                        req.message,
                        owner=owner,
                        session_id=m.session_id,
                        workspace=resolved_workspace,
                        active_document=False,
                        image_attachment=False,
                        capabilities=None,
                    )
                    tickets[m.participant_id] = issue_delegated_authority_ticket(
                        member_authority,
                        target_session_id=m.session_id,
                    )
            gen_fn = (
                generate_reply_factory(owner)
                if generate_reply_factory
                else _default_generate_reply(
                    owner,
                    turn_id=turn_id,
                    tickets=tickets,
                    event_queue=event_queue,
                    tool_form=tool_form,
                    cancel_event=cancel_event,
                )
            )
            inj_fn = inject_peer_factory(owner) if inject_peer_factory else _default_inject_peer(owner)
        except Exception:
            for ticket in tickets.values():
                revoke_delegated_authority_ticket(ticket)
            active_turns.pop(turn_key, None)
            raise

        async def _stream():
            stream_closed = False

            async def _produce():
                try:
                    async for event in run_group_round(
                        participants=members,
                        message=req.message,
                        generate_reply=gen_fn,
                        inject_peer_message=inj_fn,
                        mode=req.mode,
                        shuffle=req.shuffle,
                        turn_id=turn_id,
                        cancel_event=cancel_event,
                    ):
                        await event_queue.put(event)
                finally:
                    if not stream_closed:
                        try:
                            event_queue.put_nowait(None)
                        except asyncio.QueueFull:
                            await event_queue.put(None)

            producer = asyncio.create_task(_produce())
            try:
                while True:
                    item = await event_queue.get()
                    if item is None:
                        break
                    yield f"data: {json.dumps(item)}\n\n"
                await producer
            finally:
                stream_closed = True
                try:
                    if not producer.done():
                        producer.cancel()
                        try:
                            await producer
                        except asyncio.CancelledError:
                            pass
                finally:
                    for ticket in tickets.values():
                        revoke_delegated_authority_ticket(ticket)
                    active_turns.pop(turn_key, None)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "X-Group-Turn-Id": turn_id,
            },
        )

    @router.post("/turns/{turn_id}/cancel")
    async def cancel_group_turn(request: Request, turn_id: str):
        """Cooperatively cancel an active group round owned by the caller."""
        owner = _require_owner(request)
        safe_turn_id = _validate_safe_id(turn_id, "turn_id")
        cancel_event = active_turns.get((owner, safe_turn_id))
        if cancel_event is None:
            raise HTTPException(404, "Active group turn not found")
        cancel_event.set()
        return {"turn_id": safe_turn_id, "cancelled": True}

    return router
