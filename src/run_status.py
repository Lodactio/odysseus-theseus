"""One canonical run-status vocabulary, with mappings from the existing sets.

Odysseus has grown three (four, counting background tool jobs) separate
status vocabularies for "something that runs":

==========================  ==============================================
Source                      Wire values (stored and/or sent to the browser)
==========================  ==============================================
``src/agent_runs.py``       running, done, error, stopped
``src/bg_jobs.py``          running, done, failed
``src/background_tool_jobs``running, ready, delivered, discarded
``src/task_states.py``      queued, running, success, error, skipped, aborted, missed
==========================  ==============================================

Those values are wire values (database columns, JSON records, SSE payloads,
``/api/...`` responses), so they are NOT changed. This module defines the
canonical :class:`RunPhase` set and pure mapping functions from each existing
set, so code that needs to reason about runs of any kind (the harness
contract, goal runners, schedules, an activity view) can compare them without
learning each vocabulary. Map at the edges: read a native status, convert with
``phase_from_*``, never write a canonical phase back into a native field.

``ScheduledTask.status`` (active, paused, completed) describes a schedule, not
a run, and deliberately has no mapping here.

Import-free on purpose (like ``src/task_states.py``) so any layer can use it.
"""
from __future__ import annotations

from enum import Enum
from typing import Optional


class RunPhase(str, Enum):
    """Canonical phase of any run (agent turn, background job, task run)."""

    QUEUED = "queued"
    RUNNING = "running"
    # Waiting states a harness can report while a turn is open. Native
    # Odysseus turns end on an approval or a question today (they do not
    # wait in-turn), so nothing maps onto these yet; they exist so the
    # harness contract and external adapters have a value to report.
    WAITING_PERMISSION = "waiting_permission"
    WAITING_ANSWER = "waiting_answer"
    USAGE_LIMIT = "usage_limit"
    # Terminal phases.
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"      # stopped on purpose (user, replacement, owner gone)
    INTERRUPTED = "interrupted"  # ended by infrastructure (restart, crash), not by choice
    SKIPPED = "skipped"          # never ran (precondition, missed window)
    UNKNOWN = "unknown"          # a native value this module does not know


TERMINAL_PHASES = frozenset({
    RunPhase.SUCCEEDED, RunPhase.FAILED, RunPhase.CANCELLED,
    RunPhase.INTERRUPTED, RunPhase.SKIPPED,
})
WAITING_PHASES = frozenset({
    RunPhase.WAITING_PERMISSION, RunPhase.WAITING_ANSWER, RunPhase.USAGE_LIMIT,
})


def is_terminal(phase: RunPhase) -> bool:
    return phase in TERMINAL_PHASES


# --- agent_runs (detached chat/agent streams) ------------------------------
# Wire values kept here so src/agent_runs.py and its readers share one
# spelling. These are the values ``agent_runs.get_status`` returns.
AGENT_RUN_RUNNING = "running"
AGENT_RUN_DONE = "done"
AGENT_RUN_ERROR = "error"
AGENT_RUN_STOPPED = "stopped"
AGENT_RUN_STATUSES = frozenset({
    AGENT_RUN_RUNNING, AGENT_RUN_DONE, AGENT_RUN_ERROR, AGENT_RUN_STOPPED,
})

_AGENT_RUN_MAP = {
    AGENT_RUN_RUNNING: RunPhase.RUNNING,
    AGENT_RUN_DONE: RunPhase.SUCCEEDED,
    AGENT_RUN_ERROR: RunPhase.FAILED,
    AGENT_RUN_STOPPED: RunPhase.CANCELLED,
}

# --- bg_jobs (#!bg shell jobs) ---------------------------------------------
# Values mirror src/bg_jobs.JOB_STATUS_*; duplicated rather than imported to
# keep this module import-free.
_BG_JOB_MAP = {
    "running": RunPhase.RUNNING,
    "done": RunPhase.SUCCEEDED,
    "failed": RunPhase.FAILED,
}

# --- background_tool_jobs (research and other deferred tool results) -------
# "ready" means the tool finished and its result waits for delivery into the
# chat; "delivered" means the chat received it. Whether the tool itself
# failed is stored in a separate error field, so pass ``error=True`` when the
# caller knows the result is an error.
_BG_TOOL_JOB_MAP = {
    "running": RunPhase.RUNNING,
    "ready": RunPhase.SUCCEEDED,
    "delivered": RunPhase.SUCCEEDED,
    "discarded": RunPhase.CANCELLED,
}

# --- task scheduler TaskRun.status (src/task_states.py) ---------------------
_TASK_RUN_MAP = {
    "queued": RunPhase.QUEUED,
    "running": RunPhase.RUNNING,
    "success": RunPhase.SUCCEEDED,
    "error": RunPhase.FAILED,
    "skipped": RunPhase.SKIPPED,
    "aborted": RunPhase.CANCELLED,
    "missed": RunPhase.SKIPPED,
}
# task_scheduler writes this error prefix when it aborts runs left over from a
# previous server process; those are interruptions, not user cancellations.
_TASK_RUN_RESTART_ERROR_PREFIX = "Server restarted"


def _lookup(table: dict, status: Optional[str]) -> RunPhase:
    return table.get(str(status or "").strip().lower(), RunPhase.UNKNOWN)


def phase_from_agent_run(status: Optional[str]) -> RunPhase:
    return _lookup(_AGENT_RUN_MAP, status)


def phase_from_bg_job(status: Optional[str]) -> RunPhase:
    return _lookup(_BG_JOB_MAP, status)


def phase_from_background_tool_job(status: Optional[str], *, error: bool = False) -> RunPhase:
    phase = _lookup(_BG_TOOL_JOB_MAP, status)
    if error and phase is RunPhase.SUCCEEDED:
        return RunPhase.FAILED
    return phase


def phase_from_task_run(status: Optional[str], *, error: Optional[str] = None) -> RunPhase:
    phase = _lookup(_TASK_RUN_MAP, status)
    if (phase is RunPhase.CANCELLED and error
            and str(error).startswith(_TASK_RUN_RESTART_ERROR_PREFIX)):
        return RunPhase.INTERRUPTED
    return phase
