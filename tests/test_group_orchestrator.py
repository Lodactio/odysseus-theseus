"""Browser-free tests for server-side group chat round orchestration."""
from __future__ import annotations

import asyncio

from services.group.orchestrator import GroupParticipant, run_group_round


def _participants(count: int) -> list[GroupParticipant]:
    return [
        GroupParticipant(
            participant_id=f"p{i}",
            session_id=f"s{i}",
            display_name=f"Model {i}",
            model=f"model-{i}",
        )
        for i in range(count)
    ]


def test_ten_participant_round_robin_syncs_server_side_in_order():
    async def _run():
        members = _participants(10)
        injected: list[tuple[str, dict]] = []
        started_order: list[str] = []

        async def generate_reply(p: GroupParticipant, msg: str) -> str:
            started_order.append(p.participant_id)
            return f"reply-from-{p.participant_id} ({msg})"

        async def inject_peer(target_sid: str, payload: dict) -> None:
            injected.append((target_sid, payload))

        events = [
            ev
            async for ev in run_group_round(
                participants=members,
                message="hello",
                generate_reply=generate_reply,
                inject_peer_message=inject_peer,
                mode="round_robin",
                shuffle=False,
                turn_id="t-10",
            )
        ]

        assert started_order == [f"p{i}" for i in range(10)]
        assert events[0]["event"] == "round_started"
        assert events[0]["order"] == [f"p{i}" for i in range(10)]
        assert events[-1] == {
            "event": "round_completed",
            "turn_id": "t-10",
            "completed_count": 10,
            "failed_count": 0,
            "peer_sync_calls": 90,
        }
        # Server performed all 10 * 9 = 90 peer copies internally.
        assert len(injected) == 90

    asyncio.run(_run())


def test_round_reports_participant_failure_without_aborting_peers():
    async def _run():
        members = _participants(4)
        injected: list[str] = []

        async def generate_reply(p: GroupParticipant, _msg: str) -> str:
            if p.participant_id == "p1":
                raise RuntimeError("provider timeout")
            return f"ok-{p.participant_id}"

        async def inject_peer(target_sid: str, _payload: dict) -> None:
            injected.append(target_sid)

        events = [
            ev
            async for ev in run_group_round(
                participants=members,
                message="ping",
                generate_reply=generate_reply,
                inject_peer_message=inject_peer,
                mode="round_robin",
            )
        ]

        failed = [ev for ev in events if ev["event"] == "participant_failed"]
        assert len(failed) == 1
        assert failed[0]["participant_id"] == "p1"
        assert "provider timeout" in failed[0]["error"]
        assert events[-1]["completed_count"] == 3
        assert events[-1]["failed_count"] == 1
        assert events[-1]["peer_sync_calls"] == 3 * 3  # 3 successful replies * 3 peers

    asyncio.run(_run())


def test_round_respects_cancellation_mid_round():
    async def _run():
        members = _participants(5)
        cancel = asyncio.Event()
        calls: list[str] = []

        async def generate_reply(p: GroupParticipant, _msg: str) -> str:
            calls.append(p.participant_id)
            if p.participant_id == "p1":
                cancel.set()
            return f"ok-{p.participant_id}"

        async def inject_peer(_sid: str, _payload: dict) -> None:
            return None

        events = [
            ev
            async for ev in run_group_round(
                participants=members,
                message="stop me",
                generate_reply=generate_reply,
                inject_peer_message=inject_peer,
                mode="round_robin",
                cancel_event=cancel,
            )
        ]

        assert calls == ["p0", "p1"]
        completed_ids = [ev["participant_id"] for ev in events if ev["event"] == "participant_completed"]
        assert completed_ids == ["p0"]
        assert events[-1]["event"] == "round_cancelled"
        assert events[-1]["completed_count"] == 1

    asyncio.run(_run())


