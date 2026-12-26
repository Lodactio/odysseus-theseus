"""Detached agent-run manager.

Keeps an agent/chat stream running server-side after the SSE client disconnects
(tab close, navigate away, refresh). The streaming generator is drained by a
background asyncio task into a per-session replay buffer; SSE clients SUBSCRIBE
to that buffer (replay everything so far, then live). Closing the SSE only drops
the subscriber — the drain task keeps going.

The wrapped generator already persists the assistant message to the session on
completion, so reopening the session shows the finished result even if nobody
was connected when it finished. Reconnecting mid-run replays the buffer + streams
live (pick up where it is).

Durability scope: the event buffer is in-memory, survives as long as the
server process runs (tab close / navigation / refresh). It does NOT survive a
server restart. What does survive is a small in-flight marker per run (see
"In-flight turn markers" below): a restart finds the markers a crash left
behind and records those turns as interrupted, so the chat shows the existing
"[Message interrupted]" + Resume affordance instead of a silently missing reply.

Event sequence numbers and cursors: every buffered event gets a run-local
sequence number (0, 1, 2, ...). ``subscribe(..., since_seq=N)`` replays from
event N and prefixes each event with an SSE ``id: <seq>`` line so the client
can reconnect later from the last id it saw. Without ``since_seq`` the replay
starts at the oldest retained event and the event text is unchanged (the
original behaviour). The buffer is bounded by the ``agent_run_event_buffer_max``
setting; when a requested replay start is older than the oldest retained event
the subscriber first receives one ``{"type": "replay_lossy", ...}`` data event.

Identity note (research item H3): the Odysseus session id is the only id an
agent run has today; it plays the part of a harness-neutral "task id". An
external harness will also have its own native session id. Markers already
carry ``harness_kind`` ("native") and ``native_session_id`` (None) so that the
recovery record has the right shape when that id appears; a compare-and-set
owner update on the session store belongs to the harness contract, not here.
"""
import asyncio
import json
import logging
import os
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Callable, Dict, List, Optional

from src.run_status import (
    AGENT_RUN_DONE,
    AGENT_RUN_ERROR,
    AGENT_RUN_RUNNING,
    AGENT_RUN_STOPPED,
    RunPhase,
    phase_from_agent_run,
)

logger = logging.getLogger(__name__)


_HEARTBEAT_SECONDS = 10.0

# Events retained per run for replay. Generous: an ordinary long agent turn
# stays far below it, so replay-from-start behaves as before the bound
# existed. 0 means unbounded (the old behaviour).
AGENT_RUN_EVENT_BUFFER_MAX_DEFAULT = 200_000
_EVENT_BUFFER_MAX_FLOOR = 1_000
_EVENT_BUFFER_MAX_CEILING = 10_000_000
_EVENT_BUFFER_SETTING = "agent_run_event_buffer_max"


def _setting(key: str, default):
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def event_buffer_max() -> Optional[int]:
    """Configured per-run replay buffer size, or None for unbounded."""
    raw = _setting(_EVENT_BUFFER_SETTING, AGENT_RUN_EVENT_BUFFER_MAX_DEFAULT)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = AGENT_RUN_EVENT_BUFFER_MAX_DEFAULT
    if value <= 0:
        return None
    return max(_EVENT_BUFFER_MAX_FLOOR, min(value, _EVENT_BUFFER_MAX_CEILING))


class _Run:
    __slots__ = (
        "buffer", "next_seq", "subscribers", "status", "task", "evict_task", "run_id",
        "finish_requested", "finish_event", "started_at", "user_message_id",
    )

    def __init__(self, buffer_max: Optional[int] = None) -> None:
        # Ordered SSE event strings (replay log). Holds events
        # [next_seq - len(buffer), next_seq); older ones fall off the left.
        self.buffer: deque = deque(maxlen=buffer_max)
        self.next_seq: int = 0          # sequence number the next event gets
        self.subscribers: set = set()   # one asyncio.Queue per connected client
        self.status: str = AGENT_RUN_RUNNING    # running | done | error | stopped
        self.task: Optional[asyncio.Task] = None
        self.evict_task: Optional[asyncio.Task] = None
        # Stable across every subscription/replay of this exact detached run.
        # The browser uses it to make local cost accounting replay-idempotent.
        self.run_id: str = uuid.uuid4().hex
        self.finish_requested: bool = False
        self.finish_event = asyncio.Event()
        self.started_at: float = time.time()
        self.user_message_id: Optional[str] = None

    @property
    def first_seq(self) -> int:
        """Sequence number of the oldest event still in the buffer."""
        return self.next_seq - len(self.buffer)


