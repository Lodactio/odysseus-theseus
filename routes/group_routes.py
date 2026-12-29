"""HTTP/SSE routes for server-owned group chat turn orchestration."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal, Optional
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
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
_MAX_TURN_EVENTS = 2048
_MAX_RETAINED_TURNS = 256


@dataclass
class _GroupTurnExecution:
    """Server-owned group turn execution state, independent of SSE subscribers."""

    owner: str
    turn_id: str
    objective_digest: str = ""
    caller_kind: str = "human"
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    status: Literal["running", "completed", "cancelled", "failed"] = "running"
    events: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    next_seq: int = 0
    dropped_before_seq: int = 0
    pending_approvals: dict[str, dict[str, Any]] = field(default_factory=dict)
    subscribers: set[asyncio.Queue[Optional[tuple[int, dict[str, Any]]]]] = field(
        default_factory=set
    )
    tickets: dict[str, str] = field(default_factory=dict)
    participant_attempts: dict[str, int] = field(default_factory=dict)
    active_runs: dict[str, tuple[str, str]] = field(default_factory=dict)
    task: Optional[asyncio.Task[None]] = None
    finished_at: Optional[float] = None

    @property
    def finished(self) -> bool:
        return self.status != "running"

    def publish(self, event: dict[str, Any]) -> int:
        """Record an event in the replay log and fan out non-blockingly to subscribers."""
        self.next_seq += 1
        seq = self.next_seq
        item = dict(event)
        self.events.append((seq, item))
        if len(self.events) > _MAX_TURN_EVENTS:
            overflow = len(self.events) - _MAX_TURN_EVENTS
            del self.events[:overflow]
            self.dropped_before_seq = max(self.dropped_before_seq, self.events[0][0] - 1)
        if item.get("event") == "approval_required" and item.get("approval_id"):
            self.pending_approvals[str(item["approval_id"])] = item
        for q in list(self.subscribers):
            try:
                q.put_nowait((seq, item))
            except asyncio.QueueFull:
                # Drop slow subscriber without ever blocking server-owned execution.
                self.subscribers.discard(q)
                try:
                    q.get_nowait()
                    q.put_nowait(None)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass
        return seq

    def close_subscribers(self) -> None:
        """Wake and detach all remaining subscribers once execution has terminated."""
        for q in list(self.subscribers):
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(None)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass
        self.subscribers.clear()

    def active_pending_approvals(self) -> list[dict[str, Any]]:
        """Return still-pending approval cards filtered through tool_approval_store."""
        if not self.pending_approvals:
            return []
        from src.tool_approvals import tool_approval_store

        normalized_owner = str(self.owner or "").strip().casefold()
        active: list[dict[str, Any]] = []
        stale: list[str] = []
        for aid, payload in list(self.pending_approvals.items()):
            pending = tool_approval_store.peek(aid)
            item_session = str(payload.get("session_id") or "")
            if (
                pending is None
                or pending.owner != normalized_owner
                or (item_session and pending.session_id != item_session)
            ):
                stale.append(aid)
                continue
            active.append(dict(payload))
        for aid in stale:
            self.pending_approvals.pop(aid, None)
        return active

    def snapshot(self, *, after_seq: int = 0) -> dict[str, Any]:
        """Build an owner-checked reconnect snapshot aligned with /api/jobs/{id}/resume."""
        cursor = max(0, int(after_seq or 0))
        missed = [
            {"id": seq, "data": dict(ev)}
            for seq, ev in self.events
            if seq > cursor
        ]
        last_event_id = missed[-1]["id"] if missed else max(cursor, self.next_seq)
        return {
            "turn_id": self.turn_id,
            "status": self.status,
            "finished": self.finished,
            "dropped_before_seq": self.dropped_before_seq,
            "last_event_id": last_event_id,
            "events": missed,
            "pending_approvals": self.active_pending_approvals(),
        }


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
    turns: dict[tuple[str, str], _GroupTurnExecution] = {}

    def _prune_finished_turns() -> None:
        if len(turns) <= _MAX_RETAINED_TURNS:
            return
        finished = sorted(
            (
                (exec_obj.finished_at or 0.0, key)
                for key, exec_obj in turns.items()
                if exec_obj.finished
            ),
            key=lambda item: item[0],
        )
        excess = len(turns) - _MAX_RETAINED_TURNS
        for _, key in finished[:excess]:
            turns.pop(key, None)

    def _default_generate_reply(
        owner: str,
        *,
        execution: _GroupTurnExecution,
        tool_form: Optional[dict[str, str]] = None,
    ):
        extra_form = dict(tool_form or {})
        cancel_event = execution.cancel_event

        async def _generate(participant: GroupParticipant, message: str) -> str:
            if cancel_event.is_set():
                return ""
            from src.group_task_context import group_objective_digest
            if group_objective_digest(message) != execution.objective_digest:
                raise RuntimeError("group task objective changed during execution")
            ticket = execution.tickets.get(participant.participant_id, "")
            headers = _internal_headers(owner, authority_ticket=ticket)
            from src.group_task_context import GROUP_TASK_CLAIM_HEADER, issue_group_task_claim
            attempt = execution.participant_attempts.get(participant.participant_id, 0) + 1
            execution.participant_attempts[participant.participant_id] = attempt
            headers[GROUP_TASK_CLAIM_HEADER] = issue_group_task_claim(
                owner=owner,
                session_id=participant.session_id,
                turn_id=execution.turn_id,
                participant_id=participant.participant_id,
                attempt_id=f"{participant.participant_id}:{attempt}",
                objective=message,
                caller_kind=execution.caller_kind,
            )
            form_data = {**extra_form, "message": message, "session": participant.session_id}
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
                    if run_id:
                        execution.active_runs[participant.participant_id] = (
                            participant.session_id,
                            run_id,
                        )
                    line_iter = resp.aiter_lines().__aiter__()
                    current_event = ""
                    stream_error_seen = False
                    line_task: Optional[asyncio.Task[str]] = None
                    cur_task = asyncio.current_task()
                    base_cancelling = cur_task.cancelling() if cur_task is not None else 0
                    cancel_task = asyncio.create_task(cancel_event.wait())
                    try:
                        while True:
                            if cancel_event.is_set():
                                break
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
                                break
                            finally:
                                line_task = None
                            if not line:
                                current_event = ""
                                continue
                            if line.startswith("event: "):
                                current_event = line[7:].strip().casefold()
                                if current_event == "error":
                                    stream_error_seen = True
                                continue
                            if not line.startswith("data: "):
                                continue
                            if line == "data: [DONE]":
                                break
                            try:
                                data = json.loads(line[6:])
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(data, dict):
                                continue
                            if current_event == "error" or data.get("type") == "error" or data.get("error"):
                                raise RuntimeError("participant chat request failed")
                            tool_ev = _tool_event_from_sse(
                                data, turn_id=execution.turn_id, participant=participant
                            )
                            if tool_ev is not None:
                                execution.publish(tool_ev)
                                continue
                            accumulated = _extract_sse_text(data, accumulated)
                    finally:
                        execution.active_runs.pop(participant.participant_id, None)
                        try:
                            # Stop detached inference ONLY on explicit authorized cancellation,
                            # never on ordinary HTTP/SSE subscriber disconnect.
                            if cancel_event.is_set() and run_id:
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
                    if stream_error_seen:
                        raise RuntimeError("participant chat request failed")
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

    async def _subscribe(execution: _GroupTurnExecution, *, after_seq: int = 0):
        """Attach an HTTP/SSE subscriber to a server-owned execution.

        Closing this generator ONLY detaches this subscriber's queue; the
        server-owned execution, its detached agent runs, and its authority
        tickets remain alive until completion or explicit cancellation.
        """
        cursor = max(0, int(after_seq or 0))
        sub_queue: Optional[asyncio.Queue[Optional[tuple[int, dict[str, Any]]]]] = None
        if not execution.finished:
            sub_queue = asyncio.Queue(maxsize=_EVENT_QUEUE_MAXSIZE)
            execution.subscribers.add(sub_queue)
        replay = [(seq, ev) for seq, ev in list(execution.events) if seq > cursor]
        try:
            for seq, ev in replay:
                cursor = max(cursor, seq)
                yield f"id: {seq}\ndata: {json.dumps(ev)}\n\n"
            while sub_queue is not None:
                item = await sub_queue.get()
                if item is None:
                    break
                seq, ev = item
                if seq <= cursor:
                    continue
                cursor = seq
                yield f"id: {seq}\ndata: {json.dumps(ev)}\n\n"
        finally:
            if sub_queue is not None:
                execution.subscribers.discard(sub_queue)

    @router.post("/turns")
    async def create_group_turn(request: Request, req: GroupTurnCreate):
        """Start a server-owned group round and attach an initial SSE subscriber."""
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
        existing = turns.get(turn_key)
        if existing is not None and not existing.finished:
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
        from src.group_task_context import group_objective_digest
        caller_kind = "internal_tool" if is_internal else "human"
        execution = _GroupTurnExecution(
            owner=owner,
            turn_id=turn_id,
            objective_digest=group_objective_digest(req.message),
            caller_kind=caller_kind,
        )
        turns[turn_key] = execution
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
                    execution.tickets[m.participant_id] = issue_delegated_authority_ticket(
                        member_authority,
                        target_session_id=m.session_id,
                    )
            gen_fn = (
                generate_reply_factory(owner)
                if generate_reply_factory
                else _default_generate_reply(
                    owner,
                    execution=execution,
                    tool_form=tool_form,
                )
            )
            inj_fn = inject_peer_factory(owner) if inject_peer_factory else _default_inject_peer(owner)
        except Exception:
            for ticket in execution.tickets.values():
                revoke_delegated_authority_ticket(ticket)
            execution.tickets.clear()
            turns.pop(turn_key, None)
            raise

        async def _run_execution() -> None:
            failed = False
            try:
                async for event in run_group_round(
                    participants=members,
                    message=req.message,
                    generate_reply=gen_fn,
                    inject_peer_message=inj_fn,
                    mode=req.mode,
                    shuffle=req.shuffle,
                    turn_id=turn_id,
                    cancel_event=execution.cancel_event,
                ):
                    execution.publish(event)
            except asyncio.CancelledError:
                failed = True
                raise
            except Exception:
                failed = True
                logger.exception("Group turn execution %s failed", turn_id)
            finally:
                try:
                    if execution.cancel_event.is_set():
                        execution.status = "cancelled"
                    elif failed:
                        execution.status = "failed"
                    else:
                        execution.status = "completed"
                    execution.finished_at = time.monotonic()
                    for ticket in execution.tickets.values():
                        revoke_delegated_authority_ticket(ticket)
                    execution.tickets.clear()
                    from src.group_task_context import revoke_group_task_claims
                    revoke_group_task_claims(execution.turn_id)
                finally:
                    execution.close_subscribers()
                    _prune_finished_turns()

        execution.task = asyncio.create_task(_run_execution())

        return StreamingResponse(
            _subscribe(execution, after_seq=0),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "X-Group-Turn-Id": turn_id,
            },
        )

    @router.get("/turns/{turn_id}/resume")
    async def resume_group_turn(
        request: Request,
        turn_id: str,
        last_event_id: int = Query(default=0, ge=0),
    ):
        """Return an owner-checked group turn snapshot and missed events."""
        owner = _require_owner(request)
        safe_turn_id = _validate_safe_id(turn_id, "turn_id")
        execution = turns.get((owner, safe_turn_id))
        if execution is None:
            raise HTTPException(404, "Group turn not found")
        return execution.snapshot(after_seq=last_event_id)

    @router.get("/turns/{turn_id}/stream")
    async def stream_group_turn(
        request: Request,
        turn_id: str,
        last_event_id: int = Query(default=0, ge=0),
    ):
        """Reconnect to a server-owned group turn and replay missed events."""
        owner = _require_owner(request)
        safe_turn_id = _validate_safe_id(turn_id, "turn_id")
        execution = turns.get((owner, safe_turn_id))
        if execution is None:
            raise HTTPException(404, "Group turn not found")
        header_cursor = request.headers.get("last-event-id")
        cursor = max(0, int(last_event_id))
        if header_cursor and header_cursor.isascii() and header_cursor.isdigit():
            cursor = max(cursor, int(header_cursor))
        return StreamingResponse(
            _subscribe(execution, after_seq=cursor),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "X-Group-Turn-Id": safe_turn_id,
            },
        )

    @router.post("/turns/{turn_id}/cancel")
    async def cancel_group_turn(request: Request, turn_id: str):
        """Explicitly cancel an active server-owned group turn owned by the caller."""
        owner = _require_owner(request)
        safe_turn_id = _validate_safe_id(turn_id, "turn_id")
        execution = turns.get((owner, safe_turn_id))
        if execution is None or execution.finished:
            raise HTTPException(404, "Active group turn not found")
        execution.cancel_event.set()
        for sid, rid in list(execution.active_runs.values()):
            stop_agent_run(sid, rid)
        return {"turn_id": safe_turn_id, "cancelled": True}

    return router
