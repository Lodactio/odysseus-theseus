"""Calls to tools on external MCP servers that nobody watches being made, such
as a scheduled task that hands its result to one.

:func:`submit` makes them. A call that a model may have chosen waits here until
a person approves it, unless a permission covers it or approval is turned off.
A call to a tool that is denied waits as well, and cannot be approved before a
person has decided about the tool. ``src/tool_permissions.py`` says which. Theseus'
own reads, which cannot wait, ask :func:`may_run_unasked` first. An agent's own
calls in a chat are asked about there, by the same rule.

An approved call is made once. When it is not known what became of it, it is
listed as such, and only a person can make it again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from src.approval import waits_for_a_person
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.tool_permissions import Answer, Decision, ExternalCall, decide, is_external, server_mark

logger = logging.getLogger(__name__)

AREA = "external_tools"

HELD = "held"                # waits for a person
RUNNING = "running"          # approved, and handed to the server
UNCONFIRMED = "unconfirmed"  # it may have run; the server did not confirm it
DONE = "done"
DISCARDED = "discarded"
_LISTED = (HELD, RUNNING, UNCONFIRMED)
_NOT_SENT = "not_sent"       # an outcome only: the call is listed as it was before

_INTERRUPTED = "Theseus stopped during the call"
# How long approving waits for the outcome before it answers "running". The
# call itself goes on, for as long as `mcp_call_timeout_seconds` allows.
_ANSWER_WITHIN_SECONDS = 15

_running: set[asyncio.Task] = set()


@dataclass(frozen=True)
class Outcome:
    status: str
    id: str = ""
    error: str = ""
    denied: str = ""  # why it cannot be approved yet


def _error(code: ErrorCode, message: str) -> ExecutionError:
    return ExecutionError(code, message, area=AREA)


def _approval_is_on() -> bool:
    from src.tool_capabilities import approval_is_off

    return not approval_is_off()


def _decide(caller: Caller, tool: str, arguments: Optional[Mapping[str, Any]], place: str = "") -> Decision:
    """For Theseus' own tools the user's settings and the tool decide."""
    if is_external(tool):
        return decide(caller.user, tool, arguments, place=place)
    from src.tool_capabilities import needs_a_person

    reason = needs_a_person(tool, json.dumps(arguments))
    return Decision(Answer.ASK if reason else Answer.ALLOWED, reason or "")


def _waits(caller: Caller, decision: Decision) -> bool:
    return decision.answer is Answer.DENIED or (
        decision.answer is Answer.ASK and waits_for_a_person(caller, _approval_is_on))


def may_run_unasked(caller: Caller, tool: str, arguments: Mapping[str, Any], *, place: str) -> Decision:
    """``ALLOWED`` when this call may be made now, without a person. Finding a
    tool by its name, or by what its server says, does not make it so."""
    try:
        _require_allowed(caller, tool)
    except ExecutionError as exc:
        return Decision(Answer.DENIED, exc.message)
    decision = _decide(caller, tool, arguments, place)
    if decision.answer is Answer.ASK and not _waits(caller, decision):
        return Decision(Answer.ALLOWED, "", decision.effect)
    return decision


class _NotSent(Exception):
    """Something was changed after it was checked, and the server got nothing."""


def _require_allowed(caller: Caller, tool: str) -> None:
    """What an agent of this user may not call, their tasks may not either."""
    from src.mcp_manager import McpManager
    from src.tool_capabilities import ToolEffect, capabilities_for_tool
    from src.tool_security import owner_is_admin_or_single_user

    parts = tool.split("__", 2)
    if len(parts) != 3 or parts[0] != "mcp" or not parts[1] or not parts[2]:
        raise _error(ErrorCode.INVALID_REQUEST, f"{tool!r} is not the name of an external tool")
    if McpManager.is_builtin(parts[1]):
        # Theseus' own tools, by the effects that Theseus itself has given them.
        if capabilities_for_tool(tool).effects <= {ToolEffect.READ_PRIVATE, ToolEffect.WRITE_PRIVATE}:
            return
        raise _error(ErrorCode.NOT_ALLOWED, f"{tool} cannot be used this way")
    if not owner_is_admin_or_single_user(caller.user):
        raise _error(ErrorCode.NOT_ALLOWED, "Only an administrator can use tools of external servers")


async def submit(caller: Caller, tool: str, arguments: Mapping[str, Any], *, title: str = "", ref: str = "") -> Outcome:
    """Call the tool, or write the call down for a person to approve. Raises
    when the call is not allowed or is not confirmed."""
    _require_allowed(caller, tool)
    decision = await asyncio.to_thread(_decide, caller, tool, arguments)
    if not _waits(caller, decision):
        # Asking is turned off or was not needed, so there is nobody to ask.
        call = ExternalCall(caller.user, settled=decision.answer is Answer.ASK)
        try:
            problem = await _call(tool, arguments, call)
        except _NotSent:
            decision = await asyncio.to_thread(_decide, caller, tool, arguments)
        else:
            if problem:
                raise RuntimeError(f"The external tool did not confirm the call: {problem}")
            return Outcome(DONE)
    return Outcome(HELD, await asyncio.to_thread(_write_down, caller, tool, arguments, title, ref),
                   denied=decision.reason if decision.answer is Answer.DENIED else "")


async def _call(tool: str, arguments: Mapping[str, Any], call: ExternalCall, connection: Any = None) -> str:
    """Make the call once. Returns the problem, or "" when it succeeded. Raises
    _NotSent when its permission no longer holds or, with ``connection``, when
    the server is no longer that one."""
    from src.tool_execution import _normalize_mcp_text_error
    from src.tool_utils import get_mcp_manager

    manager = get_mcp_manager()
    if manager is None:
        return "External tools are not running"
    if connection is None:
        result = await manager.call_tool(tool, dict(arguments), call=call)
    else:
        result = await manager.call_tool(tool, dict(arguments), call=call, expected=connection)
    if not isinstance(result, dict):
        return "The answer could not be read"
    if result.get("failure_kind") in ("resource_identity_denied", "tool_permission_denied"):
        raise _NotSent(str(result.get("error") or ""))
    result = _normalize_mcp_text_error(dict(result))
    if result.get("error") or result.get("exit_code") != 0:
        return str(result.get("error") or result.get("stderr") or result.get("stdout") or "No reason was given")
    return ""


# ── Calls that wait ──


@dataclass(frozen=True)
class _Server:
    name: str = ""
    mark: str = ""           # changes when the server is set up differently
    configuration: str = ""  # the same setup, as a live connection carries it


def _server(tool: str) -> _Server:
    """The tool's server as it is set up now. Empty when there is none."""
    from core.database import McpServer, SessionLocal
    from src.mcp_manager import server_configuration

    with SessionLocal() as db:
        row = db.get(McpServer, tool.split("__", 2)[1])
        if row is None:
            return _Server()
        return _Server(row.name, server_mark(row), server_configuration(
            row.transport, row.url, row.command, json.loads(row.args or "[]"), json.loads(row.env or "{}")))


