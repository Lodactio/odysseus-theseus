"""Event-trigger counters advance with atomic SQL, not a Python read-modify-write.

Events can be handled concurrently (sync routes run the handler in their own
thread). A handler that counted from a value it read earlier would lose the
other handler's count, or fire the task twice.
"""
import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import core.database as cdb
import src.event_bus as event_bus


@pytest.fixture
def db_factory(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'events.db'}")
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    with factory() as db:
        db.add(cdb.ScheduledTask(
            id="t1", name="every three", owner="alice", task_type="llm", prompt="p",
            status="active", trigger_type="event", trigger_event="message_sent",
            trigger_count=3, trigger_counter=0,
        ))
        db.commit()
    return factory


class _Scheduler:
    def __init__(self):
        self.runs = []

    async def run_task_now(self, task_id):
        self.runs.append(task_id)


def _counter(factory):
    with factory() as db:
        return db.get(cdb.ScheduledTask, "t1").trigger_counter


def test_count_from_another_handler_is_not_lost(db_factory):
    stale = db_factory()
    stale_task = stale.get(cdb.ScheduledTask, "t1")
    assert stale_task.trigger_counter == 0

    # Another handler counts an event after this session read the row.
    with db_factory() as other:
        assert event_bus._advance_trigger_counter(other, "t1") == (False, 1)

    assert event_bus._advance_trigger_counter(stale, "t1") == (False, 2)
    stale.close()
    assert _counter(db_factory) == 2


def test_threshold_fires_once_and_resets(db_factory, monkeypatch):
    scheduler = _Scheduler()
    monkeypatch.setattr(event_bus, "_task_scheduler", scheduler)

    for _ in range(3):
        asyncio.run(event_bus._handle_event("message_sent", "alice"))

    assert scheduler.runs == ["t1"]
    with db_factory() as db:
        task = db.get(cdb.ScheduledTask, "t1")
        assert task.trigger_counter == 0
        assert task.next_run is not None


def test_paused_task_is_not_counted(db_factory):
    with db_factory() as db:
        db.get(cdb.ScheduledTask, "t1").status = "paused"
        db.commit()
    with db_factory() as db:
        assert event_bus._advance_trigger_counter(db, "t1") == (None, 0)
    assert _counter(db_factory) == 0
