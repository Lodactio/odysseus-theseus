"""Server-side group chat turn orchestrator.

Replaces the browser-side N*(N-1) peer-copy loops in ``static/js/group.js``
with a single server-owned turn submission that streams ordered participant
events and synchronizes peer context internally.
"""
from __future__ import annotations

import asyncio
import random
import uuid
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable, Iterable, Literal, Optional

from src.prompt_security import quote_provider_delimiters

GroupMode = Literal["round_robin", "parallel"]


@dataclass(frozen=True)
class GroupParticipant:
    participant_id: str
    session_id: str
    display_name: str
    model: str = ""


def _peer_message_payload(speaker: GroupParticipant, content: str) -> dict[str, Any]:
    return {
        "role": "user",
        "content": quote_provider_delimiters(f"[{speaker.display_name}]: {content}"),
        "metadata": {
            "group_peer": True,
            "group_model": speaker.display_name,
            "model": speaker.model,
        },
    }


def _resolve_turn_order(
    participants: list[GroupParticipant],
    *,
    mode: GroupMode,
    shuffle: bool,
    rng: Optional[random.Random] = None,
) -> list[GroupParticipant]:
    ordered = list(participants)
    if mode == "round_robin" and shuffle and len(ordered) > 1:
        (rng or random).shuffle(ordered)
    return ordered


async def _sync_to_peers(
    speaker: GroupParticipant,
    content: str,
    participants: list[GroupParticipant],
    inject_peer_message: Callable[[str, dict[str, Any]], Awaitable[None]],
) -> tuple[int, list[dict[str, str]]]:
    """Copy a completed reply into every other participant session server-side."""
    payload = _peer_message_payload(speaker, content)
    synced = 0
    errors: list[dict[str, str]] = []
    for peer in participants:
        if peer.participant_id == speaker.participant_id or not peer.session_id:
            continue
        try:
            await inject_peer_message(peer.session_id, payload)
            synced += 1
        except Exception as exc:
            errors.append({"session_id": peer.session_id, "error": str(exc)})
    return synced, errors


