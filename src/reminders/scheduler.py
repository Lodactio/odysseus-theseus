"""The shared reminder scheduler.

Apps keep their own data and rules and register a :class:`Provider` that
answers one question: which of this owner's reminders fall due in a window.
The scheduler asks every provider on each scan, claims each occurrence in
the receipts table (src/reminders/receipts.py), renders it at fire time,
sends it through src/reminders/delivery.py and confirms the receipt.

Providers:

* calendar events (src/calendar_reminders.py): every occurrence of an event
  with a reminder, computed from the series when the scan reaches it, so
  only the next one is ever pending and nothing is written ahead of time;
* email reply reminders (src/email_reply_reminders.py), stored on the
  message;
* notes keep their own scanner (src.builtin_actions.action_ping_notes),
  which this scheduler runs first: a note's repeat and completion rules and
  its delivery history stay with the notes app.

The scan window is ``[now - reminder_catchup_minutes, now + lead]``. The lead
is one and a half scan intervals (``reminder_scan_interval_seconds``), so a
reminder due between two scans goes out on the earlier one rather than late.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

SCAN_INTERVAL_KEY = "reminder_scan_interval_seconds"
DEFAULT_SCAN_INTERVAL_SECONDS = 60
SCAN_INTERVAL_RANGE = (10, 3600)
UPCOMING_HORIZON_DAYS = 7
UPCOMING_MAX = 200  # a guard on the size of one /api/reminders/upcoming answer


@dataclass
class Occurrence:
    """One due reminder from a provider. `fire_at` is aware UTC."""
    source: str
    source_id: str
    occurrence_key: str
    owner: str
    fire_at: datetime
    title: str
    body: str = ""
    link: Optional[str] = None
    data: dict = field(default_factory=dict)

    @property
    def dedupe_key(self) -> str:
        return f"{self.source}:{self.source_id}:{self.occurrence_key}"


class Provider:
    """What an app implements to remind through the shared service."""
    source = ""

    def owners(self, db) -> Iterable[str]:
        return ()

    def occurrences(self, db, owner: str, start: datetime, end: datetime) -> List[Occurrence]:
        raise NotImplementedError

    def render(self, db, occ: Occurrence, now: datetime) -> Tuple[str, str]:
        return occ.title, occ.body

    def skip_reason(self, db, occ: Occurrence) -> Optional[str]:
        """Why a due occurrence should not go out after all (None = send it)."""
        return None

    def delivered(self, db, occ: Occurrence, now: datetime) -> None:
        return None


_PROVIDERS: Dict[str, Provider] = {}
_BUILTINS_LOADED = False


def register(provider: Provider) -> Provider:
    _PROVIDERS[provider.source] = provider
    return provider


# Import statements, not names passed to __import__: PyInstaller packs only the
# modules it can see being imported (tests/test_packaged_imports.py).
def _load_calendar_reminders() -> None:
    import src.calendar_reminders  # noqa: F401


def _load_email_reply_reminders() -> None:
    import src.email_reply_reminders  # noqa: F401


def providers() -> List[Provider]:
    global _BUILTINS_LOADED
    if not _BUILTINS_LOADED:
        _BUILTINS_LOADED = True
        # Each app's provider registers itself on import.
        for load in (_load_calendar_reminders, _load_email_reply_reminders):
            try:
                load()
            except Exception:
                logger.exception("reminder provider failed to load (%s)", load.__name__)
    return list(_PROVIDERS.values())


def scan_interval_seconds(settings: Optional[dict] = None) -> int:
    if settings is None:
        from src.settings import load_settings
        settings = load_settings()
    try:
        value = int(settings.get(SCAN_INTERVAL_KEY, DEFAULT_SCAN_INTERVAL_SECONDS))
    except (TypeError, ValueError):
        value = DEFAULT_SCAN_INTERVAL_SECONDS
    return max(SCAN_INTERVAL_RANGE[0], min(value, SCAN_INTERVAL_RANGE[1]))


def scan_window(now: datetime, settings: dict) -> Tuple[datetime, datetime]:
    from src.builtin_actions import reminder_catchup_minutes
    lead = timedelta(seconds=scan_interval_seconds(settings) * 1.5)
    late = timedelta(minutes=reminder_catchup_minutes(settings))
    return now - max(late, lead), now + lead


def allow_null_owner() -> bool:
    """Legacy rows without an owner belong to the single user: they join a
    scan only when accounts are off or not set up (as notes do)."""
    try:
        from core.auth import AuthManager
        from src.owner_identity import auth_disabled
        return auth_disabled() or not AuthManager().is_configured
    except Exception:
        return False


def owner_clause(column, owner: Optional[str]):
    """SQL filter for `owner`'s rows (None = no filter: the single-user scan)."""
    if not owner:
        return None
    if allow_null_owner():
        return (column == owner) | column.is_(None) | (column == "")
    return column == owner


