"""Usage snapshot per harness session (H20).

A harness session reports a :class:`UsageSnapshot`: totals for the session,
broken down per model, with prompt-cache read and write tokens and the model
the provider actually served (which can differ from the one requested, for
example after an endpoint fallback or a router alias).

Many harnesses and providers report *cumulative* counters (the total so far)
rather than per-request amounts. :class:`CumulativeUsageTracker` turns those
into deltas and detects a reset: when any counter goes down, the upstream
counter restarted (a new native session, a process restart, a compaction that
rebuilt the session), so the new reading is itself the delta and the epoch is
bumped. Without reset detection a restart would produce negative usage or,
worse, be silently clamped and lose the new session's first requests.

Counts are non-negative integers; malformed values (booleans, negatives,
non-finite or fractional floats, strings) are treated as absent, matching
``src/llm_core.py::_normalize_usage_counts``. Cost is kept only when it comes
with a currency, so amounts in different units are never added together.

``input_tokens`` is always the full input, cached tokens included, whatever the
provider's own meaning; ``cache_read_tokens`` and ``cache_write_tokens`` say how
much of it was read from or written to the prompt cache.

Wire compatibility (E37): ``to_dict``/``from_dict`` preserve unknown fields.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import math
from types import MappingProxyType
from typing import Any, Mapping, Optional

COUNTER_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "requests",
)


def _count(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and math.isfinite(value) and value.is_integer() and value >= 0:
        return int(value)
    return None


def _cost(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else None


@dataclass(frozen=True)
class ModelUsage:
    """Usage attributed to one served model."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    requests: int = 0
    cost: Optional[float] = None
    currency: str = ""
    # True when any count came from an estimate rather than the provider.
    estimated: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in COUNTER_FIELDS:
            value = _count(getattr(self, name))
            object.__setattr__(self, name, value if value is not None else 0)
        cost = _cost(self.cost)
        currency = str(self.currency or "").strip().upper()
        if cost is None or not currency:
            cost, currency = None, ""
        object.__setattr__(self, "cost", cost)
        object.__setattr__(self, "currency", currency)
        object.__setattr__(self, "extra", MappingProxyType(dict(self.extra)))

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: "ModelUsage") -> "ModelUsage":
        if not isinstance(other, ModelUsage):
            return NotImplemented
        if self.cost is not None and other.cost is not None and self.currency == other.currency:
            cost, currency = self.cost + other.cost, self.currency
        elif other.cost is None:
            cost, currency = self.cost, self.currency
        elif self.cost is None:
            cost, currency = other.cost, other.currency
        else:
            # Different currencies never add up; keep neither.
            cost, currency = None, ""
        counts = {n: getattr(self, n) + getattr(other, n) for n in COUNTER_FIELDS}
        merged_extra = dict(self.extra)
        merged_extra.update(other.extra)
        return ModelUsage(
            **counts, cost=cost, currency=currency,
            estimated=self.estimated or other.estimated, extra=merged_extra,
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = dict(self.extra)
        out.update({n: getattr(self, n) for n in COUNTER_FIELDS})
        if self.cost is not None:
            out["cost"] = self.cost
            out["currency"] = self.currency
        if self.estimated:
            out["estimated"] = True
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ModelUsage":
        known = set(COUNTER_FIELDS) | {"cost", "currency", "estimated"}
        return cls(
            **{n: raw.get(n, 0) for n in COUNTER_FIELDS},
            cost=raw.get("cost"),
            currency=str(raw.get("currency") or ""),
            estimated=raw.get("estimated") is True,
            extra={k: v for k, v in raw.items() if k not in known},
        )


def cache_counts_from_provider(raw: Mapping[str, Any]) -> tuple[Optional[int], Optional[int]]:
    """(cache read, cache write) tokens in one provider ``usage`` object.

    ``None`` means the provider did not report the count, which is not the
    same as a reported zero.
    """
    if not isinstance(raw, Mapping):
        return None, None
    details: Mapping[str, Any] = {}
    # Chat Completions and Responses name the same object differently.
    for name in ("prompt_tokens_details", "input_tokens_details"):
        if isinstance(raw.get(name), Mapping):
            details = raw[name]
            break

    def first(*values: Any) -> Optional[int]:
        return next((c for c in map(_count, values) if c is not None), None)

    return (
        first(raw.get("cache_read_input_tokens"), raw.get("cache_read_tokens"), details.get("cached_tokens")),
        first(raw.get("cache_creation_input_tokens"), raw.get("cache_write_tokens"), details.get("cache_write_tokens")),
    )


def cached_tokens_outside_input(raw: Mapping[str, Any]) -> int:
    """Cached tokens that the provider's own input count leaves out.

    Anthropic's ``input_tokens`` counts only tokens neither read from nor
    written to the cache. OpenAI-style totals already include them, even when
    a gateway such as LiteLLM repeats Anthropic's cache fields beside
    ``prompt_tokens``.
    """
    if not isinstance(raw, Mapping) or "prompt_tokens" in raw:
        return 0
    return (_count(raw.get("cache_read_input_tokens")) or 0) + (
        _count(raw.get("cache_creation_input_tokens")) or 0
    )


def usage_from_provider(raw: Mapping[str, Any], *, estimated: bool = False) -> ModelUsage:
    """Read one provider ``usage`` object (Anthropic or OpenAI-compatible shape).

    Anthropic: ``input_tokens``, ``output_tokens``, ``cache_read_input_tokens``,
    ``cache_creation_input_tokens``. OpenAI: ``prompt_tokens``,
    ``completion_tokens``, ``prompt_tokens_details.cached_tokens``,
    ``completion_tokens_details.reasoning_tokens``. Counts one request.
    The result's ``input_tokens`` includes cached tokens for both shapes.
    """
    raw = raw if isinstance(raw, Mapping) else {}

    def first(*names: str) -> int:
        for name in names:
            value = _count(raw.get(name))
            if value is not None:
                return value
        return 0

    completion_details = raw.get("completion_tokens_details")
    completion_details = completion_details if isinstance(completion_details, Mapping) else {}
    cache_read, cache_write = cache_counts_from_provider(raw)
    reasoning = first("reasoning_tokens") or (
        _count(completion_details.get("reasoning_tokens")) or 0
    )
    return ModelUsage(
        input_tokens=first("input_tokens", "prompt_tokens") + cached_tokens_outside_input(raw),
        output_tokens=first("output_tokens", "completion_tokens"),
        cache_read_tokens=cache_read or 0,
        cache_write_tokens=cache_write or 0,
        reasoning_tokens=reasoning,
        requests=1,
        cost=raw.get("cost"),
        currency=str(raw.get("currency") or ""),
        estimated=estimated,
    )


@dataclass(frozen=True)
class UsageSnapshot:
    """Usage of one harness session so far."""

    per_model: Mapping[str, ModelUsage] = field(default_factory=dict)
    # The model the provider reported serving most recently, and the one asked for.
    served_model: str = ""
    requested_model: str = ""
    # Current context occupancy and window, when the harness knows them.
    # ``None`` means unknown, never zero.
    context_tokens: Optional[int] = None
    context_window: Optional[int] = None
    # Bumped each time a cumulative upstream counter was seen to reset.
    epoch: int = 0
    extra: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "per_model", MappingProxyType(dict(self.per_model)))
        object.__setattr__(self, "extra", MappingProxyType(dict(self.extra)))
        object.__setattr__(self, "context_tokens", _count(self.context_tokens))
        window = _count(self.context_window)
        object.__setattr__(self, "context_window", window if window else None)

    @property
    def total(self) -> ModelUsage:
        result = ModelUsage()
        for usage in self.per_model.values():
            result = result + usage
        return result

    def add(self, model: str, usage: ModelUsage, *, served_model: str = "") -> "UsageSnapshot":
        """A new snapshot with ``usage`` (a delta) added under ``model``."""
        key = str(model or served_model or "")
        per_model = dict(self.per_model)
        per_model[key] = per_model.get(key, ModelUsage()) + usage
        return replace(self, per_model=per_model, served_model=served_model or key or self.served_model)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = dict(self.extra)
        out.update({
            "per_model": {m: u.to_dict() for m, u in self.per_model.items()},
            "served_model": self.served_model,
            "requested_model": self.requested_model,
            "context_tokens": self.context_tokens,
            "context_window": self.context_window,
            "epoch": self.epoch,
        })
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "UsageSnapshot":
        known = {"per_model", "served_model", "requested_model", "context_tokens", "context_window", "epoch"}
        per_model_raw = raw.get("per_model")
        per_model = {
            str(m): ModelUsage.from_dict(u)
            for m, u in (per_model_raw.items() if isinstance(per_model_raw, Mapping) else ())
            if isinstance(u, Mapping)
        }
        return cls(
            per_model=per_model,
            served_model=str(raw.get("served_model") or ""),
            requested_model=str(raw.get("requested_model") or ""),
            context_tokens=raw.get("context_tokens"),
            context_window=raw.get("context_window"),
            epoch=_count(raw.get("epoch")) or 0,
            extra={k: v for k, v in raw.items() if k not in known},
        )


