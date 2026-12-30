"""Durable, non-authoritative correlation for group participant objectives.

The admitted objective and participant invocation references live on the
owner-scoped durable group job. A short-lived process-local claim only bridges
one authenticated server-to-server chat request; every issue and consumption
rechecks the durable origin and attempt. These records carry no tool authority
and are not historical execution receipts.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import secrets
import threading
import time

GROUP_TASK_CLAIM_HEADER = "X-Odysseus-Group-Task-Claim"
_CLAIM_TTL_SECONDS = 180.0
_MAX_CLAIMS = 4096
_lock = threading.Lock()


def _owner_generation(owner: str) -> float | None:
    try:
        from src.owner_identity import auth_disabled
        if auth_disabled():
            return None
        from src.agent_runtime.authority import _owner_created
        generation = _owner_created(owner)
    except Exception as exc:
        raise RuntimeError("authenticated owner generation is unavailable") from exc
    if isinstance(generation, bool) or not isinstance(generation, (int, float)):
        raise RuntimeError("authenticated owner generation is unavailable")
    return float(generation)


def _origin_owner_component(owner: str, owner_generation: float | None) -> str:
    """Return the server-defined owner key used by a group-origin digest.

    Auth-disabled deployments intentionally store the local operator under an
    empty owner with no account generation. Keep that existing storage identity
    while giving it a distinct, non-empty digest component. Authenticated
    requests still require their actual owner and generation.
    """
    normalized = str(owner or "").strip().casefold()
    if normalized:
        return normalized
    try:
        from src.owner_identity import auth_disabled
        if owner_generation is None and auth_disabled():
            return "__auth_disabled_local__"
    except Exception:
        pass
    raise ValueError("group task owner identity is unavailable")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def group_objective_digest(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("group objective must be text")
    return _digest(value)


def group_workspace_digest(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("group workspace must be text")
    return _digest(value)


def group_origin_id(
    *, owner: str, owner_generation: float | None, turn_id: str,
    objective_digest: str, caller_kind: str, workspace_digest: str,
) -> str:
    """Stable, server-computed identity for one admitted group objective."""
    fields = [
        _origin_owner_component(owner, owner_generation), str(owner_generation), str(turn_id),
        str(objective_digest), str(caller_kind), str(workspace_digest),
    ]
    if not all(fields):
        raise ValueError("group task origin is incomplete")
    return _digest("\0".join(fields))


@dataclass(frozen=True)
class GroupTaskOrigin:
    origin_id: str
    job_id: str
    owner: str
    owner_generation: float | None
    session_id: str
    turn_id: str
    participant_id: str
    attempt_id: str
    caller_kind: str
    workspace_digest: str
    objective_digest: str


@dataclass(frozen=True)
class _Claim:
    origin: GroupTaskOrigin
    expires_at: float


_claims: dict[str, _Claim] = {}


def issue_group_task_claim(
    *, origin_id: str, job_id: str, owner: str, owner_generation: float | None, session_id: str,
    turn_id: str, participant_id: str, attempt_id: str, objective: str,
    caller_kind: str, workspace_digest: str,
) -> str:
    """Create a short-lived, single-use correlation claim for one invocation."""
    normalized_owner = str(owner or "").strip().casefold()
    _origin_owner_component(normalized_owner, owner_generation)
    if not all((origin_id, job_id, session_id, turn_id, participant_id,
                attempt_id, caller_kind, workspace_digest)):
        raise ValueError("group task origin is incomplete")
    if caller_kind not in {"human", "internal_tool"}:
        raise ValueError("group task caller kind is unsupported")
    if not isinstance(objective, str) or not objective:
        raise ValueError("group task objective is empty")
    token = secrets.token_urlsafe(32)
    current_generation = _owner_generation(normalized_owner)
    if owner_generation != current_generation:
        raise RuntimeError("group task owner generation changed")
    if not hmac.compare_digest(
        origin_id,
        group_origin_id(
            owner=normalized_owner, owner_generation=current_generation, turn_id=turn_id,
            objective_digest=_digest(objective), caller_kind=caller_kind,
            workspace_digest=workspace_digest,
        ),
    ):
        raise RuntimeError("group task origin identity changed")
    origin = GroupTaskOrigin(
        origin_id=str(origin_id),
        job_id=str(job_id),
        owner=normalized_owner,
        owner_generation=current_generation,
        session_id=str(session_id),
        turn_id=str(turn_id),
        participant_id=str(participant_id),
        attempt_id=str(attempt_id),
        caller_kind=caller_kind,
        workspace_digest=str(workspace_digest),
        objective_digest=_digest(objective),
    )
    if not _durable_attempt_matches(origin):
        raise RuntimeError("group participant attempt is unavailable")
    now = time.monotonic()
    with _lock:
        for old_token, claim in list(_claims.items()):
            if claim.expires_at <= now:
                _claims.pop(old_token, None)
        if len(_claims) >= _MAX_CLAIMS:
            raise RuntimeError("group task claim capacity is exhausted")
        _claims[token] = _Claim(origin, now + _CLAIM_TTL_SECONDS)
    return token


def consume_group_task_claim(
    token: str, *, owner: str, session_id: str, objective: str,
) -> GroupTaskOrigin | None:
    """Consume one claim and fail closed on every mismatched binding."""
    if not isinstance(token, str) or not token:
        return None
    with _lock:
        claim = _claims.pop(token, None)
    if claim is None or claim.expires_at <= time.monotonic():
        return None
    origin = claim.origin
    current_owner = str(owner or "").strip().casefold()
    try:
        current_generation = _owner_generation(current_owner)
    except RuntimeError:
        return None
    if (
        origin.owner != current_owner
        or origin.owner_generation != current_generation
        or origin.session_id != str(session_id or "")
        or not hmac.compare_digest(origin.objective_digest, _digest(str(objective or "")))
    ):
        return None
    if not _durable_attempt_matches(origin):
        return None
    return origin


def _durable_attempt_matches(origin: GroupTaskOrigin) -> bool:
    """Correlate only to an active owner-scoped job and its persisted start event."""
    try:
        from core.account_operations import account_lifecycle
        from src.execution.caller import Caller, CallerKind
        from src.group_jobs import GROUP_TURN
        from src.job_store import JobStore

        caller = Caller(origin.owner, CallerKind.APP)
        store = JobStore()
        with account_lifecycle(origin.owner, origin.owner_generation):
            job = store.get(origin.job_id, caller)
            if (job is None or job.finished or job.kind != GROUP_TURN.name
                    or job.subject != origin.turn_id):
                return False
            options = job.input.options
            origin_record = options.get("origin")
            if not isinstance(origin_record, dict):
                return False
            if (
                origin_record.get("origin_id") != origin.origin_id
                or origin_record.get("source_turn_id") != origin.turn_id
                or origin_record.get("objective_digest") != origin.objective_digest
                or origin_record.get("caller_kind") != origin.caller_kind
                or origin_record.get("workspace_digest") != origin.workspace_digest
                or origin_record.get("owner_generation") != origin.owner_generation
                or not isinstance(origin_record.get("objective"), str)
                or not hmac.compare_digest(
                    origin.objective_digest, _digest(origin_record["objective"]),
                )
            ):
                return False
            if (
                options.get("owner_created") != origin.owner_generation
                or options.get("caller_kind") != origin.caller_kind
                or options.get("workspace_digest") != origin.workspace_digest
            ):
                return False
            participants = options.get("participants")
            if not isinstance(participants, list) or not any(
                isinstance(item, dict)
                and item.get("participant_id") == origin.participant_id
                and item.get("session_id") == origin.session_id
                for item in participants
            ):
                return False
            matches = [event for _, event in store.events_after(
                job.id, 0, caller, through=job.event_number,
            ) if (
                isinstance(event, dict)
                and event.get("event") == "participant_attempt_started"
                and event.get("origin_id") == origin.origin_id
                and event.get("turn_id") == origin.turn_id
                and event.get("participant_id") == origin.participant_id
                and event.get("session_id") == origin.session_id
                and event.get("attempt_id") == origin.attempt_id
                and event.get("objective_digest") == origin.objective_digest
                and event.get("caller_kind") == origin.caller_kind
                and event.get("workspace_digest") == origin.workspace_digest
            )]
            return len(matches) == 1
    except Exception:
        return False


def is_group_task_origin(value: object) -> bool:
    return isinstance(value, GroupTaskOrigin)


def valid_group_task_message(
    message: object, *, owner: str | None = None, session_id: str | None = None,
    check_generation: bool = True,
) -> bool:
    if not isinstance(message, dict) or message.get("role") != "server_task":
        return False
    origin = message.get("_server_group_task_origin")
    if not isinstance(origin, GroupTaskOrigin):
        return False
    metadata = message.get("metadata")
    content = message.get("content")
    if not isinstance(metadata, dict) or metadata.get("request_kind") != "group_participant":
        return False
    if not isinstance(content, str) or not hmac.compare_digest(origin.objective_digest, _digest(content)):
        return False
    generation_matches = True
    if check_generation:
        try:
            generation_matches = origin.owner_generation == _owner_generation(origin.owner)
        except RuntimeError:
            return False
    return (
        _durable_attempt_matches(origin)
        and generation_matches
        and (owner is None or origin.owner == str(owner or "").strip().casefold())
        and (session_id is None or origin.session_id == str(session_id or ""))
        and metadata.get("origin_id") == origin.origin_id
        and metadata.get("group_turn_id") == origin.turn_id
        and metadata.get("participant_id") == origin.participant_id
        and metadata.get("attempt_id") == origin.attempt_id
        and metadata.get("caller_kind") == origin.caller_kind
        and metadata.get("workspace_digest") == origin.workspace_digest
        and metadata.get("objective_digest") == origin.objective_digest
    )


def revoke_group_task_claims(turn_id: str) -> None:
    with _lock:
        for token, claim in list(_claims.items()):
            if claim.origin.turn_id == turn_id:
                _claims.pop(token, None)