def known_owners(db) -> set:
    owners = set()
    for provider in providers():
        try:
            owners.update(o for o in provider.owners(db) if o)
        except Exception:
            logger.warning("reminder provider %s could not list owners", provider.source, exc_info=True)
    return owners


async def scan_providers(owner: str, *, now: Optional[datetime] = None,
                         settings: Optional[dict] = None) -> List[str]:
    """Deliver every provider occurrence due for `owner` now; their titles."""
    from core.database import SessionLocal
    from src.reminders import receipts
    from src.reminders.delivery import delivered_on_channel, dispatch_reminder
    if settings is None:
        from src.settings import load_settings
        settings = load_settings()
    now = now or datetime.now(timezone.utc)
    start, end = scan_window(now, settings)
    channel = settings.get("reminder_channel", "browser")
    sent: List[str] = []
    db = SessionLocal()
    try:
        for provider in providers():
            try:
                due = provider.occurrences(db, owner, start, end)
            except Exception:
                logger.warning("reminder provider %s failed to list occurrences", provider.source, exc_info=True)
                db.rollback()
                continue
            for occ in sorted(due, key=lambda o: o.fire_at):
                if receipts.is_delivered(db, occ.owner, occ.source, occ.source_id, occ.occurrence_key):
                    continue
                reason = provider.skip_reason(db, occ)
                if reason:
                    receipt = receipts.claim(db, occ.owner, occ.source, occ.source_id, occ.occurrence_key,
                                             now=now.astimezone(timezone.utc).replace(tzinfo=None), settings=settings)
                    if receipt is not None:
                        receipts.confirm(db, receipt, f"skipped:{reason}"[:60])
                        provider.delivered(db, occ, now)
                    continue
                receipt = receipts.claim(db, occ.owner, occ.source, occ.source_id, occ.occurrence_key,
                                         now=now.astimezone(timezone.utc).replace(tzinfo=None), settings=settings)
                if receipt is None:
                    continue
                try:
                    title, body = provider.render(db, occ, now)
                    result = await dispatch_reminder(
                        title=title, note_body=body, note_id=occ.dedupe_key,
                        owner=occ.owner or owner or "", queue_browser=True,
                    )
                except Exception:
                    logger.warning("reminder %s: delivery raised", occ.dedupe_key, exc_info=True)
                    result = {}
                if result.get("skipped") or delivered_on_channel(result, channel):
                    receipts.confirm(db, receipt, channel)
                    try:
                        provider.delivered(db, occ, now)
                    except Exception:
                        db.rollback()
                        logger.warning("reminder %s: provider follow-up failed", occ.dedupe_key, exc_info=True)
                    if not result.get("skipped"):
                        sent.append(title)
                else:
                    receipts.release(db, receipt)
                    logger.warning("reminder %s: %s delivery failed", occ.dedupe_key, channel)
        return sent
    finally:
        db.close()


async def run_scan(owner: str, *, now: Optional[datetime] = None) -> List[str]:
    """One scan for `owner`: the notes scanner, then every provider."""
    from src.builtin_actions import TaskNoop, action_ping_notes
    try:
        await action_ping_notes(owner=owner)
    except TaskNoop:
        pass
    except Exception:
        logger.warning("note reminder scan failed for owner=%r", owner, exc_info=True)
    return await scan_providers(owner, now=now)


def prune_receipts() -> int:
    from core.database import SessionLocal
    from src.reminders import receipts
    db = SessionLocal()
    try:
        return receipts.prune(db)
    except Exception:
        db.rollback()
        logger.warning("reminder receipt pruning failed", exc_info=True)
        return 0
    finally:
        db.close()


def upcoming(owner: Optional[str], *, now: Optional[datetime] = None, days: int = UPCOMING_HORIZON_DAYS,
             limit: int = UPCOMING_MAX) -> List[dict]:
    """The owner's provider reminders due in the next `days`, soonest first."""
    from core.database import SessionLocal
    now = now or datetime.now(timezone.utc)
    out: List[Occurrence] = []
    db = SessionLocal()
    try:
        for provider in providers():
            try:
                out.extend(provider.occurrences(db, owner or "", now, now + timedelta(days=days)))
            except Exception:
                db.rollback()
                logger.warning("reminder provider %s failed to list occurrences", provider.source, exc_info=True)
    finally:
        db.close()
    out.sort(key=lambda o: o.fire_at)
    return [{
        "source": o.source,
        "source_id": o.source_id,
        "occurrence": o.occurrence_key,
        "fire_at": o.fire_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "title": o.title,
        "link": o.link,
    } for o in out[:limit]]
