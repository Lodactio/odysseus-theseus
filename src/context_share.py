"""Input budgets that grow with the model's context window.

Text put in front of the model (attachments, retrieved documents, transcripts,
fetched pages) used to be cut at fixed character counts chosen for a
128,000-token model. Here each budget is a share of the window instead, with
the old value as its floor: at 128,000 tokens the result is the old value,
larger windows get proportionally more, smaller or unknown windows keep the old
value.

Tool output that goes back to the model in an agent run follows
``src.tool_output_limit.tool_output_chars()`` instead; see
``tool_output_share_chars``.
"""
from __future__ import annotations

from src.tool_output_limit import CHARS_PER_TOKEN

# Window at which every budget equals its old fixed value.
REFERENCE_CONTEXT_TOKENS = 128_000


def share_at_reference(chars: int) -> float:
    """Share of the window that gives ``chars`` at the reference window."""
    return chars / (REFERENCE_CONTEXT_TOKENS * CHARS_PER_TOKEN)


def context_share_chars(context_tokens: int, share: float, floor: int) -> int:
    """``share`` of a ``context_tokens`` window, in characters, never below ``floor``.

    An unknown window (0 or invalid) gives ``floor``.
    """
    try:
        context_tokens = int(context_tokens or 0)
    except (TypeError, ValueError):
        context_tokens = 0
    return max(int(floor), int(context_tokens * share * CHARS_PER_TOKEN))


def scaled_chars(context_tokens: int, reference_chars: int) -> int:
    """``reference_chars`` at 128,000 tokens, scaled with the window, floored there."""
    return context_share_chars(context_tokens, share_at_reference(reference_chars), reference_chars)


def tool_output_share_chars(reference_chars: int) -> int:
    """A tool-side cap that scales with the run's tool output limit.

    Equals ``reference_chars`` when the tool output limit is what a
    128,000-token model gets, grows in proportion above that (a larger
    window or a larger ``tool_output_max_chars`` setting), and never drops
    below ``reference_chars``.
    """
    from src.tool_output_limit import scaled_tool_output_chars, tool_output_chars

    reference_limit = scaled_tool_output_chars(REFERENCE_CONTEXT_TOKENS)
    return max(int(reference_chars), int(reference_chars) * tool_output_chars() // reference_limit)


def model_context_tokens(endpoint_url: str | None, model: str | None) -> int:
    """The model's discovered context window, or 0 when it is not known.

    Budgets scale only off a window that was reported (endpoint, catalog,
    table or per-model override), never off the unknown_context_window
    fallback. Never raises.
    """
    if not endpoint_url or not model:
        return 0
    try:
        from src.model_context import budget_context_for_model

        return int(budget_context_for_model(endpoint_url, model) or 0)
    except Exception:
        return 0