_RUNS: Dict[str, _Run] = {}

# How long a FINISHED run (and its full replay buffer) is retained after the
# last subscriber disconnects, so a reconnect within the window can still
# replay the result. After this, the run is evicted to bound memory — without
# it, every session that ever streamed kept its entire event log forever.
_EVICT_GRACE_S = 180


def _publish(run: _Run, ev: str) -> None:
    """Append one SSE event and fan it out to every live subscriber."""
    seq = run.next_seq
    run.buffer.append(ev)
    run.next_seq = seq + 1
    for q in list(run.subscribers):
        try:
            q.put_nowait((seq, ev))
        except Exception:
            pass


def _wake_run_subscribers(run: _Run) -> None:
    """Close subscribers even when the drain task never reached its body."""
    for q in list(run.subscribers):
        try:
            q.put_nowait((None, None))
        except Exception:
            pass


def _schedule_evict(session_id: str, expected_run: Optional[_Run] = None) -> None:
    """(Re)arm a grace-period eviction for a terminal run with no subscribers.
    Identity-checked so a run that gets replaced/reused is never evicted by a
    stale timer."""
    run = _RUNS.get(session_id)
    if run is None:
        return
    if expected_run is not None and run is not expected_run:
        return
    if run.evict_task and not run.evict_task.done():
        run.evict_task.cancel()

    async def _evict(run_ref: _Run) -> None:
        try:
            await asyncio.sleep(_EVICT_GRACE_S)
        except asyncio.CancelledError:
            return
        cur = _RUNS.get(session_id)
        if cur is run_ref and cur.status != AGENT_RUN_RUNNING and not cur.subscribers:
            _RUNS.pop(session_id, None)

    run.evict_task = asyncio.create_task(_evict(run))


def is_active(session_id: str) -> bool:
    r = _RUNS.get(session_id)
    return bool(r and r.status == AGENT_RUN_RUNNING)


def get_status(session_id: str) -> Optional[str]:
    r = _RUNS.get(session_id)
    return r.status if r else None


def get_phase(session_id: str) -> Optional[RunPhase]:
    """Canonical phase (src/run_status.RunPhase) of the session's run, if any."""
    r = _RUNS.get(session_id)
    return phase_from_agent_run(r.status) if r else None


def replay_window(run: _Run) -> Dict[str, int]:
    """Sequence range a subscriber can replay right now: [first_seq, next_seq)."""
    return {"first_seq": run.first_seq, "next_seq": run.next_seq}


def is_replay_lossy(run: _Run, since_seq: Optional[int]) -> bool:
    """Whether replaying from ``since_seq`` (None = from the start) would skip
    events that already fell out of the bounded buffer."""
    start = 0 if since_seq is None else max(0, int(since_seq))
    return start < run.first_seq


def get_run_id(session_id: str) -> Optional[str]:
    """Return the opaque identity of the current detached run, if present."""
    r = _RUNS.get(session_id)
    return r.run_id if r else None


def get_active_run(session_id: str) -> Optional[_Run]:
    """Return the exact active run currently registered for a session."""
    r = _RUNS.get(session_id)
    return r if r and r.status == AGENT_RUN_RUNNING else None