def _write_down(caller: Caller, tool: str, arguments: Mapping[str, Any], title: str, ref: str) -> str:
    from core.database import HeldAction, SessionLocal

    server = _server(tool)
    with SessionLocal.begin() as db:
        row = HeldAction(id=uuid.uuid4().hex, owner=caller.user, written_by=caller.kind.value, tool=tool,
                         server_name=server.name, server_mark=server.mark, arguments=dict(arguments),
                         title=title, ref=ref, status=HELD)
        db.add(row)
        return row.id


def listing(caller: Caller) -> list[dict[str, Any]]:
    """The user's calls that wait, run, or were not confirmed, newest first."""
    from core.database import HeldAction, SessionLocal

    with SessionLocal() as db:
        rows = (db.query(HeldAction).filter(HeldAction.owner == caller.user, HeldAction.status.in_(_LISTED))
                .order_by(HeldAction.created_at.desc()).all())
        return [{"id": row.id, "status": row.status, "tool": row.tool, "server": row.server_name, "title": row.title,
                 "arguments": row.arguments, "written_by": row.written_by, "error": row.error,
                 "denied": _denied(caller, row.tool),
                 "created_at": row.created_at.isoformat() + "Z"} for row in rows]


def _denied(caller: Caller, tool: str) -> str:
    """Why nobody can approve a call to this tool now, or ""."""
    decision = _decide(caller, tool, None)
    return decision.reason if decision.answer is Answer.DENIED else ""


def _require_person(caller: Caller) -> None:
    if caller.kind is not CallerKind.APP:
        raise _error(ErrorCode.NOT_ALLOWED, "Only a person can decide about a call that waits for approval")


