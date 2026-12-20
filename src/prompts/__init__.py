"""Typed prompt composition for built-in and external harnesses."""

from .assembler import PromptAssembler
from .models import (
    AssembledPayload, CacheTier, OutputContract, PromptKind, PromptModule, PromptProfile,
    PromptSlot, TierPrefix,
)
from .registry import PromptRegistry, default_registry
from .renderer import render_messages

__all__ = [
    "AssembledPayload", "CacheTier", "OutputContract", "PromptAssembler",
    "PromptKind", "PromptModule", "PromptProfile", "PromptRegistry", "PromptSlot",
    "TierPrefix", "default_registry", "render_messages", "render_prompt",
]


def render_prompt(prompt_id: str, **inputs: object) -> str:
    """Render a trusted fragment. Untrusted slots require a policy and message metadata."""
    assembler = PromptAssembler()
    slot = assembler.slot(prompt_id, **inputs)
    if slot.trust_boundary != "trusted":
        raise ValueError("use render_messages for untrusted context")
    return assembler.assemble([slot]).slots[0].content
