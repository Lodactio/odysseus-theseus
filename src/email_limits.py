"""Mail limits and timeouts shared by the web app, the background mail jobs
and the agent's mail server.

Each value has one definition here, so the copies cannot drift apart.

- Output budgets that depend on the model are settings (``src/settings.py``),
  clamped to ``RANGES``. ``POST /api/auth/settings`` uses the same table.
  ``email_summary_max_tokens`` and ``email_reply_max_tokens`` are read in
  ``routes/email/email_helpers.py``.
- Model timeouts are floors for the helpers in ``src/llm_timeouts.py``, so the
  timeout settings apply on top of them.
- Connection timeouts come from the environment.
"""

from __future__ import annotations

import os

# setting key -> (low, high); the upper bounds only stop typos.
RANGES = {
    "email_style_max_tokens": (64, 1_000_000),
    "email_classification_max_tokens": (64, 1_000_000),
    "email_calendar_max_tokens": (64, 1_000_000),
    "email_urgency_max_tokens": (64, 1_000_000),
    "email_signature_max_tokens": (64, 1_000_000),
}

# Shortest timeout of a summary or translation call, manual or scheduled.
SUMMARY_TIMEOUT_SECONDS = 240
# Shortest timeout of one urgency check, in the urgency task and the mail scan.
# A floor for ``quick_llm_timeout``: the check is a short verdict per message.
URGENCY_TIMEOUT_SECONDS = 30
# Shortest timeouts of one calendar extraction and one tags-and-spam call. A
# combined triage call gets the longer of the two.
CALENDAR_TIMEOUT_SECONDS = 75
CLASSIFICATION_TIMEOUT_SECONDS = 120
# Added to a scheduled calendar run's model time for reading mail and saving.
_CALENDAR_RUN_MARGIN_SECONDS = 30

# Unsubscribe scan: candidates returned by default and at most, and newest
# messages inspected, which keeps a synchronous scan within the request budget.
UNSUBSCRIBE_DEFAULT_LIMIT = 25
UNSUBSCRIBE_MAX_LIMIT = 500
UNSUBSCRIBE_MAX_SCAN = 500

# Mail server sockets.
SMTP_TIMEOUT_SECONDS = 30
_DEFAULT_IMAP_TIMEOUT_SECONDS = 30
_MIN_CONNECTION_TIMEOUT_SECONDS = 5
_MAX_CONNECTION_TIMEOUT_SECONDS = 300


def _bounded(key: str) -> int:
    from src.settings import DEFAULT_SETTINGS, get_setting

    default = int(DEFAULT_SETTINGS[key])
    try:
        value = int(get_setting(key, default))
    except Exception:
        return default
    low, high = RANGES[key]
    return max(low, min(value, high))


def style_max_tokens() -> int:
    """Answer budget for describing a writing style from sent mail."""
    return _bounded("email_style_max_tokens")


def classification_max_tokens() -> int:
    """Answer budget for tagging one message and judging whether it is spam."""
    return _bounded("email_classification_max_tokens")


def calendar_max_tokens() -> int:
    """Answer budget for extracting calendar events from one message."""
    return _bounded("email_calendar_max_tokens")


def urgency_max_tokens() -> int:
    """Answer budget for one urgency check."""
    return _bounded("email_urgency_max_tokens")


def signature_max_tokens() -> int:
    """Answer budget for finding one sender's signature."""
    return _bounded("email_signature_max_tokens")


def calendar_run_timeout(floor: float, url: str | None = None) -> float:
    """Time limit of one scheduled calendar extraction batch: ``floor``, or
    longer when one model call may take longer, so a slow model can finish at
    least one message. Finished messages are saved, so a batch that is cut
    short still makes progress."""
    from src.llm_timeouts import background_llm_timeout

    call = background_llm_timeout(max(CALENDAR_TIMEOUT_SECONDS, CLASSIFICATION_TIMEOUT_SECONDS), url)
    return max(floor, call + _CALENDAR_RUN_MARGIN_SECONDS)


def coerce_connection_timeout(raw: str | None, default: int = _DEFAULT_IMAP_TIMEOUT_SECONDS) -> int:
    """``raw`` in whole seconds, clamped; ``default`` when it is not a number."""
    try:
        value = int(float(raw)) if raw else default
    except (TypeError, ValueError, OverflowError):
        value = default
    return max(_MIN_CONNECTION_TIMEOUT_SECONDS, min(value, _MAX_CONNECTION_TIMEOUT_SECONDS))


def imap_timeout_seconds() -> int:
    """IMAP socket timeout for the web app and the agent."""
    return coerce_connection_timeout(os.environ.get("ODYSSEUS_IMAP_TIMEOUT_SECONDS"))


def agent_imap_timeout_seconds() -> int:
    """The shared IMAP timeout, unless the older agent-only
    ``EMAIL_SOCKET_TIMEOUT`` is set."""
    return coerce_connection_timeout(os.environ.get("EMAIL_SOCKET_TIMEOUT"), imap_timeout_seconds())


def agent_smtp_timeout_seconds() -> int:
    """The shared SMTP timeout, unless ``EMAIL_SOCKET_TIMEOUT`` is set."""
    return coerce_connection_timeout(os.environ.get("EMAIL_SOCKET_TIMEOUT"), SMTP_TIMEOUT_SECONDS)
