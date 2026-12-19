"""The shared reminder service: receipts, the scheduler and its providers.

Calendar events and email "remind me to reply" deliver through
src/reminders/ without writing notes. These pin:

* a receipt claims an occurrence once, retries after a failed send, and
  takes over a claim a crash left behind;
* a calendar event's reminder fires once, from the event's own
  `reminder_minutes`, and each occurrence of a recurring event reminds in
  turn, with only the occurrence inside the scan window due;
* a floating event is read in the owner's zone;
* an email reply reminder fires once, is skipped when the message was
  answered, and never writes a note.
"""

import sys
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.helpers.import_state import clear_fake_database_modules
from tests.helpers.sqlite_db import make_temp_sqlite

clear_fake_database_modules()

import core.database as cdb
from core.database import CalendarCal, CalendarEvent, EmailReplyReminder, Note, ReminderDelivery

_TS, _ENGINE, _TMPDB = make_temp_sqlite(cdb.Base.metadata)

_SETTINGS = {"reminder_channel": "browser", "reminder_scan_interval_seconds": 60,
             "reminder_catchup_minutes": 10}


@pytest.fixture(autouse=True)
def _bind_temp_db(monkeypatch):
    monkeypatch.setitem(sys.modules, "core.database", cdb)
    parent = sys.modules.get("core")
    if parent is not None:
        monkeypatch.setattr(parent, "database", cdb, raising=False)
    monkeypatch.setattr(cdb, "SessionLocal", _TS)
    from src.reminders import scheduler
    monkeypatch.setattr(scheduler, "allow_null_owner", lambda: False)
    import core.note_reminders as nr
    monkeypatch.setattr(nr, "owner_zone", lambda db, owner: "UTC")
    yield


@pytest.fixture
def sent(monkeypatch):
    """Capture deliveries instead of sending them."""
    calls = []

    async def fake_dispatch(**kwargs):
        calls.append(kwargs)
        return {"browser_sent": True}

    from src.reminders import delivery
    monkeypatch.setattr(delivery, "dispatch_reminder", fake_dispatch)
    return calls


def _owner():
    return "tester-" + uuid.uuid4().hex[:6]


def _event(owner, *, start, minutes=10, rrule=None, is_utc=True, all_day=False, summary="Standup"):
    db = _TS()
    try:
        cal = CalendarCal(id="cal-" + uuid.uuid4().hex[:6], owner=owner, name="Personal")
        ev = CalendarEvent(uid="ev-" + uuid.uuid4().hex[:6], calendar_id=cal.id, summary=summary,
                           dtstart=start, dtend=start + timedelta(minutes=30), all_day=all_day,
                           is_utc=is_utc, reminder_minutes=minutes, rrule=rrule)
        db.add(cal)
        db.add(ev)
        db.commit()
        return ev.uid
    finally:
        db.close()


def _utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


# ── receipts ──────────────────────────────────────────────────────────────

def test_receipt_claims_once_and_retries_after_a_failed_send():
    from src.reminders import receipts
    owner = _owner()
    db = _TS()
    try:
        first = receipts.claim(db, owner, "calendar", "ev1", "k@10")
        assert first is not None
        assert receipts.claim(db, owner, "calendar", "ev1", "k@10") is None, "a held claim is not taken twice"
        receipts.release(db, first)
        again = receipts.claim(db, owner, "calendar", "ev1", "k@10")
        assert again is not None, "a failed send can be retried"
        receipts.confirm(db, again, "browser")
        assert receipts.is_delivered(db, owner, "calendar", "ev1", "k@10")
        assert receipts.claim(db, owner, "calendar", "ev1", "k@10") is None, "a sent one never goes out again"
    finally:
        db.close()


