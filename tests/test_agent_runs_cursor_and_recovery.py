import asyncio
import json
import os

import pytest

from src import agent_runs


@pytest.fixture(autouse=True)
def _inflight_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_runs, "_INFLIGHT_DIR_OVERRIDE", str(tmp_path / "inflight"))
    yield tmp_path / "inflight"


def _events(n):
    return [f'data: {{"delta": "{i}"}}\n\n' for i in range(n)]


async def _finished_run(session_id, events, monkeypatch=None):
    async def stream():
        for ev in events:
            yield ev
        yield "data: [DONE]\n\n"

    run = agent_runs.start(session_id, stream())
    await run.task
    return run


def _collect(session_id, run, **kw):
    async def go():
        return [ev async for ev in agent_runs.subscribe(session_id, run, **kw)]
    return go()


def test_default_subscribe_replays_from_start_unchanged():
    async def scenario():
        run = await _finished_run("cur-default", _events(3))
        got = await _collect("cur-default", run)
        assert got == _events(3) + ["data: [DONE]\n\n"]
        agent_runs._RUNS.pop("cur-default", None)
    asyncio.run(scenario())


def test_since_seq_replays_from_cursor_with_ids():
    async def scenario():
        run = await _finished_run("cur-since", _events(4))
        got = await _collect("cur-since", run, since_seq=2)
        assert got == [
            f"id: 2\n{_events(4)[2]}",
            f"id: 3\n{_events(4)[3]}",
            "id: 4\ndata: [DONE]\n\n",
        ]
        assert agent_runs.replay_window(run) == {"first_seq": 0, "next_seq": 5}
        # A cursor past the end replays nothing.
        assert await _collect("cur-since", run, since_seq=99) == []
        agent_runs._RUNS.pop("cur-since", None)
    asyncio.run(scenario())


def test_bounded_buffer_flags_lossy_replay(monkeypatch):
    monkeypatch.setattr(agent_runs, "event_buffer_max", lambda: 3)

    async def scenario():
        run = await _finished_run("cur-lossy", _events(5))
        assert agent_runs.replay_window(run) == {"first_seq": 3, "next_seq": 6}
        assert agent_runs.is_replay_lossy(run, None)
        assert agent_runs.is_replay_lossy(run, 1)
        assert not agent_runs.is_replay_lossy(run, 3)

        got = await _collect("cur-lossy", run, since_seq=1)
        first = json.loads(got[0].split("data: ", 1)[1])
        assert first == {"type": "replay_lossy", "requested_seq": 1, "first_seq": 3}
        assert got[1:] == [
            f"id: 3\n{_events(5)[3]}",
            f"id: 4\n{_events(5)[4]}",
            "id: 5\ndata: [DONE]\n\n",
        ]

        default = await _collect("cur-lossy", run)
        assert json.loads(default[0][6:])["type"] == "replay_lossy"
        assert default[1:] == _events(5)[3:] + ["data: [DONE]\n\n"]
        agent_runs._RUNS.pop("cur-lossy", None)
    asyncio.run(scenario())


def test_live_subscriber_with_cursor_gets_ids_for_live_events():
    async def scenario():
        gate = asyncio.Event()

        async def stream():
            yield "data: a\n\n"
            await gate.wait()
            yield "data: b\n\n"
            yield "data: [DONE]\n\n"

        run = agent_runs.start("cur-live", stream())
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        async def consume():
            return [ev async for ev in agent_runs.subscribe("cur-live", run, since_seq=0)]

        task = asyncio.create_task(consume())
        await asyncio.sleep(0)
        gate.set()
        got = await task
        assert got == ["id: 0\ndata: a\n\n", "id: 1\ndata: b\n\n", "id: 2\ndata: [DONE]\n\n"]
        agent_runs._RUNS.pop("cur-live", None)
    asyncio.run(scenario())


def test_buffer_setting_is_clamped(monkeypatch):
    values = {}
    monkeypatch.setattr(agent_runs, "_setting", lambda key, default: values.get(key, default))
    assert agent_runs.event_buffer_max() == agent_runs.AGENT_RUN_EVENT_BUFFER_MAX_DEFAULT
    values["agent_run_event_buffer_max"] = 0
    assert agent_runs.event_buffer_max() is None
    values["agent_run_event_buffer_max"] = 5
    assert agent_runs.event_buffer_max() == agent_runs._EVENT_BUFFER_MAX_FLOOR
    values["agent_run_event_buffer_max"] = "junk"
    assert agent_runs.event_buffer_max() == agent_runs.AGENT_RUN_EVENT_BUFFER_MAX_DEFAULT


def test_marker_exists_while_running_and_is_cleared_at_end(_inflight_dir):
    async def scenario():
        gate = asyncio.Event()

        async def stream():
            await gate.wait()
            yield "data: [DONE]\n\n"

        run = agent_runs.start("mk-sess", stream(), user_message_id="u-1")
        markers = agent_runs.list_inflight_markers()
        assert len(markers) == 1
        rec = markers[0]
        assert rec["session_id"] == "mk-sess"
        assert rec["run_id"] == run.run_id
        assert rec["user_message_id"] == "u-1"
        assert rec["started_at"]
        assert rec["harness_kind"] == "native"
        gate.set()
        await run.task
        assert agent_runs.list_inflight_markers() == []
        agent_runs._RUNS.pop("mk-sess", None)
    asyncio.run(scenario())


