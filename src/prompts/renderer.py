"""Project logical slots into internal chat messages before provider conversion."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

from src.prompt_security import (
    GUARD_CLOSE, GUARD_OPEN, UNTRUSTED_CONTEXT_HEADER, UNTRUSTED_CONTEXT_POLICY,
)

from .models import AssembledPayload, CacheTier, PromptSlot


def _message(slot: PromptSlot) -> dict[str, Any]:
    role = "system" if slot.role == "system" else "user"
    message: dict[str, Any] = {"role": role, "content": slot.content}
    if slot.trust_boundary == "untrusted_wrapper":
        if (
            slot.role != "user_context" or not slot.provenance_origin
            or not slot.content.startswith(f"{UNTRUSTED_CONTEXT_HEADER}\n{GUARD_OPEN}\n")
            or not slot.content.endswith(f"\n{GUARD_CLOSE}")
            or slot.content.count(GUARD_OPEN) != 1 or slot.content.count(GUARD_CLOSE) != 1
        ):
            raise ValueError(f"{slot.slot_id}: invalid untrusted user context")
        message["metadata"] = {
            "trusted": False, "source": slot.provenance_origin,
            "provenance_origin": slot.provenance_origin, "tool_gate_untrusted": True,
        }
    return message


def render_messages(
    payload: AssembledPayload, *, mode: Literal["chat", "single_turn", "external"] = "chat",
    slot_ids: Iterable[str] | None = None, merge_system: bool = False,
) -> list[dict[str, Any]]:
    """Only explicit slots reach an external adapter. Keep source taint through joins."""
    if mode not in ("chat", "single_turn", "external"):
        raise ValueError(f"unknown rendering mode {mode}")
    slots = payload.slots
    if mode == "external":
        if slot_ids is None:
            raise ValueError("external adapters must select slots explicitly")
        selected = set(slot_ids)
        slots = tuple(slot for slot in slots if slot.slot_id in selected)
        if len(slots) != len(selected):
            raise ValueError("unknown external slot")
    elif slot_ids is not None:
        raise ValueError("slot selection requires external mode")

    messages = []
    if any(slot.trust_boundary == "untrusted_wrapper" for slot in slots):
        messages.append({"role": "system", "content": UNTRUSTED_CONTEXT_POLICY})
    if mode == "single_turn":
        system = [m["content"] for m in messages]
        user = []
        metadata = {}
        for slot in slots:
            message = _message(slot)
            if slot.cache_tier == CacheTier.STATIC and message["role"] == "system":
                system.append(slot.content)
            else:
                user.append(slot.content)
                metadata.update(message.get("metadata", {}))
        turn: dict[str, Any] = {"role": "user", "content": "\n\n".join(user)}
        if metadata:
            turn["metadata"] = metadata
        return [{"role": "system", "content": "\n\n".join(system)}, turn]

    for slot in slots:
        message = _message(slot)
        if merge_system and messages and message["role"] == messages[-1]["role"] == "system":
            messages[-1]["content"] += "\n\n" + slot.content
        else:
            messages.append(message)
    return messages
