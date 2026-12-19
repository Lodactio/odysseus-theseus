"""Pre-run check for scheduled tasks.

A task may carry a shell command (``ScheduledTask.precheck_command``) that
runs before the run is marked running and before any model call. It makes
polling cheap: the agent runs only when something changed.

Exit codes:

* 0 runs the task.
* 2 skips the run (the run row is marked ``skipped``; no model is called).
* anything else, a timeout or a launch failure is an error for this run.

A line ``next_check=<ISO 8601 time>`` on stdout sets the task's next check
time (``next_run``) instead of the schedule's own next time. A time in the
past, or one that does not parse, is ignored.

The command runs through the same contained launcher as scheduled shell
actions (``run_local``): an authority snapshot sealed for exactly this
command when an admin saved it, restored and bound at run time, then
``_run_owned_command`` with ``tool="bash"``. Only owners with admin task
privileges may set or run it, the same policy as shell task actions.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

TIMEOUT_KEY = "task_precheck_timeout_seconds"
DEFAULT_TIMEOUT_SECONDS = 60
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 3600

# Security guards (fixed): longest command accepted, and how much check
# output is kept on the run row.
MAX_COMMAND_CHARS = 4000
MAX_OUTPUT_CHARS = 2000

EXIT_RUN = 0
EXIT_SKIP = 2

RUN = "run"
SKIP = "skip"
ERROR = "error"

# The sealed operation class: the precheck is sealed and checked exactly as a
# ``run_local`` action whose input is the command.
SEAL_TASK_TYPE = "action"
SEAL_ACTION = "run_local"

_NEXT_CHECK_RE = re.compile(r"^\s*next_check\s*=\s*(\S+)\s*$", re.MULTILINE)


def _setting(key: str, default):
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def timeout_seconds() -> int:
    raw = _setting(TIMEOUT_KEY, DEFAULT_TIMEOUT_SECONDS)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS
    if value != value:  # NaN
        return DEFAULT_TIMEOUT_SECONDS
    return int(max(MIN_TIMEOUT_SECONDS, min(value, MAX_TIMEOUT_SECONDS)))


def normalize_command(command: Optional[str]) -> Optional[str]:
    """Strip; empty means no check. Raises ValueError when too long."""
    text = (command or "").strip()
    if not text:
        return None
    if len(text) > MAX_COMMAND_CHARS:
        raise ValueError(f"Pre-run check is longer than {MAX_COMMAND_CHARS} characters")
    return text


def parse_next_check(output: str, *, now: datetime) -> Optional[datetime]:
    """Last ``next_check=`` line on stdout as naive UTC, if it is in the future."""
    matches = _NEXT_CHECK_RE.findall(output or "")
    if not matches:
        return None
    raw = matches[-1]
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00") if raw.endswith("Z") else raw)
    except ValueError:
        logger.info("Ignoring unparsable next_check=%r from pre-run check", raw[:80])
        return None
    if when.tzinfo is not None:
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    if when <= now:
        return None
    return when


@dataclass(frozen=True)
class PrecheckOutcome:
    decision: str                       # RUN | SKIP | ERROR
    exit_code: Optional[int]
    output: str = ""
    next_check: Optional[datetime] = None
    pause: bool = False                 # policy failure: pause the task

    def summary(self) -> str:
        if self.decision == SKIP:
            head = "Skipped by pre-run check (exit 2)"
        elif self.decision == RUN:
            head = "Pre-run check passed (exit 0)"
        else:
            code = "no exit code" if self.exit_code is None else f"exit {self.exit_code}"
            head = f"Pre-run check failed ({code})"
        body = (self.output or "").strip()
        if body:
            return f"{head}: {body}"[:MAX_OUTPUT_CHARS]
        return head


def classify(exit_code: Optional[int], output: str, *, now: datetime) -> PrecheckOutcome:
    text = (output or "")[-MAX_OUTPUT_CHARS:]
    if exit_code == EXIT_RUN:
        decision = RUN
    elif exit_code == EXIT_SKIP:
        decision = SKIP
    else:
        decision = ERROR
    next_check = parse_next_check(output, now=now) if decision != ERROR else None
    return PrecheckOutcome(decision, exit_code, text, next_check)


def seal(request_sealer, command: str) -> str:
    """Seal an authority snapshot for exactly ``command``.

    ``request_sealer(prompt, task_type, action)`` is the route's own sealing
    function, so a precheck gets the same ingress rules as a shell action.

    When that snapshot grants exactly this bash command but carries no
    native bash backend or launch scope (a direct admin save outside an
    agent run), they are sealed here, at save time, the way
    ``seal_task_authority`` seals the Cookbook producer for its admin
    ingress. Without them the contained launcher refuses to start. A
    snapshot that does not grant the command is returned unchanged, so a
    model-created check stays capped by its parent."""
    sealed = request_sealer(command, SEAL_TASK_TYPE, SEAL_ACTION)
    try:
        return _with_launch_scope(sealed, command)
    except (ValueError, TypeError, KeyError, OSError, RuntimeError):
        logger.warning("Could not seal a launch scope for a pre-run check", exc_info=True)
        return sealed


def _with_launch_scope(sealed: str, command: str) -> str:
    import json
    from dataclasses import replace

    from src.agent_runtime.authority import RequestAuthority, task_operation
    from src.agent_runtime.process_resources import seal_launch_scopes
    from src.agent_runtime.resources import NativeBackendResource

    value = json.loads(sealed)
    authority = RequestAuthority.from_dict(value["authority"])
    if not authority.permits(task_operation(SEAL_TASK_TYPE, SEAL_ACTION, command)):
        return sealed
    backend = NativeBackendResource("bash")
    if any(s.backend == backend for s in authority.launch_scopes):
        return sealed
    if not authority.resource_roots:
        return sealed  # no workspace to launch in; the run reports it
    with_backend = replace(authority, backend_resources=tuple(dict.fromkeys(
        (*authority.backend_resources, backend))))
    scopes = tuple(s for s in seal_launch_scopes(with_backend) if s.backend == backend)
    widened = replace(with_backend, launch_scopes=(*authority.launch_scopes, *scopes))
    value["authority"] = widened.to_dict()
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


async def _run_command(command: str, authority, timeout: int) -> dict:
    """Run through the contained launcher used by scheduled shell actions."""
    from src.agent_runtime.authority import bind_request_authority, task_operation
    from src.agent_runtime.process_resources import bind_process_operation, resolve_process_operation
    from src.agent_runtime.resources import NativeBackendResource
    from src.agent_tools.subprocess_tools import _run_owned_command

    operation = task_operation(SEAL_TASK_TYPE, SEAL_ACTION, command)
    with bind_request_authority(authority) as effective:
        bound = resolve_process_operation(effective, operation, NativeBackendResource("bash"))
        with bind_process_operation(bound):
            return await _run_owned_command(
                command,
                {"owner": effective.owner, "session_id": effective.session_id},
                tool="bash",
                timeout=timeout,
            )


def _disabled_by_operator() -> bool:
    disabled = _setting("disabled_tools", []) or []
    return isinstance(disabled, (list, tuple, set)) and "bash" in disabled


async def run_precheck(task, *, now: datetime) -> PrecheckOutcome:
    """Run ``task.precheck_command`` and classify the result.

    Policy failures come back as ERROR outcomes; the caller decides what to
    record. ``now`` is naive UTC."""
    command = (getattr(task, "precheck_command", None) or "").strip()
    if not command:
        return PrecheckOutcome(RUN, None)

    from src.task_action_policy import owner_has_admin_task_privileges

    if not owner_has_admin_task_privileges(getattr(task, "owner", None)):
        return PrecheckOutcome(ERROR, None, "Pre-run checks require admin privileges", pause=True)
    if _disabled_by_operator():
        return PrecheckOutcome(ERROR, None, "Pre-run check needs the bash tool, which is disabled")

    from src.agent_runtime.authority import restore_task_authority, task_operation

    authority = restore_task_authority(
        getattr(task, "precheck_authority_json", None), command,
        SEAL_TASK_TYPE, SEAL_ACTION, owner=getattr(task, "owner", None))
    operation = task_operation(SEAL_TASK_TYPE, SEAL_ACTION, command)
    if not authority.owner_is_current() or not authority.permits(operation):
        return PrecheckOutcome(
            ERROR, None,
            "Pre-run check has no matching server authority; save the task again to re-authorize it",
            pause=True)

    timeout = timeout_seconds()
    try:
        result = await _run_command(command, authority, timeout)
    except (ValueError, OSError, RuntimeError) as exc:
        return PrecheckOutcome(ERROR, None, f"{type(exc).__name__}: {exc}")
    if not isinstance(result, dict):
        return PrecheckOutcome(ERROR, None, "Pre-run check returned no result")
    if result.get("timed_out"):
        return PrecheckOutcome(ERROR, None, f"Pre-run check timed out after {timeout}s")
    exit_code = result.get("exit_code")
    if not isinstance(exit_code, int):
        exit_code = None
    output = str(result.get("output") or result.get("stdout") or result.get("error") or "")
    return classify(exit_code, output, now=now)