async def _drain(session_id: str, run: _Run, agen: AsyncGenerator[str, None],
                 prev_task: Optional[asyncio.Task] = None) -> None:
    """Pull every event from the wrapped generator into the run buffer, fanning
    each out to live subscribers. Runs to completion regardless of subscribers."""
    subscribers_woken = False

    def _wake_subscribers() -> None:
        nonlocal subscribers_woken
        if subscribers_woken:
            return
        subscribers_woken = True
        _wake_run_subscribers(run)

    # If this run replaced an in-flight one (rapid double-send), wait for that
    # one to fully finish first. Its CancelledError handler calls aclose(), which
    # persists its partial response — letting it complete before we start writing
    # keeps the two runs' session saves sequential instead of interleaved.
    try:
        if prev_task is not None and not prev_task.done():
            await asyncio.wait({prev_task})
        terminal_event: Optional[str] = None
        async for ev in agen:
            # A client treats [DONE] as permission to submit the next turn.
            # Do not expose it until the wrapped generator has fully unwound;
            # chat persistence and active-run cleanup can occur after the
            # generator yields its terminal SSE event.
            if str(ev).strip() == "data: [DONE]":
                terminal_event = ev
                continue
            _publish(run, ev)
        if run.status == AGENT_RUN_RUNNING:
            run.status = AGENT_RUN_DONE
        if terminal_event is not None:
            _publish(run, terminal_event)
    except asyncio.CancelledError:
        run.status = AGENT_RUN_STOPPED
        # Let the wrapped generator's own CancelledError handler run (it saves
        # the partial response to the session).
        try:
            await agen.aclose()
        except Exception:
            pass
        # A rapid third replacement can cancel this task while it is still
        # waiting for its predecessor. Close this run's subscribers promptly,
        # but keep the task alive until the predecessor finishes so the next
        # run still observes the transitive session-save ordering barrier.
        _wake_subscribers()
        if prev_task is not None and not prev_task.done():
            try:
                await asyncio.shield(prev_task)
            except (asyncio.CancelledError, Exception):
                pass
    except Exception as e:
        logger.error("[agent-run] %s failed: %s", session_id, e, exc_info=True)
        run.status = AGENT_RUN_ERROR
        # A refusal to send without the instructions says what to do about it.
        from src.context_compactor import InstructionsDoNotFit
        failure = (
            {'error': e.detail, 'status': e.status_code} if isinstance(e, InstructionsDoNotFit)
            else {'error': 'Agent run failed before completion.', 'status': 500}
        )
        _publish(run, f"event: error\ndata: {json.dumps(failure)}\n\n")
        _publish(run, "data: [DONE]\n\n")
    finally:
        # The turn reached an end this process observed (done, error, or
        # stopped with its partial reply saved), so it needs no recovery.
        _clear_inflight_marker(run)
        # Wake every subscriber with the end sentinel so their SSE closes.
        _wake_subscribers()
        # Run is terminal — arm the grace timer so it (and its buffer) is
        # eventually freed even if nobody ever reconnects. subscribe() cancels
        # this on connect and re-arms on disconnect.
        _schedule_evict(session_id, run)


def start(
    session_id: str,
    agen: AsyncGenerator[str, None],
    *,
    user_message_id: Optional[str] = None,
) -> _Run:
    """Start a detached run draining `agen` for a session. If a run is already in
    flight for this session (e.g. a rapid double-send), it's cancelled first.

    ``user_message_id`` (the stored id of the user message this turn answers)
    goes into the in-flight marker so a restart can tell which turn was cut.
    """
    prev = _RUNS.get(session_id)
    prev_task: Optional[asyncio.Task] = None
    if prev:
        if prev.task and not prev.task.done():
            # A task cancelled before its first instruction never enters
            # _drain(), so its except/finally blocks cannot update status or
            # wake a response already bound to this exact run. Terminalize it
            # synchronously before cancelling; _drain's cleanup is idempotent
            # when the task had already started.
            if prev.status == AGENT_RUN_RUNNING:
                prev.status = AGENT_RUN_STOPPED
                _wake_run_subscribers(prev)
            prev.task.cancel()
            prev_task = prev.task   # new run awaits this before it starts writing
        if prev.evict_task and not prev.evict_task.done():
            prev.evict_task.cancel()
    run = _Run(event_buffer_max())
    run.user_message_id = str(user_message_id) if user_message_id else None
    _RUNS[session_id] = run
    _write_inflight_marker(session_id, run)
    run.task = asyncio.create_task(_drain(session_id, run, agen, prev_task))
    return run


