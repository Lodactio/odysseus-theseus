"""What a person allows an agent to do with a tool of an external server.

Connecting a server grants nothing. A person decides about each of its tools,
and :func:`decide` is asked before every call: by the chat, by scheduled tasks
(``src/external_actions.py``) and, just before the call is sent, by
``McpManager.call_tool``. It answers

* ``DENIED`` when nobody has decided, a person switched the tool off, or the
  server, its sign-in or the tool changed since the decision;
* ``ASK`` when a person has to approve this one call;
* ``ALLOWED`` when a permission covers it.

A permission covers the work of the person who gave it, in the places it names,
with inputs inside its limits. Only a person gives one. What a server says about
its own tool can make the answer stricter, never looser. Anything that cannot be
read counts as no permission.

Decision 16 in docs/theseus/decisions/0004-execution-contract.md.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import unicodedata
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from functools import wraps
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError

logger = logging.getLogger(__name__)

AREA = "tool_permissions"
_OPERATION = "external_tool"
_NOT_AN_ADMINISTRATOR = "Only an administrator can use tools of external servers."


class Answer(str, Enum):
    ALLOWED = "allowed"
    ASK = "ask"
    DENIED = "denied"


class Effect(str, Enum):
    """What the person says the tool does, from mild to severe."""

    READ = "read"
    CHANGE = "change"
    # Deletes, merges, publishes, pays or changes who has access. Never allowed
    # without asking.
    HIGH_IMPACT = "high_impact"


_SEVERITY = {effect: rank for rank, effect in enumerate(Effect)}

# Where a permission applies. A place that says nothing about itself has none,
# so a tool that is allowed in chats asks there.
CHATS = "chats"
CHECK_INS = "check_ins"
_PLACES = frozenset({CHATS, CHECK_INS})
YOU = "you"  # the person's own call, see run_once

_DENIED_BY_YOU = "You denied this tool in Settings > Integrations."
_CHANGED_SINCE_OPENED = "The tool changed since you opened it. Look at it again."

_place: ContextVar[str] = ContextVar("tool_permission_place", default="")


@contextmanager
def used_in(place: str) -> Iterator[None]:
    """Say where the calls made inside come from."""
    token = _place.set(place)
    try:
        yield
    finally:
        _place.reset(token)


@dataclass(frozen=True)
class Decision:
    answer: Answer
    reason: str = ""
    effect: Optional[Effect] = None
    undecided: bool = False  # denied only because the person has yet to decide


@dataclass(frozen=True)
class ExternalCall:
    """Who a call is made for. ``settled`` says that a person approved this very
    call, so that ``ASK`` is answered. No setting does that, and nothing here
    answers ``DENIED``. ``seen`` is set only by :func:`run_once`: the person
    makes this call themselves, for the tool with this mark."""

    user: str
    place: str = ""
    settled: bool = False
    seen: str = ""


def _error(code: ErrorCode, message: str) -> ExecutionError:
    return ExecutionError(code, message, area=AREA)


# ── The tool and its server as they are now ──


@dataclass(frozen=True)
class _Now:
    server_id: str
    tool: str
    setup_mark: str
    tool_mark: str
    row: Mapping[str, Any]


class _Unavailable(Exception):
    """Why the tool cannot be used whatever a person decided."""


def is_external(tool: Any) -> bool:
    """Whether this names a tool on a server that somebody added."""
    from src.mcp_manager import McpManager

    if not isinstance(tool, str) or not tool.startswith("mcp__"):
        return False
    return not McpManager.is_builtin(tool.split("__", 2)[1])


def _parts(tool: str) -> tuple[str, str]:
    parts = tool.split("__", 2)
    if len(parts) != 3 or not parts[1] or not parts[2] or any(
            c.isspace() or unicodedata.category(c) in ("Cc", "Cs") for c in tool):
        raise _Unavailable(f"{tool!r} is not the name of an external tool.")
    return parts[1], parts[2]


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def server_mark(server: Any) -> str:
    """Changes when the server is set up differently or signed in to anew. A
    renewal of the same sign-in does not change it."""
    setup = [server.transport, server.url, server.command, server.args, server.env, server.oauth_config]
    if server.oauth_tokens:
        sign_in = json.loads(server.oauth_tokens).get("sign_in")
        if sign_in:
            setup.append(sign_in)
    return hashlib.sha256(json.dumps(setup).encode()).hexdigest()


def _hints(row: Mapping[str, Any]) -> dict[str, Any]:
    hints = row.get("annotations")
    if hints is None:
        return {}
    return dict(hints) if isinstance(hints, Mapping) else hints.model_dump(exclude_none=True)


def tool_mark(row: Mapping[str, Any]) -> str:
    """Changes with anything that Theseus takes from the server about its tool."""
    return _digest([row.get("name"), row.get("description"), row.get("input_schema"), _hints(row),
                    row.get("ui_resource_uri")])


@dataclass(frozen=True)
class _Server:
    name: str
    enabled: bool
    switched_off: frozenset[str]
    configuration: str
    mark: str


def _names(server_id: str, switched_off: Iterable[str]) -> frozenset[str]:
    """Tools were switched off by their name or their full name."""
    return frozenset(name.removeprefix(f"mcp__{server_id}__") for name in switched_off)


def _server(db: Any, server_id: str) -> Optional[_Server]:
    from core.database import McpServer
    from src.mcp_manager import server_configuration

    row = db.get(McpServer, server_id)
    if row is None:
        return None
    return _Server(row.name, bool(row.is_enabled), _names(server_id, json.loads(row.disabled_tools or "[]")),
                   server_configuration(row.transport, row.url, row.command, json.loads(row.args or "[]"),
                                        json.loads(row.env or "{}")), server_mark(row))


def _now_on(server: Optional[_Server], manager: Any, tool: str, *, also_denied: bool = False) -> _Now:
    server_id, name = _parts(tool)
    if server is None:
        raise _Unavailable("Its server is no longer set up.")
    if not server.enabled:
        raise _Unavailable(f"The server {server.name} is switched off.")
    if name in server.switched_off and not also_denied:
        raise _Unavailable(_DENIED_BY_YOU)
    # The live connection must be the one that this setup describes.
    row = manager.tool_on(tool, server.configuration) if manager is not None else None
    if row is None:
        raise _Unavailable(f"The server {server.name} is not connected as it is set up, has announced other tools "
                           "that are not read yet, or no longer has this tool.")
    return _Now(server_id, name, server.mark, tool_mark(row), row)


def _now(db: Any, manager: Any, tool: str, *, also_denied: bool = False) -> _Now:
    return _now_on(_server(db, _parts(tool)[0]), manager, tool, also_denied=also_denied)


# ── The decision ──


def _at_least(effect: Effect, row: Mapping[str, Any]) -> Effect:
    """The person's word, or the server's or the name's when that is stricter."""
    from src.mcp_manager import mcp_tool_name_has_high_impact

    hints = _hints(row)
    if hints.get("destructiveHint") is True or mcp_tool_name_has_high_impact(row.get("name")):
        return Effect.HIGH_IMPACT
    if hints.get("readOnlyHint") is False:
        return max(effect, Effect.CHANGE, key=_SEVERITY.__getitem__)
    return effect


