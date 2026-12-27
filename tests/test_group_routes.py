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


