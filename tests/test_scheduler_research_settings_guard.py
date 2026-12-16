"""Guarded resolution of research settings (#5049).

Scheduled research used to read ``research_max_tokens`` /
``research_extraction_timeout_seconds`` / ``research_extraction_concurrency``
with bare ``int()`` casts. A hand-edited value like
``{"research_max_tokens": "invalid"}`` raised inside
``TaskScheduler._execute_research_task`` and killed every scheduled research
run until settings.json was fixed by hand.

Scheduled research now shares ``research_handler.resolve_research_settings``
with chat and panel research (S8), so that helper must fall back to the
documented defaults (16384 / 90 / 3) for unusable input while preserving
valid values (numeric strings still parse).
"""

from __future__ import annotations

import json

import pytest

import src.settings as settings_mod
from src.research_handler import resolve_research_settings


@pytest.fixture
def use_settings(monkeypatch):
    def _apply(values):
        monkeypatch.setattr(
            settings_mod, "get_setting", lambda key, default=None: values.get(key, default)
        )

    return _apply


def _triple():
    resolved = resolve_research_settings()
    return (
        resolved["max_report_tokens"],
        resolved["extraction_timeout"],
        resolved["extraction_concurrency"],
    )


def test_non_numeric_values_fall_back_to_documented_defaults(use_settings):
    use_settings(
        {
            "research_max_tokens": "invalid",
            "research_extraction_timeout_seconds": "bogus",
            "research_extraction_concurrency": "not-a-number",
        }
    )
    assert _triple() == (16384, 90, 3)


def test_none_values_fall_back_to_documented_defaults(use_settings):
    use_settings(
        {
            "research_max_tokens": None,
            "research_extraction_timeout_seconds": None,
            "research_extraction_concurrency": None,
        }
    )
    assert _triple() == (16384, 90, 3)


def test_numeric_strings_still_parse(use_settings):
    use_settings(
        {
            "research_max_tokens": "4096",
            "research_extraction_timeout_seconds": "45",
            "research_extraction_concurrency": "2",
        }
    )
    assert _triple() == (4096, 45, 2)


def test_missing_keys_keep_documented_defaults(use_settings):
    use_settings({})
    assert _triple() == (16384, 90, 3)


def test_valid_ints_pass_through(use_settings):
    use_settings(
        {
            "research_max_tokens": 2048,
            "research_extraction_timeout_seconds": 120,
            "research_extraction_concurrency": 6,
        }
    )
    assert _triple() == (2048, 120, 6)


def test_non_finite_json_numbers_fall_back_individually(use_settings):
    """JSON exponent overflow produces infinity, which int() cannot convert."""
    keys = (
        "research_max_tokens",
        "research_extraction_timeout_seconds",
        "research_extraction_concurrency",
    )
    valid = (4096, 45, 2)
    defaults = (16384, 90, 3)

    for non_finite in (json.loads("1e309"), json.loads("-1e309")):
        for index, key in enumerate(keys):
            values = dict(zip(keys, valid))
            values[key] = non_finite
            expected = list(valid)
            expected[index] = defaults[index]
            use_settings(values)
            assert _triple() == tuple(expected)
