"""Calendar limits read from settings (``src/settings.py``).

Each reader returns the setting clamped to its range, and the default from
``DEFAULT_SETTINGS`` when the stored value is missing or not a number. The
ranges match the validation in ``POST /api/settings``
(``routes/auth_routes.py``); their upper bounds only stop typos.
"""

from __future__ import annotations

# setting key -> (low, high)
RANGES = {
    # CalDAV pull window, days before and after today (src/caldav_sync.py).
    "caldav_sync_lookback_days": (0, 3650),
    "caldav_sync_lookahead_days": (1, 3650),
    # Most occurrences one recurring event expands to in a listed range.
    "calendar_rrule_expansion_limit": (1, 100_000),
    # The CalDAV connection test request (routes/calendar_routes.py).
    "caldav_timeout_seconds": (1, 300),
    # Natural-language event parsing ("quick add") model call.
    "calendar_event_parse_timeout_seconds": (1, 3600),
    "calendar_event_parse_max_tokens": (64, 1_000_000),
}


def _bounded(key: str) -> int:
    from src.settings import DEFAULT_SETTINGS, get_setting

    default = int(DEFAULT_SETTINGS[key])
    try:
        value = int(get_setting(key, default))
    except (TypeError, ValueError):
        value = default
    except Exception:
        return default
    low, high = RANGES[key]
    return max(low, min(value, high))


def caldav_sync_window_days() -> tuple[int, int]:
    """(days back, days ahead) a CalDAV pull asks the server for."""
    return _bounded("caldav_sync_lookback_days"), _bounded("caldav_sync_lookahead_days")


def rrule_expansion_limit() -> int:
    return _bounded("calendar_rrule_expansion_limit")


def caldav_timeout_seconds() -> int:
    return _bounded("caldav_timeout_seconds")


def event_parse_timeout_seconds() -> int:
    return _bounded("calendar_event_parse_timeout_seconds")


def event_parse_max_tokens() -> int:
    """Answer budget of the quick-add parse. llm_core lowers it to the model's
    reported maximum output and adds the reasoning reserve."""
    return _bounded("calendar_event_parse_max_tokens")
