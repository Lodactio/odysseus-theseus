"""How much tool output is sent back to the model in one result.

The limit follows the model in use. A run sets it once from the model's
context window (``bind_tool_output_limit``), and every tool that trims its
output reads it with ``tool_output_chars()``. The ``tool_output_max_chars``
setting overrides the scaled value; 0 means scale with the model.

Outside an agent run (background follow-ups, scripts, tests) the limit is
``MAX_OUTPUT_CHARS``, the value every tool used before it was scaled.
"""
from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Optional

from src.constants import MAX_OUTPUT_CHARS

# Setting key: explicit character cap, or 0 to scale with the model.
TOOL_OUTPUT_SETTING_KEY = "tool_output_max_chars"
# Share of the model's context window one tool result may take, and the
# characters-per-token ratio used to turn that share into characters.
# 2% of a 128k window is about 10,000 characters, the old fixed cap.
TOOL_OUTPUT_CONTEXT_SHARE = 0.02
CHARS_PER_TOKEN = 4
# Scaling never goes below the old fixed cap, so small models keep what
# they had. An explicit setting can still go lower.
MIN_SCALED_TOOL_OUTPUT_CHARS = MAX_OUTPUT_CHARS
# An explicit setting below this would hide almost every result.
MIN_EXPLICIT_TOOL_OUTPUT_CHARS = 1000

_limit: ContextVar[Optional[int]] = ContextVar("tool_output_chars", default=None)


def configured_tool_output_chars() -> int:
    """The explicit cap from settings, or 0 when the cap scales with the model."""
    try:
        from src.settings import get_setting

        value = int(get_setting(TOOL_OUTPUT_SETTING_KEY, 0) or 0)
    except Exception:
        return 0
    if value <= 0:
        return 0
    return max(MIN_EXPLICIT_TOOL_OUTPUT_CHARS, value)


def scaled_tool_output_chars(context_tokens: int) -> int:
    """Tool output cap for a model with ``context_tokens`` of context."""
    try:
        context_tokens = int(context_tokens or 0)
    except (TypeError, ValueError):
        context_tokens = 0
    scaled = int(context_tokens * TOOL_OUTPUT_CONTEXT_SHARE * CHARS_PER_TOKEN)
    return max(MIN_SCALED_TOOL_OUTPUT_CHARS, scaled)


def resolve_tool_output_chars(context_tokens: int) -> int:
    explicit = configured_tool_output_chars()
    if explicit:
        return explicit
    return scaled_tool_output_chars(context_tokens)


def bind_tool_output_limit(context_tokens: int) -> Token:
    """Set the cap for the current run; returns a token for ``reset``."""
    return _limit.set(resolve_tool_output_chars(context_tokens))


def reset_tool_output_limit(token: Token) -> None:
    try:
        _limit.reset(token)
    except ValueError:
        # Reset from another context (e.g. a generator closed elsewhere).
        _limit.set(None)


def tool_output_chars() -> int:
    """The cap in force: the run's bound value, else settings, else the default."""
    bound = _limit.get()
    if bound:
        return bound
    return configured_tool_output_chars() or MAX_OUTPUT_CHARS
