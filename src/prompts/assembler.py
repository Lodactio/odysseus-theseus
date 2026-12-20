"""Bind inputs once and retain source identity through harness-neutral assembly."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable

from src.prompt_security import untrusted_context_message

from .models import AssembledPayload, CacheTier, PromptKind, PromptProfile, PromptSlot, TierPrefix
from .registry import PromptRegistry, default_registry
from .validator import PLACEHOLDER


class PromptAssembler:
    def __init__(self, registry: PromptRegistry | None = None):
        self.registry = registry if registry is not None else default_registry()

    def slot(
        self, prompt_id: str, *, slot_id: str | None = None,
        user_override: str | None = None, adapter_override: str | None = None, **inputs: object,
    ) -> PromptSlot:
        from src.prompt_footprint import _estimate_tokens

        module = self.registry.get(prompt_id, user_override=user_override, adapter_override=adapter_override)
        expected = set(module.inputs + module.untrusted_inputs)
        if expected != inputs.keys():
            raise ValueError(f"{prompt_id}: missing or unexpected inputs {sorted(expected ^ inputs.keys())}")
        content = PLACEHOLDER.sub(lambda match: str(inputs[match[1]]), module.body)
        origin = None
        if module.untrusted_inputs:
            # Fence the complete rendered wrapper, including any override and labels.
            # The guard header must be the only text outside the boundary.
            origin = module.untrusted_inputs[0] if len(module.untrusted_inputs) == 1 else prompt_id
            content = untrusted_context_message(origin, content, provenance_origin=origin)["content"]
        return PromptSlot(
            slot_id=prompt_id if slot_id is None else slot_id,
            prompt_id=prompt_id, version=module.version, source_path=module.source_path,
            override_source=module.override_source, kind=module.kind, role=module.role,
            cache_tier=module.cache_tier, trust_boundary=module.trust_boundary,
            content=content, estimated_tokens=_estimate_tokens(content),
            provenance_origin=origin,
        )

    def profile_slots(self, profile: PromptProfile) -> tuple[PromptSlot, ...]:
        seen = set()
        slots = []
        for prompt_id in profile.modules:
            module = self.registry.get(prompt_id)
            if module.kind != PromptKind.BEHAVIORAL or module.cache_tier != CacheTier.SESSION:
                raise ValueError(f"{prompt_id}: profiles require session behavioral modules")
            if prompt_id in seen or not seen.issuperset(module.dependencies):
                raise ValueError(f"{prompt_id}: duplicate or missing preceding dependency")
            if set(profile.modules).intersection(module.compatibility.excludes):
                raise ValueError(f"{prompt_id}: incompatible profile")
            seen.add(prompt_id)
            slots.append(self.slot(prompt_id))
        return tuple(slots)

    def assemble(self, slots: Iterable[PromptSlot]) -> AssembledPayload:
        """Preserve order within tiers. Hash logical slots, not provider wire bytes."""
        from src.prompt_footprint import log_prompt_footprint

        buckets = {tier: [] for tier in CacheTier}
        seen = set()
        for slot in slots:
            if slot.slot_id in seen:
                raise ValueError(f"duplicate slot ID {slot.slot_id}")
            seen.add(slot.slot_id)
            buckets[slot.cache_tier].append(slot)

        digest = hashlib.sha256()
        tokens = 0
        ordered = []
        prefixes = []
        for tier, bucket in buckets.items():
            for slot in bucket:
                ordered.append(slot)
                # JSON lines retain field and slot boundaries even for embedded newlines.
                digest.update(json.dumps(slot.prefix_fields(), ensure_ascii=False).encode("utf-8") + b"\n")
                tokens += slot.estimated_tokens
            prefixes.append(TierPrefix(cache_tier=tier, sha256=digest.hexdigest(), estimated_tokens=tokens))
        payload = AssembledPayload(slots=tuple(ordered), prefixes=tuple(prefixes))
        log_prompt_footprint("prompts", payload)
        return payload