def _with_id(seq: int, ev: str) -> str:
    """Prefix an SSE event with its sequence number as an ``id:`` field.

    Clients that parse ``data:``/``event:`` lines ignore other fields, so the
    prefix is safe for every existing reader; only cursor-mode subscribers get
    it, which keeps the default stream byte-identical to before."""
    return f"id: {seq}\n{ev}"


def _lossy_event(requested_seq: int, first_seq: int) -> str:
    payload = {
        "type": "replay_lossy",
        "requested_seq": requested_seq,
        "first_seq": first_seq,
    }
    return f"data: {json.dumps(payload)}\n\n"


async def subscribe(
    session_id: str,
    expected_run: Optional[_Run] = None,
    since_seq: Optional[int] = None,
) -> AsyncGenerator[str, None]:
    """Replay the run's buffer, then stream live until it ends.
    Safe to call repeatedly (reconnect) and from multiple clients at once.

    ``expected_run`` binds a lazy StreamingResponse body to the same run whose
    identity was put in its response headers. Without that binding, a rapid
    replacement between response construction and body iteration could replay
    the replacement run under the prior run's identity.

    ``since_seq`` (cursor mode): replay from that event sequence number
    instead of from the start, and prefix every event with ``id: <seq>``. A
    reconnecting client passes the last id it saw plus one. If the requested
    start already fell out of the bounded buffer, a ``replay_lossy`` data
    event comes first and the replay continues from the oldest retained
    event. Without ``since_seq`` the output is the original replay-from-start
    stream (a ``replay_lossy`` event appears only if the buffer bound was hit).
    """
    run = expected_run or _RUNS.get(session_id)
    if run is None:
        return
    cursor_mode = since_seq is not None
    try:
        requested = max(0, int(since_seq)) if cursor_mode else 0
    except (TypeError, ValueError):
        requested = 0
    fmt = _with_id if cursor_mode else (lambda _seq, ev: ev)
    q: asyncio.Queue = asyncio.Queue()
    run.subscribers.add(q)            # register BEFORE replaying so nothing is missed
    # A live subscriber is connected — don't let a pending grace timer evict
    # the run out from under it mid-replay.
    if run.evict_task and not run.evict_task.done():
        run.evict_task.cancel()

    def _buffered(seq: int):
        """Event ``seq`` from the buffer, or None if it was trimmed away."""
        idx = seq - run.first_seq
        if idx < 0 or idx >= len(run.buffer):
            return None
        return run.buffer[idx]

    try:
        next_seq = min(requested, run.next_seq)

        async def _replay_from(cursor: int):
            # Yields formatted buffered events from ``cursor`` up to the live
            # end, emitting a lossy marker whenever the cursor was trimmed.
            while cursor < run.next_seq:
                if cursor < run.first_seq:
                    yield cursor, _lossy_event(cursor, run.first_seq)
                    cursor = run.first_seq
                    continue
                ev = _buffered(cursor)
                if ev is None:      # trimmed between the checks above
                    continue
                yield cursor + 1, fmt(cursor, ev)
                cursor += 1

        async for next_seq, out in _replay_from(next_seq):
            yield out
        if run.status != AGENT_RUN_RUNNING:
            return
        heartbeat_idx = 0
        while True:
            try:
                seq, ev = await asyncio.wait_for(q.get(), timeout=_HEARTBEAT_SECONDS)
            except asyncio.TimeoutError:
                # Keep slow local models/proxies alive while they prefill before
                # the first token. SSE comments are ignored by the UI but reset
                # browser/proxy idle timers, which prevents "empty response"
                # disconnects on llama.cpp first-token latencies of 30s+.
                if run.status == AGENT_RUN_RUNNING:
                    heartbeat_idx += 1
                    yield f": heartbeat {heartbeat_idx}\n\n"
                    continue
                seq, ev = (None, None)
            if seq is None:            # end sentinel
                async for next_seq, out in _replay_from(next_seq):   # flush any tail the sentinel raced
                    yield out
                break
            if seq >= next_seq:        # skip events already replayed from the buffer
                yield fmt(seq, ev)
                next_seq = seq + 1
    finally:
        run.subscribers.discard(q)
        # Last subscriber gone on a finished run — (re)arm eviction so the
        # buffer doesn't linger indefinitely.
        if not run.subscribers and run.status != AGENT_RUN_RUNNING:
            _schedule_evict(session_id, run)


