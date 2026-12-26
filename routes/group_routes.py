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

from src.auth_helpers import get_current_user
from core.constants import internal_api_base
from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from services.group.orchestrator import GroupParticipant, run_group_round

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT_SECONDS = 120.0
_MAX_PARTICIPANTS = 32
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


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


class GroupTurnCreate(BaseModel):
    participants: list[GroupParticipantIn] = Field(default_factory=list)
    message: str
    mode: Literal["round_robin", "parallel"] = "round_robin"
    shuffle: bool = False
    turn_id: Optional[str] = None


def _require_owner(request: Request) -> str:
    user = get_current_user(request)
    if not user:
        raise HTTPException(401, "Authentication required")
    return user


def _internal_headers(owner: str) -> dict[str, str]:
    return {
        INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN,
        "X-Odysseus-Owner": owner,
    }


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

    def _default_generate_reply(owner: str):
        headers = _internal_headers(owner)

        async def _generate(participant: GroupParticipant, message: str) -> str:
            accumulated = ""
            async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT_SECONDS) as client:
                async with client.stream(
                    "POST",
                    f"{internal_api_base()}/api/chat_stream",
                    data={"message": message, "session": participant.session_id},
                    headers=headers,
                ) as resp:
                    if resp.status_code >= 400:
                        raise RuntimeError(f"chat_stream returned HTTP {resp.status_code}")
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data: "):
                            continue
                        if line == "data: [DONE]":
                            break
                        try:
                            data = json.loads(line[6:])
                        except json.JSONDecodeError:
                            continue
                        if isinstance(data, dict):
                            accumulated = _extract_sse_text(data, accumulated)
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

        members = [
            GroupParticipant(
                participant_id=_validate_safe_id(p.participant_id, "participant_id"),
                session_id=_validate_safe_id(p.session_id, "session_id"),
                display_name=p.display_name or p.model or p.participant_id,
                model=p.model,
            )
            for p in req.participants
        ]

        cancel_event = asyncio.Event()
        active_turns[turn_key] = cancel_event
        gen_fn = generate_reply_factory(owner) if generate_reply_factory else _default_generate_reply(owner)
        inj_fn = inject_peer_factory(owner) if inject_peer_factory else _default_inject_peer(owner)

        async def _stream():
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
                    yield f"data: {json.dumps(event)}\n\n"
            finally:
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