def test_receipt_takes_over_a_stale_claim_and_prunes_old_rows():
    from src.reminders import receipts
    owner = _owner()
    long_ago = datetime(2026, 1, 1, 12, 0)
    db = _TS()
    try:
        held = receipts.claim(db, owner, "email", "r1", "t", now=long_ago)
        later = long_ago + timedelta(seconds=901)
        settings = {"reminder_claim_timeout_seconds": 900, "reminder_receipt_retention_days": 30}
        assert receipts.claim(db, owner, "email", "r1", "t", now=long_ago + timedelta(seconds=60),
                              settings=settings) is None
        assert receipts.claim(db, owner, "email", "r1", "t", now=later, settings=settings) == held
        removed = receipts.prune(db, now=later + timedelta(days=31), settings=settings)
        assert removed >= 1
        assert db.query(ReminderDelivery).filter(ReminderDelivery.owner == owner).count() == 0
    finally:
        db.close()


# ── calendar provider ─────────────────────────────────────────────────────

async def test_calendar_event_reminds_once_without_a_note(sent):
    from src.reminders.scheduler import scan_providers
    owner = _owner()
    uid = _event(owner, start=datetime(2026, 9, 1, 15, 0), minutes=10)
    early = _utc(2026, 9, 1, 14, 40)
    assert await scan_providers(owner, now=early, settings=_SETTINGS) == []
    now = _utc(2026, 9, 1, 14, 50)
    titles = await scan_providers(owner, now=now, settings=_SETTINGS)
    assert titles == ["Calendar reminder: Standup"]
    assert sent[-1]["note_body"].startswith("Starts in 10 min")
    assert sent[-1]["note_id"].startswith(f"calendar:{uid}:")
    assert await scan_providers(owner, now=now + timedelta(minutes=1), settings=_SETTINGS) == []
    db = _TS()
    try:
        assert db.query(Note).filter(Note.owner == owner).count() == 0
    finally:
        db.close()


async def test_recurring_event_reminds_on_each_occurrence_in_turn(sent):
    from src.reminders.scheduler import scan_providers, upcoming
    owner = _owner()
    _event(owner, start=datetime(2026, 9, 7, 9, 0), minutes=15, rrule="FREQ=WEEKLY;BYDAY=MO")
    week1 = _utc(2026, 9, 7, 8, 45)
    assert len(await scan_providers(owner, now=week1, settings=_SETTINGS)) == 1
    # Nothing between occurrences.
    assert await scan_providers(owner, now=_utc(2026, 9, 10, 8, 45), settings=_SETTINGS) == []
    week2 = _utc(2026, 9, 14, 8, 45)
    assert len(await scan_providers(owner, now=week2, settings=_SETTINGS)) == 1
    keys = [c["note_id"] for c in sent]
    assert len(set(keys)) == 2, "each occurrence has its own receipt"
    # Only the next occurrence is pending in a week's horizon.
    nxt = upcoming(owner, now=_utc(2026, 9, 14, 9, 0), days=7)
    assert len(nxt) == 1 and nxt[0]["fire_at"] == "2026-09-21T08:45:00Z"


async def test_floating_event_is_read_in_the_owners_zone(sent, monkeypatch):
    import core.note_reminders as nr
    from src.reminders.scheduler import scan_providers
    monkeypatch.setattr(nr, "owner_zone", lambda db, owner: "America/New_York")
    owner = _owner()
    # 09:00 floating in New York (EDT, UTC-4) is 13:00 UTC; the reminder is at 12:50 UTC.
    _event(owner, start=datetime(2026, 9, 1, 9, 0), minutes=10, is_utc=False)
    assert await scan_providers(owner, now=_utc(2026, 9, 1, 8, 50), settings=_SETTINGS) == []
    assert len(await scan_providers(owner, now=_utc(2026, 9, 1, 12, 50), settings=_SETTINGS)) == 1


async def test_failed_delivery_is_retried_on_the_next_scan(monkeypatch):
    from src.reminders import delivery
    from src.reminders.scheduler import scan_providers
    results = [{"browser_sent": False}, {"browser_sent": True}]

    async def flaky(**kwargs):
        return results.pop(0)

    monkeypatch.setattr(delivery, "dispatch_reminder", flaky)
    owner = _owner()
    _event(owner, start=datetime(2026, 9, 2, 15, 0), minutes=10)
    now = _utc(2026, 9, 2, 14, 50)
    assert await scan_providers(owner, now=now, settings=_SETTINGS) == []
    assert len(await scan_providers(owner, now=now + timedelta(minutes=1), settings=_SETTINGS)) == 1