def test_round_robin_cancel_mid_participant_does_not_emit_completed_or_sync_peers():
    async def _run():
        members = _participants(3)
        cancel = asyncio.Event()
        calls: list[str] = []
        injected: list[tuple[str, dict]] = []

        async def generate_reply(p: GroupParticipant, _msg: str) -> str:
            calls.append(p.participant_id)
            cancel.set()
            return "partial-text"

        async def inject_peer(target_sid: str, payload: dict) -> None:
            injected.append((target_sid, payload))

        events = [
            ev
            async for ev in run_group_round(
                participants=members,
                message="cancel during p0",
                generate_reply=generate_reply,
                inject_peer_message=inject_peer,
                mode="round_robin",
                shuffle=False,
                cancel_event=cancel,
            )
        ]

        assert calls == ["p0"]
        assert injected == []
        assert not any(ev["event"] == "participant_completed" for ev in events)
        assert events[-1]["event"] == "round_cancelled"
        assert events[-1]["completed_count"] == 0
        assert events[-1]["peer_sync_calls"] == 0

    asyncio.run(_run())


def test_parallel_round_preserves_event_order_and_syncs_peers():
    async def _run():
        members = _participants(4)
        synced = 0

        async def generate_reply(p: GroupParticipant, _msg: str) -> str:
            if p.participant_id == "p2":
                raise RuntimeError("boom")
            return f"par-{p.participant_id}"

        async def inject_peer(_sid: str, _payload: dict) -> None:
            nonlocal synced
            synced += 1

        events = [
            ev
            async for ev in run_group_round(
                participants=members,
                message="hi",
                generate_reply=generate_reply,
                inject_peer_message=inject_peer,
                mode="parallel",
            )
        ]

        terminal = [
            ev["participant_id"]
            for ev in events
            if ev["event"] in ("participant_completed", "participant_failed")
        ]
        assert terminal == ["p0", "p1", "p2", "p3"]
        assert events[-1]["completed_count"] == 3
        assert events[-1]["failed_count"] == 1
        assert synced == 9

    asyncio.run(_run())


def test_parallel_round_handles_participant_cancelled_error():
    async def _run():
        members = _participants(2)
        injected = []

        async def generate_reply(p: GroupParticipant, _msg: str) -> str:
            if p.participant_id == "p0":
                raise asyncio.CancelledError()
            return f"par-{p.participant_id}"

        async def inject_peer(sid: str, payload: dict) -> None:
            injected.append((sid, payload))

        events = [
            ev
            async for ev in run_group_round(
                participants=members,
                message="hi",
                generate_reply=generate_reply,
                inject_peer_message=inject_peer,
                mode="parallel",
            )
        ]

        assert injected == []
        assert not any(ev["event"] == "participant_completed" for ev in events)
        assert events[-1]["event"] == "round_cancelled"
        assert events[-1]["completed_count"] == 0
        assert events[-1]["peer_sync_calls"] == 0

    asyncio.run(_run())


def test_parallel_round_cancel_during_sync_stops_remaining_participants():
    async def _run():
        members = _participants(3)
        cancel = asyncio.Event()
        synced_from = []

        async def generate_reply(p: GroupParticipant, _msg: str) -> str:
            return f"par-{p.participant_id}"

        async def inject_peer(sid: str, payload: dict) -> None:
            synced_from.append((sid, payload.get("content", "")))
            cancel.set()

        events = [
            ev
            async for ev in run_group_round(
                participants=members,
                message="hi",
                generate_reply=generate_reply,
                inject_peer_message=inject_peer,
                mode="parallel",
                cancel_event=cancel,
            )
        ]

        completed_ids = [
            ev["participant_id"] for ev in events if ev["event"] == "participant_completed"
        ]
        assert completed_ids == ["p0"]
        assert all("par-p0" in content for _, content in synced_from)
        assert events[-1]["event"] == "round_cancelled"
        assert events[-1]["completed_count"] == 1

    asyncio.run(_run())