def stop(session_id: str, expected_run_id: Optional[str] = None) -> bool:
    """Cancel the matching in-flight run (which saves its partial output).

    A stale browser may issue Stop after another tab has replaced the session's
    run. Once the caller knows its opaque run identity, fail closed rather than
    cancelling that newer run.
    """
    run = _RUNS.get(session_id)
    if not expected_run_id or run is None or run.run_id != expected_run_id:
        return False
    if run and run.task and not run.task.done():
        run.task.cancel()
        return True
    return False


def request_finish(session_id: str, expected_run_id: Optional[str] = None) -> bool:
    """Ask the exact active run to finish after its completed editor work."""
    run = _RUNS.get(session_id)
    if not expected_run_id or run is None or run.run_id != expected_run_id:
        return False
    if run.status != AGENT_RUN_RUNNING or not run.task or run.task.done():
        return False
    run.finish_requested = True
    run.finish_event.set()
    return True


def should_finish(session_id: str) -> bool:
    run = _RUNS.get(session_id)
    return bool(run and run.status == AGENT_RUN_RUNNING and run.finish_requested)


def get_finish_event(session_id: str) -> Optional[asyncio.Event]:
    run = _RUNS.get(session_id)
    return run.finish_event if run and run.status == AGENT_RUN_RUNNING else None


# ---------------------------------------------------------------------------
# In-flight turn markers (research items M31 / O46)
#
# One small JSON file per detached run, written when the run starts and
# removed when its drain task ends (done, error or stopped: all of those save
# what the turn produced). A marker that is still on disk at the next startup
# belongs to a turn the previous process never finished: a crash, kill -9 or
# power loss. ``recover_interrupted_turns`` turns each such marker into the
# same stopped assistant message a mid-stream disconnect produces, so the UI
# shows "[Message interrupted]" with its Resume button. Nothing is resumed
# automatically. Side effects the turn had started are separately recorded as
# INTERRUPTED by src/agent_runtime/effect_log.py.
#
# One file per run (named by the run's random hex id) rather than one shared
# JSON store: runs of different sessions start and end concurrently, and
# separate files avoid a read-modify-write lock on every turn.
# ---------------------------------------------------------------------------

INFLIGHT_MARKER_VERSION = 1
_INFLIGHT_DIRNAME = "agent_runs_inflight"
# Tests point this at a temporary directory.
_INFLIGHT_DIR_OVERRIDE: Optional[str] = None

INTERRUPTED_TURN_CONTENT = (
    "[The server stopped before this reply finished. Partial output, if any, "
    "was not saved. Press Resume to continue.]"
)


def _inflight_dir() -> str:
    if _INFLIGHT_DIR_OVERRIDE:
        return _INFLIGHT_DIR_OVERRIDE
    from src.constants import DATA_DIR

    return os.path.join(DATA_DIR, _INFLIGHT_DIRNAME)


def _marker_path(run_id: str) -> str:
    return os.path.join(_inflight_dir(), f"{run_id}.json")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _write_inflight_marker(session_id: str, run: _Run) -> None:
    record = {
        "version": INFLIGHT_MARKER_VERSION,
        "session_id": session_id,
        "run_id": run.run_id,
        "started_at": _iso(run.started_at),
        "user_message_id": run.user_message_id,
        # H3 preparation: the Odysseus session id is the task id; external
        # harnesses will add their own native session id here.
        "harness_kind": "native",
        "native_session_id": None,
    }
    try:
        from core.atomic_io import atomic_write_json

        atomic_write_json(_marker_path(run.run_id), record, reject_symlink=True)
    except Exception:
        # Recovery bookkeeping must never block a chat turn.
        logger.warning("[agent-run] could not write in-flight marker for %s", session_id, exc_info=True)


def _clear_inflight_marker(run: _Run) -> None:
    try:
        os.unlink(_marker_path(run.run_id))
    except FileNotFoundError:
        pass
    except Exception:
        logger.warning("[agent-run] could not clear in-flight marker %s", run.run_id, exc_info=True)