def _change(action_id: str, states: tuple[str, ...], status: str, *, owner: Optional[str] = None, error: str = "",
            forget: bool = False) -> bool:
    """Move a call from one of ``states`` to ``status``. One caller succeeds."""
    from core.database import HeldAction, SessionLocal

    with SessionLocal.begin() as db:
        found = db.query(HeldAction).filter(HeldAction.id == action_id, HeldAction.status.in_(states))
        if owner is not None:
            found = found.filter(HeldAction.owner == owner)
        values: dict[str, Any] = {"status": status, "error": error}
        if forget:
            values["arguments"] = {}
        return bool(found.update(values, synchronize_session=False))


def _get(caller: Caller, action_id: str):
    from core.database import HeldAction, SessionLocal

    with SessionLocal() as db:
        return db.query(HeldAction).filter(HeldAction.id == action_id, HeldAction.owner == caller.user,
                                           HeldAction.status.in_((HELD, UNCONFIRMED))).first()


async def _approved_connection(row) -> Any:
    """The connection that the approved call is made on: this tool, on the
    server as it was set up when the call was written down."""
    from src.tool_utils import get_mcp_manager

    server = await asyncio.to_thread(_server, row.tool)
    if not row.server_mark or server.mark != row.server_mark:
        raise _error(ErrorCode.INVALID_REQUEST,
                     "The server was removed or set up differently since. Discard this and run the task again.")
    manager = get_mcp_manager()
    connection = manager.connection_with(row.tool, server.configuration) if manager is not None else None
    if connection is None:
        raise _error(ErrorCode.UNAVAILABLE,
                     "The server is not connected as it is set up, or no longer has this tool. Nothing was sent.")
    return connection


async def approve(caller: Caller, action_id: str) -> Outcome:
    """Make a call that waits, or make one again that was not confirmed."""
    _require_person(caller)
    row = await asyncio.to_thread(_get, caller, action_id)
    if row is None:
        raise _error(ErrorCode.INVALID_REQUEST, "It was already handled")
    _require_allowed(caller, row.tool)
    denied = await asyncio.to_thread(_denied, caller, row.tool)
    if denied:
        raise _error(ErrorCode.NOT_ALLOWED, denied)
    connection = await _approved_connection(row)
    if not await asyncio.to_thread(_change, action_id, (row.status,), RUNNING, owner=caller.user):
        raise _error(ErrorCode.INVALID_REQUEST, "It was already handled")
    # Goes on when the browser that asked for it is closed.
    task = asyncio.create_task(_run(row, connection))
    _running.add(task)
    task.add_done_callback(_running.discard)
    try:
        outcome = await asyncio.wait_for(asyncio.shield(task), _ANSWER_WITHIN_SECONDS)
    except asyncio.TimeoutError:
        return Outcome(RUNNING, action_id)
    if outcome.status == _NOT_SENT:
        raise _error(ErrorCode.UNAVAILABLE, outcome.error)
    return outcome


async def _run(row, connection: Any) -> Outcome:
    action_id = row.id
    try:
        problem = await _call(row.tool, row.arguments, ExternalCall(row.owner, settled=True), connection)
    except _NotSent:
        problem = "The server, or what you allow its tool, was changed just now. Nothing was sent."
        # An earlier attempt that may have run is still what matters.
        await asyncio.to_thread(_change, action_id, (RUNNING,), row.status, error=row.error or problem)
        return Outcome(_NOT_SENT, action_id, problem)
    except asyncio.CancelledError:
        _change(action_id, (RUNNING,), UNCONFIRMED, error=_INTERRUPTED)
        raise
    except Exception as exc:
        logger.exception("The approved call %s of %s failed", action_id, row.tool)
        problem = str(exc) or type(exc).__name__
    status = UNCONFIRMED if problem else DONE
    await asyncio.to_thread(_change, action_id, (RUNNING,), status, error=problem, forget=not problem)
    return Outcome(status, action_id, problem)


def discard(caller: Caller, action_id: str) -> bool:
    _require_person(caller)
    return _change(action_id, (HELD, UNCONFIRMED), DISCARDED, owner=caller.user, forget=True)


def mark_interrupted() -> int:
    """At startup: calls that were running when Theseus stopped may have been
    made. They are not repeated."""
    from core.database import HeldAction, SessionLocal

    with SessionLocal.begin() as db:
        return db.query(HeldAction).filter(HeldAction.status == RUNNING).update(
            {"status": UNCONFIRMED, "error": _INTERRUPTED}, synchronize_session=False)
