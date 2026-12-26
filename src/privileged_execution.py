"""Which of an agent's calls run a command outside the sandbox.

Such a call needs a person's approval for that one operation, whatever the run
has read and whatever the approval settings say
(``ToolRunSecurityContext.decision_for``). Commands in the sandbox of
``src/containment.py`` and presets that a person saved are not in here.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import unicodedata
from typing import Any

from src.task_action_policy import SHELL_TASK_ACTIONS

_COMMAND_TOOLS = frozenset({"bash", "python", "host_shell"})
_MAX_SHOWN_CHARS = 400
_NO_PURPOSE = "not given by the agent"


@dataclass(frozen=True)
class ClientMachine:
    """The computer of a terminal client that runs this turn's commands."""

    folder: str = ""


def client_machine(client_runtime_context: Any) -> ClientMachine | None:
    """The client computer that ``bash``, ``python`` and ``host_shell`` reach, if any."""
    from src.tool_execution import _client_bridge

    if _client_bridge(client_runtime_context) is None:
        return None
    folder = client_runtime_context.get("session_cwd") or client_runtime_context.get("sessionCwd") or ""
    return ClientMachine(_line(folder))


def _line(value: Any) -> str:
    """Text from the model or the client on one line, so it cannot pose as another field."""
    return " ".join(str(value or "").split())[:_MAX_SHOWN_CHARS]


def _shown(char: str) -> str:
    """Spell out a character that would hide, reorder or seem to break a command."""
    if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf", "Zl", "Zp"}:
        return char
    return char.encode("unicode_escape").decode("ascii")


def _whole(value: Any) -> str:
    """A command as it will run: every line, indented so none poses as a field.

    The shell ends a line only at a newline, so only that one breaks a line here.
    """
    text = "".join(map(_shown, str(value or "")))
    return "\n".join(f"    {line}" for line in text.split("\n")) if text else ""


def _arguments(content: Any) -> dict:
    if isinstance(content, dict):
        return content
    try:
        parsed = json.loads(content or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _schedules_own_launch(content: Any) -> bool:
    """Whether a task call writes a launch command of its own, rather than naming a saved preset."""
    from src.tool_utils import _parse_tool_args

    try:
        args = _parse_tool_args(content)
    except (TypeError, ValueError):
        return False  # the tool refuses it too
    if not isinstance(args, dict) or str(args.get("action_name") or "").strip() != "cookbook_serve":
        return False
    configs = (_arguments(args.get(field)) for field in ("prompt", "task", "description"))
    return any(str(config.get("cmd") or "").strip() for config in configs)


def _task_command(content: Any) -> dict | None:
    """The arguments of a task call that writes or starts a command, or None.

    ``do_manage_tasks`` refuses to change or start such a task unless the call
    states its action and command, so this sees every one of them.
    """
    from src.tool_utils import _parse_tool_args

    try:
        args = _parse_tool_args(content)
    except (TypeError, ValueError):
        return None  # the tool refuses it too
    if (not isinstance(args, dict) or str(args.get("action_name") or "") not in SHELL_TASK_ACTIONS
            or args.get("action") in ("list", "delete", "pause")):
        return None
    return args


def _request(what: str, where: str, folder: str, purpose: Any, permissions: str) -> str:
    return (
        f"{what} outside the sandbox, so it needs your approval each time.\n"
        f"Runs on: {where}\n"
        f"Working folder: {folder}\n"
        f"Permissions: {permissions}\n"
        f"Purpose: {_line(purpose) or _NO_PURPOSE}"
    )


def privileged_request(tool_name: Any, content: Any, client: ClientMachine | None = None) -> str | None:
    """What a person must know to approve this call, or None when it stays in the sandbox."""
    if not isinstance(tool_name, str):
        return None
    args = _arguments(content)
    if tool_name == "host_shell" or (client is not None and tool_name in _COMMAND_TOOLS):
        if tool_name == "host_shell" and str(args.get("job_id") or "").strip():
            return None  # reads the output of a command that was approved before
        return _request(
            "This runs a command", "the computer of your terminal client",
            _line(client.folder if client else "") or "chosen by the terminal client", args.get("purpose"),
            "everything your account on that computer may do",
        )
    if tool_name == "serve_model":
        # Without a host it starts here or not at all (do_serve_model).
        where = _line(args.get("host")) or "the server that Theseus runs on"
        return _request(
            "This starts a model server", where,
            "the home folder of the account it runs as", args.get("purpose"),
            "everything that account may do, including code that comes with the model",
        )
    if tool_name == "manage_tasks" and (task := _task_command(content)) is not None:
        command = task.get("prompt") or task.get("task") or task.get("description")
        return _request(
            "This task runs a command", "the computer that Theseus runs on, or the host the command reaches",
            "the folder Theseus runs in", task.get("purpose"),
            "everything the account that Theseus runs as may do, at every run of the task",
        ) + f"\nCommand:\n{_whole(command) or '    none given'}"
    if tool_name == "manage_tasks" and _schedules_own_launch(content):
        return _request(
            "This schedules a model server, which starts", "the server named in the task, or the one Theseus runs on",
            "the home folder of the account it runs as", args.get("purpose"),
            "everything that account may do, at every run of the task",
        )
    return None