@dataclass(frozen=True)
class UsageDelta:
    usage: ModelUsage
    reset: bool


class CumulativeUsageTracker:
    """Converts cumulative usage readings into deltas, per model.

    ``observe(model, cumulative)`` returns the usage since the previous
    reading for that model. If any counter went down, the upstream counter
    reset: the whole new reading is the delta and ``reset`` is true. Cost is
    treated the same way (a lower cumulative cost is a reset).
    """

    def __init__(self) -> None:
        self._last: dict[str, ModelUsage] = {}
        self.resets = 0

    def observe(self, model: str, cumulative: ModelUsage) -> UsageDelta:
        key = str(model or "")
        previous = self._last.get(key)
        self._last[key] = cumulative
        if previous is None:
            return UsageDelta(cumulative, reset=False)
        went_down = any(getattr(cumulative, n) < getattr(previous, n) for n in COUNTER_FIELDS)
        if (
            not went_down
            and cumulative.cost is not None
            and previous.cost is not None
            and cumulative.currency == previous.currency
            and cumulative.cost < previous.cost
        ):
            went_down = True
        if went_down:
            self.resets += 1
            return UsageDelta(cumulative, reset=True)
        cost: Optional[float] = None
        currency = ""
        if cumulative.cost is not None:
            if previous.cost is None:
                cost, currency = cumulative.cost, cumulative.currency
            elif previous.currency == cumulative.currency:
                cost, currency = cumulative.cost - previous.cost, cumulative.currency
        delta = ModelUsage(
            **{n: getattr(cumulative, n) - getattr(previous, n) for n in COUNTER_FIELDS},
            cost=cost,
            currency=currency,
            estimated=cumulative.estimated,
            extra=cumulative.extra,
        )
        return UsageDelta(delta, reset=False)

    def apply(self, snapshot: UsageSnapshot, model: str, cumulative: ModelUsage, *, served_model: str = "") -> UsageSnapshot:
        """Fold one cumulative reading into ``snapshot``; bumps the epoch on reset."""
        delta = self.observe(model, cumulative)
        updated = snapshot.add(model, delta.usage, served_model=served_model)
        if delta.reset:
            updated = replace(updated, epoch=snapshot.epoch + 1)
        return updated