def _beyond_limits(limits: Any, arguments: Mapping[str, Any]) -> str:
    """Which input the permission does not cover, or ""."""
    if not isinstance(limits, Mapping) or not all(isinstance(allowed, list) for allowed in limits.values()):
        raise ValueError("a limit must be a list of values")
    for name, allowed in limits.items():
        # json.dumps, because in Python 1 == True.
        given = {json.dumps(value, sort_keys=True) for value in allowed}
        if name not in arguments or json.dumps(arguments[name], sort_keys=True) not in given:
            return str(name)
    return ""


def _expired(until: Optional[datetime]) -> bool:
    return until is not None and until <= datetime.now(timezone.utc).replace(tzinfo=None)


def _user(name: Optional[str]) -> str:
    """Account names as the request authority writes them."""
    return str(name or "").strip().casefold()


def _find(db: Any, user: str, tool: str) -> Any:
    from core.database import OperationPermission

    return db.query(OperationPermission).filter(
        OperationPermission.owner == _user(user), OperationPermission.operation == _OPERATION,
        OperationPermission.target == tool).one_or_none()


def _judge(row: Any, now: _Now, arguments: Optional[Mapping[str, Any]], place: str) -> Decision:
    if row is None:
        return Decision(Answer.DENIED, "Nobody has decided about this tool yet. Decide in Settings > Integrations.",
                        undecided=True)
    if Answer(row.answer) is Answer.DENIED:
        return Decision(Answer.DENIED, _DENIED_BY_YOU)
    if row.setup_mark != now.setup_mark:
        return Decision(Answer.DENIED, "Its server was set up or signed in to differently since you decided about "
                                       "this tool. Decide again in Settings > Integrations.", undecided=True)
    if row.tool_mark != now.tool_mark:
        return Decision(Answer.DENIED, "The server changed this tool since you decided about it. "
                                       "Decide again in Settings > Integrations.", undecided=True)
    effect = _at_least(Effect(row.effect), now.row) if row.effect else None
    if Answer(row.answer) is Answer.ASK:
        return Decision(Answer.ASK, "You chose to be asked each time about this external tool.", effect)
    if Answer(row.answer) is not Answer.ALLOWED or effect is None:
        raise ValueError("not a permission")
    if effect is Effect.HIGH_IMPACT:
        return Decision(Answer.ASK, "This external tool can have a high impact, so it needs your approval.", effect)
    if _expired(row.until):
        return Decision(Answer.ASK, "Your permission for this external tool has ended.", effect)
    if place not in row.places:
        return Decision(Answer.ASK, "Your permission for this external tool does not cover this use of it.", effect)
    if arguments is None:
        return Decision(Answer.ALLOWED, "", effect)
    beyond = _beyond_limits(row.limits, arguments)
    if beyond:
        return Decision(Answer.ASK, f"Your permission for this external tool does not cover this value of {beyond!r}.",
                        effect)
    return Decision(Answer.ALLOWED, "", effect)