async def test_other_owners_events_are_not_scanned(sent):
    from src.reminders.scheduler import scan_providers
    mine, theirs = _owner(), _owner()
    _event(theirs, start=datetime(2026, 9, 3, 15, 0), minutes=10)
    assert await scan_providers(mine, now=_utc(2026, 9, 3, 14, 50), settings=_SETTINGS) == []


# ── email reply reminders ─────────────────────────────────────────────────

async def test_email_reply_reminder_fires_once_and_writes_no_note(sent, monkeypatch):
    import src.email_reply_reminders as err
    from src.reminders.scheduler import scan_providers
    monkeypatch.setattr(err, "_answered", lambda owner, row: False)
    owner = _owner()
    db = _TS()
    try:
        row = err.create(db, owner, remind_at=datetime(2026, 9, 4, 10, 0), folder="INBOX", uid="42",
                         message_id="<m1@example.test>", subject="Lunch?", sender="Sam")
        # Setting it again moves the one reminder rather than adding a second.
        row = err.create(db, owner, remind_at=datetime(2026, 9, 4, 11, 0), folder="INBOX", uid="42",
                         message_id="<m1@example.test>", subject="Lunch?", sender="Sam")
        rid = row.id
        assert len(err.list_open(db, owner)) == 1
    finally:
        db.close()
    assert await scan_providers(owner, now=_utc(2026, 9, 4, 10, 0), settings=_SETTINGS) == []
    titles = await scan_providers(owner, now=_utc(2026, 9, 4, 11, 0), settings=_SETTINGS)
    assert titles == ["Reply: Lunch?"]
    assert "From: Sam" in sent[-1]["note_body"]
    assert await scan_providers(owner, now=_utc(2026, 9, 4, 11, 1), settings=_SETTINGS) == []
    db = _TS()
    try:
        row = db.get(EmailReplyReminder, rid)
        assert row.done_at is not None and row.outcome == "delivered"
        assert db.query(Note).filter(Note.owner == owner).count() == 0
    finally:
        db.close()


async def test_answered_message_is_not_reminded(sent, monkeypatch):
    import src.email_reply_reminders as err
    from src.reminders.scheduler import scan_providers
    monkeypatch.setattr(err, "_answered", lambda owner, row: True)
    owner = _owner()
    db = _TS()
    try:
        rid = err.create(db, owner, remind_at=datetime(2026, 9, 5, 10, 0), uid="7",
                         message_id="<m2@example.test>", subject="Invoice").id
    finally:
        db.close()
    assert await scan_providers(owner, now=_utc(2026, 9, 5, 10, 0), settings=_SETTINGS) == []
    assert sent == []
    db = _TS()
    try:
        row = db.get(EmailReplyReminder, rid)
        assert row.done_at is not None and row.outcome == "answered"
    finally:
        db.close()


def test_cleared_reminder_is_closed_and_make_task_writes_a_todo():
    import src.email_reply_reminders as err
    owner = _owner()
    db = _TS()
    try:
        rid = err.create(db, owner, remind_at=datetime(2026, 9, 6, 10, 0), uid="9", subject="Hi").id
        assert err.clear(db, owner, rid) is True
        assert err.clear(db, owner, rid) is False
        assert err.list_open(db, owner) == []
        note = err.make_task(db, owner, subject="Hi", sender="Ana", uid="9",
                             due_at=datetime(2026, 9, 6, 10, 0))
        assert note.note_type == "todo" and note.title == "Reply: Hi"
        assert "Reply to Ana: Hi" in note.content and "#email=INBOX:9" in note.content
        assert note.due_date == "2026-09-06T10:00Z"
    finally:
        db.close()


def test_parse_when_requires_a_zone():
    from src.email_reply_reminders import parse_when
    assert parse_when("2026-09-06T10:00:00Z") == datetime(2026, 9, 6, 10, 0)
    assert parse_when("2026-09-06T12:00:00+02:00") == datetime(2026, 9, 6, 10, 0)
    assert parse_when("2026-09-06T10:00:00") is None
    assert parse_when("tomorrow") is None