def list_inflight_markers() -> List[Dict[str, Any]]:
    """Markers on disk, each with its ``_path``. Unreadable files are skipped."""
    out: List[Dict[str, Any]] = []
    try:
        names = sorted(os.listdir(_inflight_dir()))
    except FileNotFoundError:
        return out
    except Exception:
        logger.warning("[agent-run] could not list in-flight markers", exc_info=True)
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(_inflight_dir(), name)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                rec = json.load(fh)
        except Exception:
            rec = None
        if not isinstance(rec, dict) or not rec.get("session_id"):
            rec = {"_invalid": True}
        rec["_path"] = path
        out.append(rec)
    return out


def _turn_already_answered(history: list, user_message_id: Optional[str]) -> bool:
    """True when an assistant message follows the turn's user message, i.e.
    the reply (or its partial) was saved before the process died."""
    start = None
    if user_message_id:
        for idx in range(len(history) - 1, -1, -1):
            md = getattr(history[idx], "metadata", None) or {}
            if md.get("_db_id") == user_message_id:
                start = idx
                break
    if start is None:
        # Unknown or missing id: judge by the last user message.
        for idx in range(len(history) - 1, -1, -1):
            if getattr(history[idx], "role", None) == "user":
                start = idx
                break
    if start is None:
        return True   # nothing to attach an interruption to
    return any(getattr(m, "role", None) == "assistant" for m in history[start + 1:])


def recover_interrupted_turns(
    session_manager, *, goes_on: Callable[[str], bool] = lambda session_id: False,
) -> List[Dict[str, Any]]:
    """Startup sweep: record turns a crashed process left unfinished.

    For each leftover marker whose session still exists, is not incognito and
    has no reply after the turn's user message, append a stopped assistant
    message (``metadata.stopped`` + ``interrupted``) that the chat renders as
    "[Message interrupted]" with Resume. Every processed marker is removed.
    Markers of runs live in this process are left alone. ``goes_on`` names the
    sessions whose answer a background job still brings. Returns one entry per
    marker with the action taken. Never raises.
    """
    results: List[Dict[str, Any]] = []
    live_ids = {r.run_id for r in _RUNS.values()}
    for rec in list_inflight_markers():
        path = rec.pop("_path")
        if rec.get("run_id") in live_ids:
            continue
        action = "invalid" if rec.get("_invalid") else "skipped"
        session_id = rec.get("session_id")
        try:
            if not rec.get("_invalid"):
                try:
                    sess = session_manager.get_session(session_id)
                except Exception:
                    sess = None
                if sess is None:
                    action = "session_missing"
                elif getattr(sess, "is_incognito", False):
                    action = "incognito"
                elif _turn_already_answered(list(getattr(sess, "history", None) or []),
                                            rec.get("user_message_id")):
                    action = "already_answered"
                elif goes_on(session_id):
                    action = "goes_on"
                else:
                    from core.models import ChatMessage

                    metadata = {
                        "stopped": True,
                        "interrupted": True,
                        "interrupted_reason": "server_restart",
                        "run_id": rec.get("run_id"),
                        "run_started_at": rec.get("started_at"),
                        "run_phase": RunPhase.INTERRUPTED.value,
                    }
                    if rec.get("user_message_id"):
                        metadata["user_message_id"] = rec.get("user_message_id")
                    session_manager.add_message(
                        session_id, ChatMessage("assistant", INTERRUPTED_TURN_CONTENT, metadata=metadata)
                    )
                    action = "marked_interrupted"
        except Exception:
            logger.warning("[agent-run] in-flight recovery failed for %s", session_id, exc_info=True)
            action = "error"
        if action != "error":
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            except Exception:
                logger.warning("[agent-run] could not remove marker %s", path, exc_info=True)
        results.append({"session_id": session_id, "run_id": rec.get("run_id"), "action": action})
    marked = sum(1 for r in results if r["action"] == "marked_interrupted")
    if marked:
        logger.info("[agent-run] marked %d turn(s) interrupted by the previous shutdown", marked)
    return results