def _manager(manager: Any) -> Any:
    if manager is not None:
        return manager
    from src.tool_utils import get_mcp_manager

    return get_mcp_manager()


def decide(user: str, tool: str, arguments: Optional[Mapping[str, Any]] = None, *, place: Optional[str] = None,
           manager: Any = None) -> Decision:
    """The answer for one call, or, without ``arguments``, for the tool."""
    from core.database import SessionLocal
    from src.tool_security import owner_is_admin_or_single_user

    try:
        if not owner_is_admin_or_single_user(user):
            return Decision(Answer.DENIED, _NOT_AN_ADMINISTRATOR)
        with SessionLocal() as db:
            now = _now(db, _manager(manager), tool)
            return _judge(_find(db, user, tool), now, arguments, _place.get() if place is None else place)
    except _Unavailable as exc:
        return Decision(Answer.DENIED, str(exc))
    except Exception:
        logger.warning("The permission for %s could not be read", tool, exc_info=True)
        return Decision(Answer.DENIED, "The permission for this tool could not be read.")


def decide_all(user: str, manager: Any, *, place: Optional[str] = None) -> dict[str, Decision]:
    """What :func:`decide` answers for each external tool that is connected,
    with one look at the database."""
    from core.database import OperationPermission, SessionLocal
    from src.tool_security import owner_is_admin_or_single_user

    tools = [row["qualified_name"] for row in manager.get_all_tools() if is_external(row["qualified_name"])]
    if not tools:
        return {}
    place = _place.get() if place is None else place
    unreadable = Decision(Answer.DENIED, "The permission for this tool could not be read.")
    try:
        if not owner_is_admin_or_single_user(user):
            return dict.fromkeys(tools, Decision(Answer.DENIED, _NOT_AN_ADMINISTRATOR))
        servers: dict[str, Any] = {}
        decisions = {}
        with SessionLocal() as db:
            rows = {row.target: row for row in db.query(OperationPermission).filter(
                OperationPermission.owner == _user(user), OperationPermission.operation == _OPERATION)}
            for tool in tools:
                try:
                    server_id = _parts(tool)[0]
                    if server_id not in servers:
                        servers[server_id] = _server(db, server_id)
                    decisions[tool] = _judge(
                        rows.get(tool), _now_on(servers[server_id], manager, tool), None, place)
                except _Unavailable as exc:
                    decisions[tool] = Decision(Answer.DENIED, str(exc))
                except Exception:
                    logger.warning("The permission for %s could not be read", tool, exc_info=True)
                    decisions[tool] = unreadable
        return decisions
    except Exception:
        logger.warning("The permissions for external tools could not be read", exc_info=True)
        return dict.fromkeys(tools, unreadable)


