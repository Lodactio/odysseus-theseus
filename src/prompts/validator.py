"""Validate the declarative template language before any input substitution."""

from __future__ import annotations

import re

from .models import CacheTier, PromptKind, PromptModule

PLACEHOLDER = re.compile(r"\{\{([a-zA-Z_][a-zA-Z0-9_]*)\}\}")


def validate_module(module: PromptModule) -> PromptModule:
    body = module.body
    if not body.strip() or body.lstrip().startswith("---"):
        raise ValueError(f"{module.id}: expected a Markdown body without frontmatter")
    # Adjacent closing braces can be valid nested JSON. Only an unmatched opening
    # delimiter denotes a template expression.
    stripped = PLACEHOLDER.sub("", body)
    if any(token in stripped for token in ("{{", "{%", "{#")):
        raise ValueError(f"{module.id}: only simple variable substitution is supported")
    declared = module.inputs + module.untrusted_inputs
    if set(declared).intersection({"self", "prompt_id", "slot_id", "user_override", "adapter_override"}):
        raise ValueError(f"{module.id}: input conflicts with reserved assembly parameter")
    if len(set(declared)) != len(declared) or set(PLACEHOLDER.findall(body)) != set(declared):
        raise ValueError(f"{module.id}: declared inputs must match placeholders exactly")
    wrapped = module.trust_boundary == "untrusted_wrapper"
    if wrapped != bool(module.untrusted_inputs):
        raise ValueError(f"{module.id}: untrusted inputs require an untrusted wrapper")
    if wrapped and (module.role != "user_context"
                    or module.cache_tier not in (CacheTier.TURN, CacheTier.EXECUTION)):
        raise ValueError(f"{module.id}: untrusted content requires turn/execution user context")
    if module.kind != PromptKind.BEHAVIORAL and (module.dependencies or module.compatibility.excludes):
        raise ValueError(f"{module.id}: only behavioral prompts can declare profile constraints")
    return module
