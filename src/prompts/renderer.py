"""Project logical slots into internal chat messages before provider conversion."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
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
    payload: AssembledPayload, *, mode: Literal["chat", "single_turn", "external", "auxiliary", "conversation"] = "chat",
    slot_ids: Iterable[str] | None = None, merge_system: bool = False,
    auxiliary_task_slots: Iterable[str] | None = None,
    auxiliary_task_origins: Mapping[str, Mapping[str, str]] | None = None,
    include_untrusted_policy: bool = True,
) -> list[dict[str, Any]]:
    """Only explicit slots reach an external adapter. Keep source taint through joins."""
    if mode not in ("chat", "single_turn", "external", "auxiliary", "conversation"):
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
    if mode not in {"auxiliary", "conversation"} and (auxiliary_task_slots is not None or auxiliary_task_origins is not None):
        raise ValueError("task slot classification requires auxiliary mode")
    if mode == "conversation":
        # A caller supplies the genuinely authored message separately; the
        # selected source and task slots remain server-origin context.
        rendered = render_messages(payload, mode="auxiliary", merge_system=merge_system,
                                   auxiliary_task_slots=auxiliary_task_slots,
                                   auxiliary_task_origins=auxiliary_task_origins,
                                   include_untrusted_policy=include_untrusted_policy)
        return [
            {**message, "metadata": {**message.get("metadata", {}), "association": "following_user"}}
            if message.get("role") == "server_context" else message
            for message in rendered if message.get("role") != "server_task"
        ]

    messages = []
    if include_untrusted_policy and any(slot.trust_boundary == "untrusted_wrapper" for slot in slots):
        messages.append({"role": "system", "content": UNTRUSTED_CONTEXT_POLICY})
    if mode == "auxiliary":
        # The legacy slot role describes a rendering tier, not authorship.
        # Only known untrusted wrappers can be classified as source evidence;
        # every other non-system slot requires an explicit author contract.
        explicit_tasks = set(auxiliary_task_slots or ())
        origins = dict(auxiliary_task_origins or {})
        if not set(origins).issubset(explicit_tasks):
            raise ValueError("auxiliary task input origins must identify a task slot")
        if any(not isinstance(value, Mapping) or any(not isinstance(key, str) or not isinstance(origin, str)
                    for key, origin in value.items()) for value in origins.values()):
            raise ValueError("auxiliary task input origins must be a string mapping")
        eligible_tasks = {slot.slot_id for slot in slots if slot.role != "system" and slot.trust_boundary == "trusted"}
        if not explicit_tasks.issubset(eligible_tasks):
            raise ValueError("auxiliary task slot must identify a selected trusted non-system slot")
        if any(slot.role != "system" and slot.trust_boundary != "untrusted_wrapper"
               and slot.slot_id not in explicit_tasks for slot in slots):
            raise ValueError("auxiliary input requires explicit authorship for trusted non-system slots")
        task_ids = [slot.slot_id for slot in slots if slot.role == "system" or slot.slot_id in explicit_tasks]
        if not any(slot.role == "system" for slot in slots):
            raise ValueError("auxiliary input requires a task objective")
        anchor_added = False
        for slot in slots:
            message = _message(slot)
            if slot.role == "system":
                if merge_system and messages and messages[-1]["role"] == "system":
                    messages[-1]["content"] += "\n\n" + slot.content
                else:
                    messages.append(message)
                continue
            if not anchor_added:
                messages.append({
                    "role": "server_task", "content": "",
                    "metadata": {
                        "source": "auxiliary task input", "provenance_origin": "prompt_renderer",
                        "request_kind": "auxiliary", "task_slot_ids": task_ids,
                    },
                })
                anchor_added = True
            message["role"] = "server_context"
            if slot.slot_id in explicit_tasks:
                message["metadata"] = {
                    "trusted": True, "source": slot.prompt_id,
                    "provenance_origin": slot.source_path,
                    "instructional_authority": "task",
                }
                if slot.slot_id in origins:
                    message["metadata"]["input_origins"] = dict(origins[slot.slot_id])
            message["metadata"].update({
                "slot_id": slot.slot_id, "prompt_id": slot.prompt_id,
                "association": "auxiliary_task_input",
            })
            messages.append(message)
        return messages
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