def refusal(call: Optional[ExternalCall], tool: str, arguments: Mapping[str, Any], manager: Any) -> str:
    """Why this call must not be sent now, or "". The last check before a call
    leaves: what was true when it was asked for may have changed."""
    if call is None:
        return "Nobody is named for whom this external tool is called."
    if call.seen:
        return _refusal_of_own_call(call, tool, manager)
    decision = decide(call.user, tool, arguments, place=call.place, manager=manager)
    if decision.answer is Answer.ALLOWED or (decision.answer is Answer.ASK and call.settled):
        return ""
    return decision.reason


def _refusal_of_own_call(call: ExternalCall, tool: str, manager: Any) -> str:
    from core.database import SessionLocal
    from src.tool_security import owner_is_admin_or_single_user

    try:
        if not owner_is_admin_or_single_user(call.user):
            return _NOT_AN_ADMINISTRATOR
        with SessionLocal() as db:
            now = _now(db, _manager(manager), tool)
            row = _find(db, call.user, tool)
            if row is not None and Answer(row.answer) is Answer.DENIED:
                return _DENIED_BY_YOU
        return "" if _seen_mark(now.setup_mark, now.tool_mark) == call.seen else _CHANGED_SINCE_OPENED
    except _Unavailable as exc:
        return str(exc)
    except Exception:
        logger.warning("Whether %s may be called could not be read", tool, exc_info=True)
        return "The permission for this tool could not be read."


def current_place() -> str:
    return _place.get()


def effects(manager: Any, tools: Optional[Iterable[str]] = None) -> dict[str, Effect]:
    """What external tools do, by the most severe word of everyone who decided
    about them as they are now. Only tools that somebody described are in it.
    This describes the tools. It allows nothing."""
    from core.database import OperationPermission, SessionLocal

    said: dict[str, Effect] = {}
    try:
        servers: dict[str, Any] = {}
        with SessionLocal() as db:
            query = db.query(OperationPermission).filter(
                OperationPermission.operation == _OPERATION, OperationPermission.effect != "")
            if tools is not None:
                query = query.filter(OperationPermission.target.in_(list(tools)))
            for row in query:
                try:
                    server_id = _parts(row.target)[0]
                    if server_id not in servers:
                        servers[server_id] = _server(db, server_id)
                    now = _now_on(servers[server_id], manager, row.target)
                except _Unavailable:
                    continue
                if (row.setup_mark, row.tool_mark) == (now.setup_mark, now.tool_mark):
                    said[row.target] = max(said.get(row.target, Effect.READ), _at_least(Effect(row.effect), now.row),
                                           key=_SEVERITY.__getitem__)
        return said
    except Exception:
        logger.warning("What external tools do could not be read", exc_info=True)
        return {}


def effect_of(tool: str) -> Optional[Effect]:
    return effects(_manager(None), [tool]).get(tool)


def denied_tools(user: str, manager: Any) -> dict[str, set[str]]:
    """The external tools, by server, that an agent of this user is not shown."""
    denied: dict[str, set[str]] = {}
    for tool, decision in decide_all(user, manager).items():
        if decision.answer is Answer.DENIED:
            _prefix, server_id, name = tool.split("__", 2)
            denied.setdefault(server_id, set()).add(name)
    return denied


# Never equal to a mark, so what ended stays ended when the change is undone.
_ENDED = ""


def end_outdated(server_id: str, manager: Any = None) -> None:
    """End the permissions of a server that is set up differently, or whose
    tools changed, since they were given. Called after such a change: changing
    it back must not bring a permission back."""
    from core.database import OperationPermission, SessionLocal

    try:
        with SessionLocal.begin() as db:
            server = _server(db, server_id)
            for row in db.query(OperationPermission).filter(
                    OperationPermission.operation == _OPERATION, _on_server(server_id)):
                if server is None or row.setup_mark != server.mark:
                    row.setup_mark = _ENDED
                    continue
                try:
                    if manager is not None and row.tool_mark != _now_on(server, manager, row.target).tool_mark:
                        row.tool_mark = _ENDED
                except _Unavailable:
                    pass
    except Exception:
        # They do not hold while the change lasts, which every call checks.
        logger.warning("The permissions for server %s could not be ended", server_id, exc_info=True)


