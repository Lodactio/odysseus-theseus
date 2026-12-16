"""Room for a reasoning model to think before it answers.

A reasoning model spends output tokens on thinking before the answer, and
``max_tokens`` limits both. A call that asks for a short answer (a title, a
yes/no check, a 128-token direct answer) can therefore come back empty: the
thinking used the whole budget. ``llm_core`` adds the
``reasoning_token_reserve`` setting on top of every positive budget unless
thinking is switched off in a way the provider honours, then fits the total to
the model's maximum output and the context that remains. A model that doesn't
think simply stops at its answer, so the extra room costs nothing.
"""
from __future__ import annotations

REASONING_RESERVE_SETTING = "reasoning_token_reserve"


def reasoning_token_reserve() -> int:
    """The ``reasoning_token_reserve`` setting; 0 turns the reserve off."""
    try:
        from src.settings import DEFAULT_SETTINGS, get_setting

        fallback = DEFAULT_SETTINGS[REASONING_RESERVE_SETTING]
        value = int(get_setting(REASONING_RESERVE_SETTING, fallback))
    except Exception:
        return 0
    return max(0, value)


def with_reasoning_reserve(max_tokens, *, thinking_off_honoured: bool = False):
    """``max_tokens`` plus the reserve, unless thinking is reliably off."""
    try:
        budget = int(max_tokens or 0)
    except (TypeError, ValueError):
        return max_tokens
    if budget <= 0 or thinking_off_honoured:
        return max_tokens
    return budget + reasoning_token_reserve()


# Output room kept free when a prompt is trimmed to fit the context window:
# the turn's answer budget plus the reasoning reserve, never less than the old
# fixed reserve and never more than this share of the window, so the prompt
# itself keeps room.
MIN_TRIM_OUTPUT_RESERVE_TOKENS = 512
DEFAULT_TRIM_ANSWER_TOKENS = 1024
MAX_TRIM_OUTPUT_RESERVE_SHARE = 0.25


def output_reserve_for_trim(max_tokens, context_length) -> int:
    """Tokens to keep free for the reply when trimming a prompt."""
    try:
        answer = int(max_tokens or 0)
    except (TypeError, ValueError):
        answer = 0
    if answer <= 0:
        answer = DEFAULT_TRIM_ANSWER_TOKENS
    wanted = answer + reasoning_token_reserve()
    try:
        ceiling = int(int(context_length or 0) * MAX_TRIM_OUTPUT_RESERVE_SHARE)
    except (TypeError, ValueError):
        ceiling = 0
    if ceiling > 0:
        wanted = min(wanted, ceiling)
    return max(MIN_TRIM_OUTPUT_RESERVE_TOKENS, wanted)
