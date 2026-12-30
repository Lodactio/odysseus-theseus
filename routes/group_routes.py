"""HTTP/SSE routes for server-owned group chat turn orchestration."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import hashlib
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
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.job import Claim
from src.execution.resume import DEFAULT_FALLBACK_POLL_MS
from src.group_jobs import GROUP_TURN, interrupt, recover_if_expired, start_turn
from src.job_store import ClaimLost, JobStore, renew_seconds
from src.run_status import RunPhase
from core.account_operations import AccountBusy, account_generation_is_current, account_lifecycle
from core.constants import internal_api_base
from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from services.group.orchestrator import GroupParticipant, run_group_round

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT_SECONDS = 120.0
_MAX_PARTICIPANTS = 32
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_FORWARDED_TOOL_EVENTS = frozenset((
    "tool_start", "tool_output", "approval_required", "generated_image", "tools_undecided"))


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


@dataclass
class _GroupTurnExecution:
    """Server-owned group turn execution state, independent of SSE subscribers."""

    owner: str
    turn_id: str
    caller_kind: str = "human"
    workspace_digest: str = ""
    origin_id: str = ""
    participant_attempts: dict[str, str] = field(default_factory=dict)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    status: Literal["running", "completed", "cancelled", "failed"] = "running"
    events: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    next_seq: int = 0
    dropped_before_seq: int = 0
    pending_approvals: dict[str, dict[str, Any]] = field(default_factory=dict)
    subscribers: set[asyncio.Queue[Optional[int]]] = field(
        default_factory=set
    )
    tickets: dict[str, str] = field(default_factory=dict)
    active_runs: dict[str, tuple[str, str]] = field(default_factory=dict)
    task: Optional[asyncio.Task[None]] = None
    claim: Optional[Claim] = None
    generation: Optional[float] = None
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def stop(self) -> None:
        self.cancel_event.set()
        for sid, rid in list(self.active_runs.values()):
            stop_agent_run(sid, rid)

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
                # The queue signals a durable change; it carries no protected
                # event data across an account lifecycle boundary.
                q.put_nowait(seq)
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


def _participant_stream_payload_failed(event_name: str, payload: Any) -> bool:
    """Treat HTTP-200 SSE errors as failed participant runs, not empty replies."""
    return (
        str(event_name or "").strip().casefold() == "error"
        or isinstance(payload, dict)
        and (payload.get("type") == "error" or bool(payload.get("error")))
    )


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
        approval = {
            "event": "approval_required",
            "turn_id": turn_id,
            "participant_id": participant.participant_id,
            "session_id": participant.session_id,
            "approval_id": ask_user["approval_id"],
            "tool": payload.get("tool") or ask_user.get("tool") or ask_user.get("tool_name") or "tool",
            "reason": (ask_user.get("reason") or ask_user.get("description") or ask_user.get("question")
                       or ask_user.get("message") or ""),
        }
        # The person approves this exact call, so the card has to show all of it.
        action = ask_user.get("action")
        if isinstance(action, dict) and action.get("content"):
            approval["content"] = action["content"]
        return approval
    event: dict[str, Any] = {
        "event": ev_type,
        "turn_id": turn_id,
        "participant_id": participant.participant_id,
        "session_id": participant.session_id,
    }
    for key in ("tool", "command", "output", "url", "approval_id", "message", "reason",
                "server_id", "server", "tools"):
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

    store = JobStore()

    async def _write(execution, event=None):
        """A lost fence must stop further effects, including parallel participants."""
        async with execution.write_lock:
            claim = execution.claim
            try:
                # Once a fence or heartbeat fails, a later successful renewal
                # must not revive this physical attempt.
                if execution.cancel_event.is_set():
                    raise ClaimLost(claim.job_id)
                def persist():
                    try:
                        with account_lifecycle(execution.owner, execution.generation):
                            if event and event["event"] in ("round_completed", "round_cancelled"):
                                phase = RunPhase.SUCCEEDED if event["event"] == "round_completed" else RunPhase.CANCELLED
                                store.finish(claim, phase, final_event=event)
                                return phase
                            store.renew(claim, events=[event] if event else ())
                    except AccountBusy as exc:
                        raise ClaimLost(claim.job_id) from exc

                phase = await asyncio.to_thread(persist)
                if event and event["event"] in ("round_completed", "round_cancelled"):
                    execution.status = "completed" if phase == RunPhase.SUCCEEDED else "cancelled"
                if event:
                    execution.publish(event)
            except Exception:
                execution.stop()
                raise

    async def _heartbeat(execution):
        while not execution.finished:
            await asyncio.sleep(renew_seconds())
            if not execution.finished:
                try:
                    await _write(execution)
                except Exception:
                    return  # _write already signalled the physical runner to stop.

    def _interrupt_guarded(execution):
        try:
            with account_lifecycle(execution.owner, execution.generation):
                return interrupt(store, execution.claim, execution.turn_id)
        except AccountBusy as exc:
            raise ClaimLost(execution.claim.job_id) from exc

    def _lookup(owner, turn_id, generation):
        caller = Caller(owner, CallerKind.APP)
        job = store.latest(GROUP_TURN.name, turn_id, caller)
        if (not job or generation != job.input.options.get("owner_created")
                or not job.owner_is_current()):
            raise HTTPException(404, "Group turn not found")
        if not job.finished:
            recover_if_expired(store, job)
            job = store.get(job.id, caller)
            if not job:
                raise HTTPException(404, "Group turn not found")
        return job

    def _snapshot_sync(owner, turn_id, generation, cursor, expected_id=None):
        """Construct the immutable replay view on one worker thread."""
        job = _lookup(owner, turn_id, generation)
        if expected_id and job.id != expected_id:
            raise HTTPException(404, "Group turn not found")
        local = turns.get((owner, turn_id))
        status = job.phase.value
        if job.phase == RunPhase.SUCCEEDED:
            status = "completed"
        elif not job.finished and (not local or local.claim.job_id != job.id):
            # A valid lease alone cannot prove that inference survived a crash.
            status = "recovering"
        view = _GroupTurnExecution(owner, turn_id)
        start = max(0, job.event_number - _MAX_TURN_EVENTS)
        view.events = store.events_after(
            job.id, start, Caller(owner, CallerKind.APP), through=job.event_number,
        )
        view.next_seq = job.event_number
        view.dropped_before_seq = start
        view.pending_approvals = {
            str(ev["approval_id"]): ev for _, ev in view.events
            if ev.get("event") == "approval_required" and ev.get("approval_id")
        }
        snap = view.snapshot(after_seq=cursor)
        # Approval events are history. A stale ID cannot recreate an actionable
        # card when the process that held the approval has gone away.
        for item in snap["events"]:
            ev = item["data"]
            if ev.get("event") == "approval_required" and ev.get("approval_id") not in view.pending_approvals:
                item["data"] = {"event": "approval_expired", "turn_id": turn_id,
                                "participant_id": ev.get("participant_id"), "session_id": ev.get("session_id")}
        snap.update(status=status, finished=job.finished, job_id=job.id,
                    error=job.error.to_dict() if job.error else None)
        return snap

    async def _snapshot(owner, turn_id, generation, cursor, expected_id=None):
        def guarded():
            try:
                with account_lifecycle(owner, generation):
                    return _snapshot_sync(owner, turn_id, generation, cursor, expected_id)
            except AccountBusy:
                raise HTTPException(404, "Group turn not found") from None

        return await asyncio.to_thread(guarded)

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
            ticket = execution.tickets.get(participant.participant_id, "")
            headers = _internal_headers(owner, authority_ticket=ticket)
            from src.group_task_context import (
                GROUP_TASK_CLAIM_HEADER, group_objective_digest, issue_group_task_claim,
            )
            attempt_id = execution.participant_attempts.get(participant.participant_id)
            if not attempt_id:
                raise RuntimeError("participant attempt was not durably admitted")
            headers[GROUP_TASK_CLAIM_HEADER] = issue_group_task_claim(
                origin_id=execution.origin_id,
                job_id=execution.claim.job_id,
                owner=owner,
                owner_generation=execution.generation,
                session_id=participant.session_id,
                turn_id=execution.turn_id,
                participant_id=participant.participant_id,
                attempt_id=attempt_id,
                objective=message,
                caller_kind=execution.caller_kind,
                workspace_digest=execution.workspace_digest,
            )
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
                            if _participant_stream_payload_failed(current_event, data):
                                raise RuntimeError("participant chat request failed")
                            tool_ev = _tool_event_from_sse(
                                data, turn_id=execution.turn_id, participant=participant
                            )
                            if tool_ev is not None:
                                await _write(execution, tool_ev)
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
        sub_queue: Optional[asyncio.Queue[Optional[int]]] = None
        if not execution.finished:
            sub_queue = asyncio.Queue(maxsize=_EVENT_QUEUE_MAXSIZE)
            execution.subscribers.add(sub_queue)
        try:
            while True:
                try:
                    snapshot = await _snapshot(
                        execution.owner, execution.turn_id, execution.generation,
                        cursor, execution.claim.job_id,
                    )
                except HTTPException:
                    return
                for item in snapshot["events"]:
                    cursor = item["id"]
                    yield f"id: {cursor}\ndata: {json.dumps(item['data'])}\n\n"
                if snapshot["finished"] or sub_queue is None:
                    return
                try:
                    signal = await asyncio.wait_for(sub_queue.get(), timeout=DEFAULT_FALLBACK_POLL_MS / 1000)
                    if signal is None:
                        execution.subscribers.discard(sub_queue)
                        sub_queue = None  # Fetch the final guarded snapshot, then detach.
                except asyncio.TimeoutError:
                    pass  # Check revocation even when the producer is idle.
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
        generation = getattr(request.state, "owner_created", None)
        digest = hashlib.sha256(req.model_dump_json().encode()).hexdigest()
        from src.group_task_context import (
            group_objective_digest, group_origin_id, group_workspace_digest,
        )
        caller_kind = "internal_tool" if is_internal else "human"
        workspace_digest = group_workspace_digest(resolved_workspace)
        objective_digest = group_objective_digest(req.message)
        origin_id = group_origin_id(
            owner=owner, owner_generation=generation, turn_id=turn_id,
            objective_digest=objective_digest, caller_kind=caller_kind,
            workspace_digest=workspace_digest,
        )
        context_options = {
            "caller_kind": caller_kind,
            "workspace_digest": workspace_digest,
            "origin": {
                "origin_id": origin_id,
                "source_turn_id": turn_id,
                "owner_generation": generation,
                "caller_kind": caller_kind,
                "workspace_digest": workspace_digest,
                "objective": req.message,
                "objective_digest": objective_digest,
            },
            "participants": [
                {"participant_id": participant.participant_id, "session_id": participant.session_id}
                for participant in members
            ],
        }
        try:
            claim = await asyncio.to_thread(
                start_turn, store, owner, generation, turn_id, digest,
                context_options=context_options,
            )
        except ExecutionError as exc:
            if exc.code == ErrorCode.NOT_ALLOWED:
                raise HTTPException(404, "Group turn not found") from exc
            raise HTTPException(409, "Turn ID has already been used") from exc
        if not claim:
            # The store has verified the same owner, key and input. Reattach to
            # the existing durable attempt; never issue tickets or rerun it.
            return await stream_group_turn(request, turn_id, last_event_id=0)
        execution = _GroupTurnExecution(
            owner, turn_id, caller_kind=caller_kind,
            workspace_digest=workspace_digest, origin_id=origin_id,
            claim=claim, generation=generation,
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
            await asyncio.to_thread(_interrupt_guarded, execution)
            raise

        async def _generate(participant, message):
            await _write(execution)
            from src.group_task_context import group_objective_digest
            attempt_id = uuid.uuid4().hex
            execution.participant_attempts[participant.participant_id] = attempt_id
            await _write(execution, {
                "event": "participant_attempt_started",
                "origin_id": origin_id,
                "turn_id": turn_id,
                "participant_id": participant.participant_id,
                "session_id": participant.session_id,
                "attempt_id": attempt_id,
                "objective_digest": group_objective_digest(message),
                "caller_kind": caller_kind,
                "workspace_digest": workspace_digest,
            })
            return await gen_fn(participant, message)

        async def _inject(session_id, payload):
            await _write(execution)
            await inj_fn(session_id, payload)

        async def _run_execution() -> None:
            heartbeat = asyncio.create_task(_heartbeat(execution))
            try:
                async for event in run_group_round(
                    participants=members,
                    message=req.message,
                    generate_reply=_generate,
                    inject_peer_message=_inject,
                    mode=req.mode,
                    shuffle=req.shuffle,
                    turn_id=turn_id,
                    cancel_event=execution.cancel_event,
                ):
                    await _write(execution, event)
            except ClaimLost:
                execution.stop()
            except Exception:
                logger.exception("Group turn execution %s failed", turn_id)
            finally:
                heartbeat.cancel()
                try:
                    await asyncio.gather(heartbeat, return_exceptions=True)
                    if not execution.finished:
                        execution.stop()
                        try:
                            execution.publish(await asyncio.to_thread(_interrupt_guarded, execution))
                        except ClaimLost:
                            def terminal_events():
                                try:
                                    with account_lifecycle(owner, generation):
                                        job = store.get(claim.job_id, Caller(owner, CallerKind.APP))
                                        if job and job.finished:
                                            return store.events_after(job.id, execution.next_seq, job.caller,
                                                                      through=job.event_number)
                                except AccountBusy:
                                    pass
                                return []

                            for _, event in await asyncio.to_thread(terminal_events):
                                execution.publish(event)
                finally:
                    execution.close_subscribers()
                    turns.pop(turn_key, None)
                    for ticket in execution.tickets.values():
                        revoke_delegated_authority_ticket(ticket)
                    execution.tickets.clear()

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
        return await _snapshot(owner, safe_turn_id, getattr(request.state, "owner_created", None), last_event_id)

    @router.get("/turns/{turn_id}/stream")
    async def stream_group_turn(
        request: Request,
        turn_id: str,
        last_event_id: int = Query(default=0, ge=0),
    ):
        """Reconnect to a server-owned group turn and replay missed events."""
        owner = _require_owner(request)
        safe_turn_id = _validate_safe_id(turn_id, "turn_id")
        generation = getattr(request.state, "owner_created", None)
        header_cursor = request.headers.get("last-event-id")
        cursor = max(0, int(last_event_id))
        if header_cursor and header_cursor.isascii() and header_cursor.isdigit():
            cursor = max(cursor, int(header_cursor))
        initial = await _snapshot(owner, safe_turn_id, generation, cursor)

        async def _stream():
            current = initial
            while True:
                for item in current["events"]:
                    if not await asyncio.to_thread(account_generation_is_current, owner, generation):
                        return
                    yield f"id: {item['id']}\ndata: {json.dumps(item['data'])}\n\n"
                if current["finished"]:
                    return
                await asyncio.sleep(DEFAULT_FALLBACK_POLL_MS / 1000)
                try:
                    current = await _snapshot(owner, safe_turn_id, generation,
                                              current["last_event_id"], initial["job_id"])
                except HTTPException:
                    return

        return StreamingResponse(
            _stream(),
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
        generation = getattr(request.state, "owner_created", None)

        def guarded_cancel():
            try:
                with account_lifecycle(owner, generation):
                    job = _lookup(owner, safe_turn_id, generation)
                    if not store.cancel(job.id, Caller(owner, CallerKind.APP)):
                        raise HTTPException(404, "Active group turn not found")
                    return job
            except AccountBusy:
                raise HTTPException(404, "Active group turn not found") from None

        job = await asyncio.to_thread(guarded_cancel)
        execution = turns.get((owner, safe_turn_id))
        if execution and execution.claim.job_id == job.id:
            execution.stop()
        return {"turn_id": safe_turn_id, "cancelled": True}

    return router