def test_marker_is_cleared_when_run_is_stopped():
    async def scenario():
        async def stream():
            await asyncio.Event().wait()
            yield "never"

        run = agent_runs.start("mk-stop", stream())
        await asyncio.sleep(0)
        assert agent_runs.stop("mk-stop", run.run_id)
        await asyncio.gather(run.task, return_exceptions=True)
        assert agent_runs.list_inflight_markers() == []
        agent_runs._RUNS.pop("mk-stop", None)
    asyncio.run(scenario())


class _Msg:
    def __init__(self, role, content="", metadata=None):
        self.role, self.content, self.metadata = role, content, metadata or {}


class _Sess:
    def __init__(self, history, incognito=False):
        self.history = history
        self.is_incognito = incognito


class _Manager:
    def __init__(self, sessions):
        self.sessions = sessions
        self.added = []

    def get_session(self, sid):
        return self.sessions[sid]

    def add_message(self, sid, message):
        self.sessions[sid].history.append(message)
        self.added.append((sid, message))


def _write_marker(directory, run_id, session_id, user_message_id=None):
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, f"{run_id}.json"), "w") as fh:
        json.dump({"version": 1, "session_id": session_id, "run_id": run_id,
                   "started_at": "2026-12-16T00:00:00+00:00",
                   "user_message_id": user_message_id}, fh)


def test_recovery_marks_unanswered_turns_interrupted(_inflight_dir):
    d = str(_inflight_dir)
    mgr = _Manager({
        "cut": _Sess([_Msg("user", "hi", {"_db_id": "u1"})]),
        "answered": _Sess([_Msg("user", "hi", {"_db_id": "u2"}), _Msg("assistant", "partial")]),
        "incog": _Sess([_Msg("user", "hi")], incognito=True),
    })
    _write_marker(d, "r1", "cut", "u1")
    _write_marker(d, "r2", "answered", "u2")
    _write_marker(d, "r3", "incog")
    _write_marker(d, "r4", "gone")
    with open(os.path.join(d, "junk.json"), "w") as fh:
        fh.write("{not json")

    results = {r["run_id"] or "junk": r["action"] for r in agent_runs.recover_interrupted_turns(mgr)}
    assert results == {
        "r1": "marked_interrupted",
        "r2": "already_answered",
        "r3": "incognito",
        "r4": "session_missing",
        "junk": "invalid",
    }
    assert len(mgr.added) == 1
    sid, msg = mgr.added[0]
    assert sid == "cut" and msg.role == "assistant"
    # The chat already renders metadata.stopped as "[Message interrupted]"
    # with a Resume button; cancelled must stay unset for Resume to show.
    assert msg.metadata["stopped"] is True
    assert "cancelled" not in msg.metadata
    assert msg.metadata["interrupted_reason"] == "server_restart"
    assert msg.metadata["run_id"] == "r1"
    assert msg.content.strip()
    assert os.listdir(d) == []
    # Idempotent: a second sweep finds nothing.
    assert agent_runs.recover_interrupted_turns(mgr) == []


def test_recovery_leaves_markers_of_live_runs(_inflight_dir):
    async def scenario():
        gate = asyncio.Event()

        async def stream():
            await gate.wait()
            yield "data: [DONE]\n\n"

        run = agent_runs.start("live-sess", stream())
        mgr = _Manager({"live-sess": _Sess([_Msg("user", "hi")])})
        assert agent_runs.recover_interrupted_turns(mgr) == []
        assert mgr.added == []
        assert len(agent_runs.list_inflight_markers()) == 1
        gate.set()
        await run.task
        agent_runs._RUNS.pop("live-sess", None)
    asyncio.run(scenario())


def test_recovery_persists_interrupted_reply_through_session_manager(_inflight_dir, monkeypatch):
    from core import database
    from core import session_manager as sm_module
    from core.models import ChatMessage
    from core.session_manager import SessionManager
    from tests.helpers.sqlite_db import make_temp_sqlite

    factory, engine, tmpfile = make_temp_sqlite(database.Base.metadata)
    monkeypatch.setattr(sm_module, "SessionLocal", factory)
    try:
        mgr = SessionManager()
        mgr.create_session("crash-s", "Chat", "http://localhost:1/v1/chat/completions", "m")
        mgr.add_message("crash-s", ChatMessage("user", "do the thing"))
        user_id = mgr.get_session("crash-s").history[-1].metadata["_db_id"]
        _write_marker(str(_inflight_dir), "rr", "crash-s", user_id)

        results = agent_runs.recover_interrupted_turns(mgr)
        assert results == [{"session_id": "crash-s", "run_id": "rr", "action": "marked_interrupted"}]

        # A fresh manager (the next process) reads the stored reply.
        with factory() as s:
            rows = (s.query(database.ChatMessage)
                    .filter(database.ChatMessage.session_id == "crash-s")
                    .all())
        roles = sorted(r.role for r in rows)
        assert roles == ["assistant", "user"]
        reloaded = SessionManager().get_session("crash-s").history
        assert reloaded[-1].role == "assistant"
        assert reloaded[-1].metadata.get("stopped") is True
    finally:
        engine.dispose()
        tmpfile.close()
