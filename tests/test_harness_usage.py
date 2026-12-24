"""Harness usage snapshot: per-model usage, cache tokens, cumulative deltas."""
import math

from src.harness.usage import (
    CumulativeUsageTracker,
    ModelUsage,
    UsageSnapshot,
    usage_from_provider,
)


def test_reads_anthropic_and_openai_usage_shapes():
    anthropic = usage_from_provider({
        "input_tokens": 100, "output_tokens": 20,
        "cache_read_input_tokens": 80, "cache_creation_input_tokens": 10,
    })
    assert (anthropic.input_tokens, anthropic.output_tokens, anthropic.cache_read_tokens, anthropic.cache_write_tokens, anthropic.requests) == (190, 20, 80, 10, 1)
    openai = usage_from_provider({
        "prompt_tokens": 50, "completion_tokens": 7,
        "prompt_tokens_details": {"cached_tokens": 40},
        "completion_tokens_details": {"reasoning_tokens": 3},
    })
    assert (openai.input_tokens, openai.output_tokens, openai.cache_read_tokens, openai.reasoning_tokens) == (50, 7, 40, 3)


def test_malformed_counts_are_absent_and_cost_needs_currency():
    usage = ModelUsage(input_tokens=-5, output_tokens=True, cache_read_tokens=math.inf, reasoning_tokens=2.5, cost=0.4)
    assert (usage.input_tokens, usage.output_tokens, usage.cache_read_tokens, usage.reasoning_tokens) == (0, 0, 0, 0)
    assert usage.cost is None
    assert ModelUsage(cost=0.4, currency="usd").currency == "USD"


def test_costs_in_different_currencies_do_not_add():
    total = ModelUsage(cost=1.0, currency="USD") + ModelUsage(cost=2.0, currency="EUR")
    assert total.cost is None
    assert (ModelUsage(cost=1.0, currency="USD") + ModelUsage(cost=0.5, currency="USD")).cost == 1.5


def test_snapshot_keeps_per_model_and_served_model():
    snap = UsageSnapshot(requested_model="alias")
    snap = snap.add("model-a", ModelUsage(input_tokens=10, requests=1), served_model="model-a-2026")
    snap = snap.add("model-b", ModelUsage(input_tokens=5, cache_read_tokens=4, requests=1))
    assert set(snap.per_model) == {"model-a", "model-b"}
    assert snap.served_model == "model-b"
    assert snap.total.input_tokens == 15 and snap.total.requests == 2
    assert snap.context_tokens is None and snap.context_window is None


def test_cumulative_counters_become_deltas():
    tracker = CumulativeUsageTracker()
    first = tracker.observe("m", ModelUsage(input_tokens=100, output_tokens=10, requests=1))
    assert first.usage.input_tokens == 100 and not first.reset
    second = tracker.observe("m", ModelUsage(input_tokens=250, output_tokens=30, requests=2, cost=0.2, currency="USD"))
    assert (second.usage.input_tokens, second.usage.output_tokens, second.usage.requests) == (150, 20, 1)
    assert second.usage.cost == 0.2
    third = tracker.observe("m", ModelUsage(input_tokens=300, output_tokens=30, requests=3, cost=0.5, currency="USD"))
    assert math.isclose(third.usage.cost, 0.3)


def test_counter_reset_is_detected_and_bumps_epoch():
    tracker = CumulativeUsageTracker()
    snap = UsageSnapshot()
    snap = tracker.apply(snap, "m", ModelUsage(input_tokens=500, requests=4))
    snap = tracker.apply(snap, "m", ModelUsage(input_tokens=600, requests=5))
    # Upstream restarted: counters went down. The new reading is the delta.
    snap = tracker.apply(snap, "m", ModelUsage(input_tokens=40, requests=1))
    assert snap.epoch == 1
    assert tracker.resets == 1
    assert snap.per_model["m"].input_tokens == 640
    assert snap.per_model["m"].requests == 6


def test_models_are_tracked_independently():
    tracker = CumulativeUsageTracker()
    tracker.observe("a", ModelUsage(input_tokens=100))
    delta = tracker.observe("b", ModelUsage(input_tokens=30))
    assert delta.usage.input_tokens == 30 and not delta.reset


def test_snapshot_unknown_fields_round_trip():
    raw = {
        "per_model": {"m": {"input_tokens": 1, "output_tokens": 2, "cache_read_tokens": 0, "cache_write_tokens": 0,
                            "reasoning_tokens": 0, "requests": 1, "cost": 0.1, "currency": "USD", "tier": "batch"}},
        "served_model": "m", "requested_model": "m", "context_tokens": 12, "context_window": 200,
        "epoch": 2, "rate_limits": {"primary": 0.5},
    }
    assert UsageSnapshot.from_dict(raw).to_dict() == raw