async def run_group_round(
    *,
    participants: Iterable[GroupParticipant],
    message: str,
    generate_reply: Callable[[GroupParticipant, str], Awaitable[str]],
    inject_peer_message: Callable[[str, dict[str, Any]], Awaitable[None]],
    mode: GroupMode = "round_robin",
    shuffle: bool = False,
    rng: Optional[random.Random] = None,
    turn_id: Optional[str] = None,
    cancel_event: Optional[asyncio.Event] = None,
) -> AsyncIterator[dict[str, Any]]:
    """Run one group round and yield ordered structured participant events.

    Guarantees:
    - Single submission per round; peer message copying happens entirely via
      ``inject_peer_message`` on the server (0 browser copy requests).
    - Preserves explicit turn order (or deterministic shuffled order when
      ``shuffle=True`` with a seeded ``rng``).
    - Reports participant failures without aborting the rest of the round.
    - Respects cooperative cancellation via ``cancel_event``.
    """
    tid = turn_id or f"grp-{uuid.uuid4().hex[:12]}"
    member_list = list(participants)
    if not member_list:
        yield {
            "event": "round_completed",
            "turn_id": tid,
            "completed_count": 0,
            "failed_count": 0,
            "peer_sync_calls": 0,
        }
        return

    ordered = _resolve_turn_order(member_list, mode=mode, shuffle=shuffle, rng=rng)
    yield {
        "event": "round_started",
        "turn_id": tid,
        "mode": mode,
        "order": [p.participant_id for p in ordered],
    }

    completed = 0
    failed = 0
    total_peer_syncs = 0

    if mode == "round_robin":
        for idx, participant in enumerate(ordered):
            if cancel_event is not None and cancel_event.is_set():
                yield {
                    "event": "round_cancelled",
                    "turn_id": tid,
                    "completed_count": completed,
                    "failed_count": failed,
                    "peer_sync_calls": total_peer_syncs,
                }
                return

            yield {
                "event": "participant_started",
                "turn_id": tid,
                "participant_id": participant.participant_id,
                "session_id": participant.session_id,
                "order_index": idx,
            }
            try:
                content = str(await generate_reply(participant, message) or "")
            except asyncio.CancelledError:
                yield {
                    "event": "round_cancelled",
                    "turn_id": tid,
                    "completed_count": completed,
                    "failed_count": failed,
                    "peer_sync_calls": total_peer_syncs,
                }
                return
            except Exception as exc:
                failed += 1
                yield {
                    "event": "participant_failed",
                    "turn_id": tid,
                    "participant_id": participant.participant_id,
                    "session_id": participant.session_id,
                    "order_index": idx,
                    "error": str(exc),
                }
                continue

            if cancel_event is not None and cancel_event.is_set():
                yield {
                    "event": "round_cancelled",
                    "turn_id": tid,
                    "completed_count": completed,
                    "failed_count": failed,
                    "peer_sync_calls": total_peer_syncs,
                }
                return

            synced, sync_errors = 0, []
            if content:
                synced, sync_errors = await _sync_to_peers(
                    participant, content, member_list, inject_peer_message
                )
                total_peer_syncs += synced
            completed += 1
            yield {
                "event": "participant_completed",
                "turn_id": tid,
                "participant_id": participant.participant_id,
                "session_id": participant.session_id,
                "order_index": idx,
                "content": content,
                "peer_synced_count": synced,
                "peer_sync_errors": sync_errors,
            }

        yield {
            "event": "round_completed",
            "turn_id": tid,
            "completed_count": completed,
            "failed_count": failed,
            "peer_sync_calls": total_peer_syncs,
        }
        return

    # Parallel mode: fire replies concurrently, report in canonical order, then
    # sync completed replies to peers server-side.
    if cancel_event is not None and cancel_event.is_set():
        yield {
            "event": "round_cancelled",
            "turn_id": tid,
            "completed_count": 0,
            "failed_count": 0,
            "peer_sync_calls": 0,
        }
        return

    for idx, participant in enumerate(ordered):
        yield {
            "event": "participant_started",
            "turn_id": tid,
            "participant_id": participant.participant_id,
            "session_id": participant.session_id,
            "order_index": idx,
        }

    results = await asyncio.gather(
        *(generate_reply(p, message) for p in ordered),
        return_exceptions=True,
    )

    if cancel_event is not None and cancel_event.is_set():
        yield {
            "event": "round_cancelled",
            "turn_id": tid,
            "completed_count": completed,
            "failed_count": failed,
            "peer_sync_calls": total_peer_syncs,
        }
        return

    for idx, (participant, result) in enumerate(zip(ordered, results)):
        if cancel_event is not None and cancel_event.is_set():
            yield {
                "event": "round_cancelled",
                "turn_id": tid,
                "completed_count": completed,
                "failed_count": failed,
                "peer_sync_calls": total_peer_syncs,
            }
            return
        if isinstance(result, asyncio.CancelledError):
            yield {
                "event": "round_cancelled",
                "turn_id": tid,
                "completed_count": completed,
                "failed_count": failed,
                "peer_sync_calls": total_peer_syncs,
            }
            return
        if isinstance(result, Exception):
            failed += 1
            yield {
                "event": "participant_failed",
                "turn_id": tid,
                "participant_id": participant.participant_id,
                "session_id": participant.session_id,
                "order_index": idx,
                "error": str(result),
            }
            continue
        content = str(result or "")
        synced, sync_errors = 0, []
        if content:
            synced, sync_errors = await _sync_to_peers(
                participant, content, member_list, inject_peer_message
            )
            total_peer_syncs += synced
        completed += 1
        yield {
            "event": "participant_completed",
            "turn_id": tid,
            "participant_id": participant.participant_id,
            "session_id": participant.session_id,
            "order_index": idx,
            "content": content,
            "peer_synced_count": synced,
            "peer_sync_errors": sync_errors,
        }

    yield {
        "event": "round_completed",
        "turn_id": tid,
        "completed_count": completed,
        "failed_count": failed,
        "peer_sync_calls": total_peer_syncs,
    }