# ── What a person decides ──


def _require_person(caller: Caller) -> None:
    if caller.kind is not CallerKind.APP:
        raise _error(ErrorCode.NOT_ALLOWED, "Only a person can decide what an agent may do")
    from src.tool_security import owner_is_admin_or_single_user

    if not owner_is_admin_or_single_user(caller.user):
        raise _error(ErrorCode.NOT_ALLOWED, "Only an administrator can use tools of external servers")


def _external_parts(tool: str) -> tuple[str, str]:
    try:
        if is_external(tool):
            return _parts(tool)
    except _Unavailable:
        pass
    raise _error(ErrorCode.INVALID_REQUEST, f"{tool!r} is not the name of an external tool")


def _again_when_first(save: Callable[..., None]) -> Callable[..., None]:
    """Two first decisions about a tool can meet. The later one then finds the
    other one's row."""
    @wraps(save)
    def saved(*args: Any, **kwargs: Any) -> None:
        for _ in range(4):
            try:
                return save(*args, **kwargs)
            except IntegrityError:
                pass
        raise _error(ErrorCode.UNAVAILABLE, "Someone else is deciding about this tool. Try again.")
    return saved


@_again_when_first
def _save(caller: Caller, tool: str, seen: str, values: Mapping[str, Any], *, only_undecided: bool = False) -> None:
    from core.database import OperationPermission, SessionLocal

    _require_person(caller)
    _external_parts(tool)
    with SessionLocal.begin() as db:
        try:
            now = _now(db, _manager(None), tool, also_denied=True)
        except _Unavailable as exc:
            raise _error(ErrorCode.UNAVAILABLE, str(exc)) from exc
        if seen != _seen_mark(now.setup_mark, now.tool_mark):
            raise _error(ErrorCode.INVALID_REQUEST, _CHANGED_SINCE_OPENED)
        if values["answer"] is Answer.ALLOWED and _at_least(values["effect"], now.row) is Effect.HIGH_IMPACT:
            raise _error(ErrorCode.INVALID_REQUEST, "A tool with a high impact can only ask each time")
        row = _find(db, caller.user, tool)
        if only_undecided:
            is_off = now.tool in _server(db, now.server_id).switched_off
            if is_off or not _judge(row, now, None, "").undecided:
                if not is_off and row.answer == values["answer"].value:
                    return
                raise _error(ErrorCode.INVALID_REQUEST, "You decided about this tool in the meantime.")
        _switch_on(db, tool)
        if row is None:
            row = OperationPermission(id=uuid.uuid4().hex, owner=_user(caller.user), operation=_OPERATION, target=tool)
            db.add(row)
        effect = values["effect"]
        row.answer, row.effect = values["answer"].value, effect.value if effect else ""
        row.setup_mark, row.tool_mark = now.setup_mark, now.tool_mark
        row.places, row.limits, row.until = values["places"], values["limits"], values["until"]


def _seen_mark(setup: str, tool: str) -> str:
    return _digest([setup, tool])


def mark_of(tool: str) -> str:
    """Names the tool as it is now. A decision is about what the person saw, so
    it takes this mark and fails when the tool has changed since."""
    from core.database import SessionLocal

    with SessionLocal() as db:
        try:
            now = _now(db, _manager(None), tool, also_denied=True)
        except _Unavailable as exc:
            raise _error(ErrorCode.UNAVAILABLE, str(exc)) from exc
    return _seen_mark(now.setup_mark, now.tool_mark)


def current_mark(tool: Any) -> str:
    """:func:`mark_of`, or "" for what is no external tool or cannot be used."""
    try:
        return mark_of(tool) if is_external(tool) else ""
    except Exception:
        return ""


def ask_each_time(caller: Caller, tool: str, seen: str, *, effect: Optional[Effect] = None,
                  only_undecided: bool = False) -> None:
    """Let agents ask for this tool. A person approves every call."""
    _save(caller, tool, seen, {"answer": Answer.ASK, "effect": effect and Effect(effect), "places": [],
                               "limits": {}, "until": None}, only_undecided=only_undecided)


