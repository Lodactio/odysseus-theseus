"""Process-local claims for non-conversational group participant objectives.

These claims correlate an internal participant inference with the human
objective admitted by the group route. They carry no tool authority and are
not historical execution receipts. The current group-turn registry is itself
process-local; restart-resilient task claims require the separately reviewed
#284 durable job contract.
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


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def group_objective_digest(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("group objective must be text")
    return _digest(value)


@dataclass(frozen=True)
class GroupTaskOrigin:
    owner: str
    owner_generation: float | None
    session_id: str
    turn_id: str
    participant_id: str
    attempt_id: str
    caller_kind: str
    objective_digest: str


@dataclass(frozen=True)
class _Claim:
    origin: GroupTaskOrigin
    expires_at: float


_claims: dict[str, _Claim] = {}


def issue_group_task_claim(
    *, owner: str, session_id: str, turn_id: str, participant_id: str,
    attempt_id: str, objective: str, caller_kind: str,
) -> str:
    """Create a short-lived, single-use correlation claim for one invocation."""
    normalized_owner = str(owner or "").strip().casefold()
    if not all((normalized_owner, session_id, turn_id, participant_id, attempt_id, caller_kind)):
        raise ValueError("group task origin is incomplete")
    if caller_kind not in {"human", "internal_tool"}:
        raise ValueError("group task caller kind is unsupported")
    if not isinstance(objective, str) or not objective:
        raise ValueError("group task objective is empty")
    token = secrets.token_urlsafe(32)
    origin = GroupTaskOrigin(
        owner=normalized_owner,
        owner_generation=_owner_generation(normalized_owner),
        session_id=str(session_id),
        turn_id=str(turn_id),
        participant_id=str(participant_id),
        attempt_id=str(attempt_id),
        caller_kind=caller_kind,
        objective_digest=_digest(objective),
    )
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
    return origin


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
        generation_matches
        and (owner is None or origin.owner == str(owner or "").strip().casefold())
        and (session_id is None or origin.session_id == str(session_id or ""))
        and metadata.get("group_turn_id") == origin.turn_id
        and metadata.get("participant_id") == origin.participant_id
        and metadata.get("attempt_id") == origin.attempt_id
        and metadata.get("caller_kind") == origin.caller_kind
    )


def revoke_group_task_claims(turn_id: str) -> None:
    with _lock:
        for token, claim in list(_claims.items()):
            if claim.origin.turn_id == turn_id:
                _claims.pop(token, None)
