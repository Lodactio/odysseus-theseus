"""Delivery receipts for reminder occurrences (table ``reminder_deliveries``).

A provider's occurrence is claimed before it is sent and confirmed after:

* :func:`claim` inserts a ``sending`` row. The unique key on
  (owner, source, source_id, occurrence_key) means only one scan, in one
  process, wins; the others see the row and skip. A ``sending`` row older
  than the claim timeout (a crash mid-send) can be claimed again.
* :func:`confirm` marks it ``sent`` with the channel that carried it.
* :func:`release` deletes the claim after a failed send, so the next scan
  retries while the occurrence is still inside the catch-up window.

Rows older than ``reminder_receipt_retention_days`` are pruned.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.exc import IntegrityError

from core.database import ReminderDelivery, utcnow_naive

logger = logging.getLogger(__name__)

STATUS_SENDING = "sending"
STATUS_SENT = "sent"

RETENTION_KEY = "reminder_receipt_retention_days"
DEFAULT_RETENTION_DAYS = 30
RETENTION_RANGE = (1, 36_500)
CLAIM_TIMEOUT_KEY = "reminder_claim_timeout_seconds"
DEFAULT_CLAIM_TIMEOUT_SECONDS = 900
CLAIM_TIMEOUT_RANGE = (30, 86_400)


def _bounded(settings: Optional[dict], key: str, default: int, bounds) -> int:
    if settings is None:
        from src.settings import load_settings
        settings = load_settings()
    try:
        value = int(settings.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(bounds[0], min(value, bounds[1]))


def _owner_key(owner: Optional[str]) -> str:
    return (owner or "").strip()


def _find(db, owner, source, source_id, occurrence_key):
    return (db.query(ReminderDelivery)
            .filter(ReminderDelivery.owner == _owner_key(owner),
                    ReminderDelivery.source == source,
                    ReminderDelivery.source_id == str(source_id),
                    ReminderDelivery.occurrence_key == occurrence_key)
            .first())


def is_delivered(db, owner, source, source_id, occurrence_key) -> bool:
    row = _find(db, owner, source, source_id, occurrence_key)
    return row is not None and row.status == STATUS_SENT


def claim(db, owner, source, source_id, occurrence_key, *,
          now: Optional[datetime] = None, settings: Optional[dict] = None) -> Optional[int]:
    """Claim an occurrence for delivery; the receipt id, or None when another
    scan holds it or it was already sent. Commits."""
    now = now or utcnow_naive()
    row = ReminderDelivery(owner=_owner_key(owner), source=source, source_id=str(source_id),
                           occurrence_key=occurrence_key, status=STATUS_SENDING, created_at=now)
    db.add(row)
    try:
        db.commit()
        return row.id
    except IntegrityError:
        db.rollback()
    existing = _find(db, owner, source, source_id, occurrence_key)
    if existing is None or existing.status == STATUS_SENT:
        return None
    stale_before = now - timedelta(seconds=_bounded(settings, CLAIM_TIMEOUT_KEY,
                                                    DEFAULT_CLAIM_TIMEOUT_SECONDS, CLAIM_TIMEOUT_RANGE))
    if existing.created_at and existing.created_at > stale_before:
        return None
    # A claim left behind by a crash: take it over, conditionally, so two
    # scans cannot both take the same stale row.
    taken = (db.query(ReminderDelivery)
             .filter(ReminderDelivery.id == existing.id,
                     ReminderDelivery.status == STATUS_SENDING,
                     ReminderDelivery.created_at == existing.created_at)
             .update({ReminderDelivery.created_at: now}, synchronize_session=False))
    db.commit()
    return existing.id if taken == 1 else None


def confirm(db, receipt_id: int, channel: Optional[str], *, now: Optional[datetime] = None) -> None:
    db.query(ReminderDelivery).filter(ReminderDelivery.id == receipt_id).update(
        {ReminderDelivery.status: STATUS_SENT, ReminderDelivery.channel: channel,
         ReminderDelivery.delivered_at: now or utcnow_naive()},
        synchronize_session=False)
    db.commit()


def release(db, receipt_id: int) -> None:
    db.query(ReminderDelivery).filter(ReminderDelivery.id == receipt_id,
                                      ReminderDelivery.status == STATUS_SENDING).delete(synchronize_session=False)
    db.commit()


def prune(db, *, now: Optional[datetime] = None, settings: Optional[dict] = None) -> int:
    now = now or utcnow_naive()
    days = _bounded(settings, RETENTION_KEY, DEFAULT_RETENTION_DAYS, RETENTION_RANGE)
    removed = (db.query(ReminderDelivery)
               .filter(ReminderDelivery.created_at < now - timedelta(days=days))
               .delete(synchronize_session=False))
    db.commit()
    return removed