def _exact(number: str) -> int:
    if abs(int(number)) >= 2 ** 53:
        raise ValueError("a browser would show and send another number")
    return int(number)


def check_limits(limits: Mapping[str, list]) -> None:
    """ValueError or TypeError unless they are lists of values that every
    interface can show and send back as they are."""
    _beyond_limits(limits, {})
    written = json.dumps(dict(limits), allow_nan=False, ensure_ascii=False)
    written.encode()  # fails for half a character
    json.loads(written, parse_int=_exact)


def allow(caller: Caller, tool: str, seen: str, *, effect: Effect, limits: Mapping[str, list],
          places: Iterable[str] = (CHATS,), until: Optional[datetime] = None) -> None:
    """Let agents use this tool without asking. ``limits`` names the values that
    an input may have; {} is no limit."""
    places = sorted(set(places))
    if not places or not _PLACES.issuperset(places):
        raise _error(ErrorCode.INVALID_REQUEST, "Say where the permission applies")
    try:
        check_limits(limits)
    except (TypeError, ValueError) as exc:
        raise _error(ErrorCode.INVALID_REQUEST, "A limit is a list of the values that an input may have, as plain "
                                                "text or numbers below 2^53") from exc
    if until is not None and until.tzinfo is not None:
        try:
            until = until.astimezone(timezone.utc).replace(tzinfo=None)
        except OverflowError as exc:
            raise _error(ErrorCode.INVALID_REQUEST, "The end is too far away") from exc
    _save(caller, tool, seen, {"answer": Answer.ALLOWED, "effect": Effect(effect), "places": places,
                               "limits": dict(limits), "until": until})


@_again_when_first
def deny(caller: Caller, tool: str) -> None:
    """Never let agents use this tool, whatever its server makes of it later."""
    from core.database import OperationPermission, SessionLocal

    _require_person(caller)
    server_id, _name = _external_parts(tool)
    with SessionLocal.begin() as db:
        if _server(db, server_id) is None:
            raise _error(ErrorCode.UNAVAILABLE, "Its server is no longer set up.")
        row = _find(db, caller.user, tool)
        if row is None:
            row = OperationPermission(id=uuid.uuid4().hex, owner=_user(caller.user), operation=_OPERATION, target=tool)
            db.add(row)
        row.answer, row.effect, row.setup_mark, row.tool_mark = Answer.DENIED.value, "", _ENDED, _ENDED
        row.places, row.limits, row.until = [], {}, None


def _switch_on(db: Any, tool: str) -> None:
    """Before there were permissions, a tool was switched off for everyone.
    That counts as denied until an administrator decides about the tool."""
    from core.database import McpServer

    _prefix, server_id, name = tool.split("__", 2)
    server = db.get(McpServer, server_id)
    off = json.loads(server.disabled_tools or "[]")
    if name in _names(server_id, off):
        rest = [other for other in off if other not in (name, tool)]
        server.disabled_tools = json.dumps(rest) if rest else None


def switched_off(db: Any, server_id: str, tools: Iterable[str]) -> None:
    """An administrator switched these tools off for everyone. That ends what
    was allowed, so that switching one on again brings no permission back."""
    from core.database import OperationPermission

    targets = [f"mcp__{server_id}__{name}" for name in _names(server_id, tools)]
    db.query(OperationPermission).filter(
        OperationPermission.operation == _OPERATION, OperationPermission.target.in_(targets)).update(
        {"setup_mark": _ENDED}, synchronize_session=False)


