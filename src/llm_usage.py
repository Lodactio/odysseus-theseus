"""Count the tokens a provider reports, for one piece of work.

``llm_call_async`` returns only text. Work that must account for its tokens
opens a collector; every model call made inside it, also from tasks it starts,
is added:

    with collect_usage() as usage:
        ...
    usage.to_dict()

Only counts the provider reported are added. A call without them is counted in
``calls_without_usage``, so a total is never silently too low. An answer from
the response cache is not a call.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import Any, Iterator, Mapping, Optional


@dataclass
class Usage:
    model_calls: int = 0
    calls_without_usage: int = 0
    # All input, including what was read from or written to the prompt cache.
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


_collector: ContextVar[Optional[Usage]] = ContextVar("llm_usage_collector", default=None)


@contextmanager
def collect_usage() -> Iterator[Usage]:
    usage = Usage()
    token = _collector.set(usage)
    try:
        yield usage
    finally:
        _collector.reset(token)


def _count(*values: Any) -> Optional[int]:
    """The first value that is a token count."""
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value == value and 0 <= value < 2**63:
            return int(value)
    return None


def record(response: Any) -> None:
    """Add one provider response, or a bare usage object, to the open collector."""
    usage = _collector.get()
    if usage is None:
        return
    usage.model_calls += 1
    body = response if isinstance(response, Mapping) else {}
    counts = body.get("usage") if isinstance(body.get("usage"), Mapping) else body
    details = counts.get("prompt_tokens_details") or counts.get("input_tokens_details") or {}
    if not isinstance(details, Mapping):
        details = {}

    total = _count(counts.get("prompt_tokens"), counts.get("prompt_eval_count"))
    plain = _count(counts.get("input_tokens"))
    output = _count(counts.get("completion_tokens"), counts.get("output_tokens"), counts.get("eval_count"))
    if total is None and plain is None and output is None:
        usage.calls_without_usage += 1
        return
    anthropic_read = _count(counts.get("cache_read_input_tokens"))
    anthropic_write = _count(counts.get("cache_creation_input_tokens"))
    read = _count(anthropic_read, details.get("cached_tokens"), counts.get("prompt_cache_hit_tokens")) or 0
    write = _count(anthropic_write, details.get("cache_write_tokens")) or 0
    if total is None:
        # Anthropic reports cached input beside input_tokens, not inside it.
        total = (plain or 0) + (anthropic_read or 0) + (anthropic_write or 0)
    usage.input_tokens += total
    usage.output_tokens += output or 0
    usage.cache_read_tokens += read
    usage.cache_write_tokens += write
