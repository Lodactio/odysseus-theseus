"""Tests for HTTP/SSE group orchestration routes (routes/group_routes.py)."""
from __future__ import annotations

import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.group_routes import setup_group_routes
from services.group.orchestrator import GroupParticipant


def _make_app(owner: str | None, injected: list[tuple[str, str, dict]]):
    app = FastAPI()

    @app.middleware("http")
    async def _attach_user(request, call_next):
        if owner is not None:
            request.state.current_user = owner
        return await call_next(request)

    def gen_factory(_user: str):
        async def _gen(p: GroupParticipant, msg: str) -> str:
            if p.participant_id == "p3":
                raise RuntimeError("upstream error")
            return f"{p.display_name}: {msg}"

        return _gen

    def inj_factory(user: str):
        async def _inj(target_sid: str, payload: dict) -> None:
            injected.append((user, target_sid, payload))

        return _inj

    app.include_router(
        setup_group_routes(generate_reply_factory=gen_factory, inject_peer_factory=inj_factory)
    )
    return app


def _parse_sse(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


def test_group_turn_requires_auth():
    injected: list = []
    client = TestClient(_make_app(None, injected))
    r = client.post(
        "/api/group/turns",
        json={"participants": [{"participant_id": "p0", "session_id": "s0"}], "message": "hi"},
    )
    assert r.status_code == 401


def test_ten_participant_turn_streams_events_and_copies_peers_server_side():
    injected: list[tuple[str, str, dict]] = []
    client = TestClient(_make_app("alice", injected))
    participants = [
        {"participant_id": f"p{i}", "session_id": f"s{i}", "display_name": f"M{i}", "model": f"m{i}"}
        for i in range(10)
    ]
    r = client.post(
        "/api/group/turns",
        json={"participants": participants, "message": "hello", "mode": "round_robin", "shuffle": False},
    )
    assert r.status_code == 200
    assert r.headers.get("x-group-turn-id")
    events = _parse_sse(r.text)
    assert events[0]["event"] == "round_started"
    assert events[0]["order"] == [f"p{i}" for i in range(10)]
    failed = [e for e in events if e["event"] == "participant_failed"]
    assert len(failed) == 1 and failed[0]["participant_id"] == "p3"
    assert events[-1]["event"] == "round_completed"
    assert events[-1]["completed_count"] == 9
    assert events[-1]["failed_count"] == 1
    # 9 successful participants * 9 other participants = 81 internal peer copies.
    assert len(injected) == 81
    assert all(user == "alice" for user, _, _ in injected)


def test_cancel_unknown_or_other_users_turn_returns_404():
    injected: list = []
    client = TestClient(_make_app("alice", injected))
    r = client.post("/api/group/turns/does-not-exist/cancel")
    assert r.status_code == 404


def test_group_turn_rejects_path_traversal_ids():
    injected: list = []
    client = TestClient(_make_app("alice", injected))
    for bad_sid in ["../admin/wipe", "s0?x=1", "s0#frag", "a/b"]:
        r = client.post(
            "/api/group/turns",
            json={"participants": [{"participant_id": "p0", "session_id": bad_sid}], "message": "hi"},
        )
        assert r.status_code == 400, f"Expected 400 for session_id={bad_sid!r}, got {r.status_code}"
    r_turn = client.post(
        "/api/group/turns",
        json={
            "participants": [{"participant_id": "p0", "session_id": "s0"}],
            "message": "hi",
            "turn_id": "../bad",
        },
    )
    assert r_turn.status_code == 400


def test_group_turn_works_with_auth_disabled_and_omits_empty_owner_header(monkeypatch):
    from routes.group_routes import _internal_headers

    assert "X-Odysseus-Owner" not in _internal_headers("")
    assert _internal_headers("alice")["X-Odysseus-Owner"] == "alice"

    monkeypatch.setenv("AUTH_ENABLED", "false")
    injected: list = []
    client = TestClient(_make_app(None, injected))
    r = client.post(
        "/api/group/turns",
        json={"participants": [{"participant_id": "p0", "session_id": "s0"}], "message": "hello"},
    )
    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert events[0]["event"] == "round_started"
    assert events[-1]["event"] == "round_completed"
    assert events[-1]["completed_count"] == 1


def test_group_turn_rejects_unauthenticated_when_auth_enabled(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(_make_app(None, []))
    r = client.post(
        "/api/group/turns",
        json={"participants": [{"participant_id": "p0", "session_id": "s0"}], "message": "hi"},
    )
    assert r.status_code == 401


def test_round_robin_full_queue_eviction_and_cancel_releases_turn_and_tickets():
    """Isolated-subprocess watchdog regression for #273 (no sleep calls)."""
    import subprocess
    import sys
    from pathlib import Path

    repo_root = str(Path(__file__).resolve().parents[1])
    script = r"""
import asyncio
import json
import httpx
from fastapi import FastAPI
from routes.group_routes import _EVENT_QUEUE_MAXSIZE, _GroupTurnExecution, setup_group_routes
from services.group.orchestrator import GroupParticipant, run_group_round
from src.agent_runtime.authority import (
    OperationGrant,
    RequestAuthority,
    consume_delegated_authority_ticket,
    issue_delegated_authority_ticket,
    revoke_delegated_authority_ticket,
)

async def exercise_mode_full_queue_cancel(mode: str) -> None:
    auth = RequestAuthority(
        request_id=f"req-full-q-{mode}",
        owner="alice",
        session_id="",
        workspace="",
        grants=(OperationGrant("bash"),),
        owner_created=100.0,
    )
    ticket = issue_delegated_authority_ticket(auth, target_session_id="s0", ttl_seconds=60.0)
    exec_state = _GroupTurnExecution(owner="alice", turn_id=f"t-full-q-{mode}")
    exec_state.tickets["p0"] = ticket

    started = asyncio.Event()
    blocked = asyncio.Event()
    members = [GroupParticipant(participant_id="p0", session_id="s0", display_name="M0", model="m0")]

    async def gen(_p: GroupParticipant, _msg: str) -> str:
        started.set()
        await blocked.wait()
        return "never"

    async def inj(_sid: str, _payload: dict) -> None:
        return None

    async def run_turn() -> None:
        try:
            async for event in run_group_round(
                participants=members,
                message="hi",
                generate_reply=gen,
                inject_peer_message=inj,
                mode=mode,
                cancel_event=exec_state.cancel_event,
            ):
                exec_state.publish(event)
        finally:
            exec_state.status = "cancelled" if exec_state.cancel_event.is_set() else "completed"
            for tok in list(exec_state.tickets.values()):
                revoke_delegated_authority_ticket(tok)
            exec_state.tickets.clear()
            exec_state.close_subscribers()

    task = asyncio.create_task(run_turn())
    await started.wait()

    # Fill slow_q AFTER round_started/participant_started so round_cancelled itself hits QueueFull.
    slow_q: asyncio.Queue = asyncio.Queue(maxsize=_EVENT_QUEUE_MAXSIZE)
    for i in range(_EVENT_QUEUE_MAXSIZE):
        slow_q.put_nowait((i, {"event": "pad"}))
    assert slow_q.full()
    exec_state.subscribers.add(slow_q)

    exec_state.cancel_event.set()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    assert exec_state.status == "cancelled"
    assert slow_q not in exec_state.subscribers or slow_q.full() is False
    assert consume_delegated_authority_ticket(ticket, owner="alice", session_id="s0") is None

    drained = []
    while not slow_q.empty():
        drained.append(slow_q.get_nowait())
    assert drained[-1] is None, f"{mode}: full subscriber queue should end with sentinel"
    assert exec_state.subscribers == set()

async def exercise_route_cancel_and_reuse() -> None:
    started = asyncio.Event()
    blocked = asyncio.Event()
    cancelled = asyncio.Event()

    app = FastAPI()
    @app.middleware("http")
    async def _attach_user(request, call_next):
        request.state.current_user = "alice"
        return await call_next(request)

    phase = {"second": False}
    def gen_factory(_user: str):
        async def _gen(p: GroupParticipant, msg: str) -> str:
            if not phase["second"]:
                started.set()
                try:
                    await blocked.wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
                return "cancelled"
            return f"{p.display_name}: {msg}"
        return _gen

    def inj_factory(_user: str):
        async def _inj(_sid: str, _payload: dict) -> None:
            return None
        return _inj

    app.include_router(setup_group_routes(generate_reply_factory=gen_factory, inject_peer_factory=inj_factory))
    transport = httpx.ASGITransport(app=app)
    payload = {
        "participants": [{"participant_id": "p0", "session_id": "s0", "display_name": "M0", "model": "m0"}],
        "message": "hi",
        "mode": "round_robin",
        "turn_id": "cancel-and-reuse-turn",
    }
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        async def open_and_read():
            async with ac.stream("POST", "/api/group/turns", json=payload) as resp:
                assert resp.status_code == 200
                lines = []
                async for line in resp.aiter_lines():
                    if line:
                        lines.append(line)
                return lines

        stream_task = asyncio.create_task(open_and_read())
        await started.wait()
        r_cancel = await ac.post("/api/group/turns/cancel-and-reuse-turn/cancel")
        assert r_cancel.status_code == 200, r_cancel.text
        blocked.set()
        await stream_task

        # A retry cannot reissue external effects. A fresh group turn can run.
        phase["second"] = True
        replay = await ac.post("/api/group/turns", json=payload)
        assert replay.status_code == 200
        assert "round_cancelled" in replay.text
        r_reuse = await ac.post("/api/group/turns", json={**payload, "turn_id": "fresh-turn"})
        assert r_reuse.status_code == 200, r_reuse.text
        assert "round_completed" in r_reuse.text

async def main() -> None:
    await exercise_mode_full_queue_cancel("round_robin")
    await exercise_mode_full_queue_cancel("parallel")
    await exercise_route_cancel_and_reuse()
    print(json.dumps({"ok": True}))

asyncio.run(main())
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=10.0,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert json.loads(proc.stdout.strip()) == {"ok": True}