async def run_once(caller: Caller, tool: str, seen: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The person uses the tool themselves. It gives agents nothing."""
    _require_person(caller)
    if not is_external(tool) or not seen:
        raise _error(ErrorCode.INVALID_REQUEST, "Say which external tool to run")
    manager = _manager(None)
    if manager is None:
        raise _error(ErrorCode.UNAVAILABLE, "External tools are not running")
    call = ExternalCall(caller.user, YOU, seen=seen)
    reason = await asyncio.to_thread(_refusal_of_own_call, call, tool, manager)
    if reason:
        raise _error(ErrorCode.UNAVAILABLE, reason)
    result = await manager.call_tool(tool, dict(arguments), call=call)
    if result.get("failure_kind") == "tool_permission_denied":
        raise _error(ErrorCode.UNAVAILABLE, str(result["error"]))
    return result


def withdraw(caller: Caller, tool: str) -> bool:
    """Back to "not decided yet", from the next call on. A tool that you denied
    stays out of reach of agents either way."""
    from core.database import OperationPermission, SessionLocal

    _require_person(caller)
    # Also for names that cannot be used: a tool with one may be switched off.
    parts = tool.split("__", 2)
    if not is_external(tool) or len(parts) != 3 or not parts[2] or re.search("[\ud800-\udfff]", tool):
        raise _error(ErrorCode.INVALID_REQUEST, f"{tool!r} is not the name of an external tool")
    with SessionLocal.begin() as db:
        if _server(db, parts[1]) is not None:
            _switch_on(db, tool)
        return bool(db.query(OperationPermission).filter(
            OperationPermission.owner == _user(caller.user), OperationPermission.operation == _OPERATION,
            OperationPermission.target == tool).delete(synchronize_session=False))


def _on_server(server_id: str, column: Any = None) -> Any:
    from core.database import OperationPermission

    prefix = f"mcp__{server_id}__"
    column = OperationPermission.target if column is None else column
    return func.substr(column, 1, len(prefix)) == prefix  # LIKE would ignore case


# ── What a person is shown ──


_UNDECIDED = "undecided"
_KEPT_CALLS = 20  # of each tool


def note_call(call: ExternalCall, tool: str, result: Optional[Mapping[str, Any]]) -> None:
    """Keep that the tool was called, for the page where people decide. Without
    ``result`` nobody waited for the answer."""
    from core.database import ExternalToolCall, SessionLocal

    if not is_external(tool):
        return
    if result is None:
        outcome = "unknown"
    elif result.get("failure_kind") in ("tool_permission_denied", "resource_identity_denied"):
        outcome = "refused"
    else:
        outcome = "done" if result.get("exit_code") == 0 else "failed"
    try:
        with SessionLocal.begin() as db:
            db.add(ExternalToolCall(id=uuid.uuid4().hex, owner=_user(call.user), tool=tool,
                                    place=call.place or "tasks", outcome=outcome))
            db.flush()
            for old in db.query(ExternalToolCall).filter(
                    ExternalToolCall.owner == _user(call.user), ExternalToolCall.tool == tool).order_by(
                    ExternalToolCall.created_at.desc()).offset(_KEPT_CALLS):
                db.delete(old)
    except Exception:
        logger.warning("The call of %s could not be noted", tool, exc_info=True)


def _suggested() -> dict[str, Effect]:
    """What the older settings said that tools do. It only helps a person to
    decide, and grants nothing."""
    said = {}
    for variable, effect in (("ODYSSEUS_LOCAL_MCP_READ_TOOLS", Effect.READ),
                             ("ODYSSEUS_LOCAL_MCP_WRITE_TOOLS", Effect.CHANGE)):
        for tool in os.getenv(variable, "").split(","):
            said[tool.strip()] = effect
    return said


def _sendable(value: Any) -> Any:
    """What a server says may hold values that JSON has no way to write."""
    text = json.dumps(value, ensure_ascii=False, default=str).encode(errors="replace").decode()
    return json.loads(text, parse_constant=lambda _constant: None)


def _utc(moment: Optional[datetime]) -> Optional[str]:
    return moment.isoformat() + "Z" if moment else None


def describe(caller: Caller, server_id: str) -> list[dict[str, Any]]:
    """The tools of a server, with what this person decided about each. What
    the server says about its tools is its own claim. Tools that were decided
    about and are not there now are listed as well, so that it can be undone."""
    from core.database import ExternalToolCall, OperationPermission, SessionLocal

    _require_person(caller)
    manager = _manager(None)
    if manager is None:
        raise _error(ErrorCode.UNAVAILABLE, "External tools are not running")
    suggested = _suggested()
    listed = [row["qualified_name"] for row in manager.get_all_tools() if row["server_id"] == server_id]
    shown = []
    with SessionLocal() as db:
        server = _server(db, server_id)
        if server is None or not is_external(f"mcp__{server_id}__x"):
            raise _error(ErrorCode.INVALID_REQUEST, "There is no such server")
        rows = {row.target: row for row in db.query(OperationPermission).filter(
            OperationPermission.owner == _user(caller.user), OperationPermission.operation == _OPERATION,
            _on_server(server_id))}
        calls: dict[str, list] = {}
        for call in db.query(ExternalToolCall).filter(
                ExternalToolCall.owner == _user(caller.user), _on_server(server_id, ExternalToolCall.tool)).order_by(
                ExternalToolCall.created_at.desc()):
            calls.setdefault(call.tool, []).append(
                {"at": _utc(call.created_at), "place": call.place, "outcome": call.outcome})
        for tool in [*listed, *sorted(set(rows) - set(listed))]:
            row, name = rows.get(tool), tool.split("__", 2)[2]
            entry = {"tool": tool, "name": name, "state": _UNDECIDED, "reason": "", "available": True,
                     "calls": calls.get(tool, [])}
            shown.append(entry)
            try:
                now = _now_on(server, manager, tool, also_denied=True)
            except _Unavailable as exc:
                entry.update(available=False, reason=str(exc), state=row.answer if row else _UNDECIDED)
                continue
            entry.update(
                description=now.row.get("description") or "", input_schema=now.row.get("input_schema") or {},
                hints=_hints(now.row), seen=_seen_mark(now.setup_mark, now.tool_mark),
                least_effect=_at_least(Effect.READ, now.row).value)
            if name in server.switched_off or (row and Answer(row.answer) is Answer.DENIED):
                entry["state"] = Answer.DENIED.value
            elif row:
                decision = _judge(row, now, None, row.places[0] if row.places else "")
                entry.update(state=_UNDECIDED if decision.answer is Answer.DENIED else row.answer,
                             reason=decision.reason if decision.answer.value != row.answer else "",
                             effect=row.effect, places=row.places, limits=row.limits, until=_utc(row.until),
                             decided_at=_utc(row.updated_at))
            # Not when there is something to know about the tool that it would hide.
            if (entry["state"] == _UNDECIDED and not entry["reason"] and tool in suggested
                    and _SEVERITY[suggested[tool]] >= _SEVERITY[Effect(entry["least_effect"])]):
                entry["suggestion"] = suggested[tool].value
    return _sendable(shown)


def undecided(user: str, manager: Any) -> dict[str, set[str]]:
    """The tools of each connected server that wait for this person's decision."""
    waiting: dict[str, set[str]] = {}
    for tool, decision in decide_all(user, manager).items():
        if decision.undecided:
            server_id, name = _parts(tool)
            waiting.setdefault(server_id, set()).add(name)
    return waiting


def is_named(name: Any, text: str) -> bool:
    name = str(name or "").strip().casefold()
    return bool(name) and bool(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text.casefold()))


def named_but_undecided(user: str, text: str) -> list[dict[str, Any]]:
    """What a person seems to ask for and agents cannot do, because nobody has
    decided about the tool: a tool that the text names, or a server that it
    names of which agents can use nothing. For the person only. Agents are not
    told about tools that they cannot use."""
    try:
        return _named_but_undecided(user, text, _manager(None))
    except Exception:  # a server can go away meanwhile, and the chat goes on
        logger.warning("Which tools wait for a decision could not be read", exc_info=True)
        return []


def _named_but_undecided(user: str, text: str, manager: Any) -> list[dict[str, Any]]:
    waiting = undecided(user, manager) if manager is not None and text else {}
    denied = denied_tools(user, manager) if waiting else {}
    found = []
    for server_id, names in waiting.items():
        rows = [row for row in manager.get_all_tools() if row["server_id"] == server_id]
        asked = {name for name in names if is_named(name, text)}
        if not asked and is_named(rows[0]["server_name"], text) and len(denied[server_id]) == len(rows):
            asked = names
        if asked:
            found.append({"server_id": server_id, "server": rows[0]["server_name"], "tools": sorted(asked)})
    return found


def forget_server(db: Any, server_id: str) -> None:
    """Remove what was decided about a server that is being deleted."""
    from core.database import ExternalToolCall, OperationPermission

    db.query(OperationPermission).filter(
        OperationPermission.operation == _OPERATION, _on_server(server_id)).delete(synchronize_session=False)
    db.query(ExternalToolCall).filter(_on_server(server_id, ExternalToolCall.tool)).delete(synchronize_session=False)
