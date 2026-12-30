"""Decide about external tools the way a person does in Settings."""
from src import tool_permissions
from src.execution.caller import Caller, CallerKind


def decide_about(tool, effect="read", *, user="admin", ask=False, places=(tool_permissions.CHATS,), limits=None,
                 until=None):
    person = Caller(user, CallerKind.APP)
    seen = tool_permissions.mark_of(tool)
    if ask:
        tool_permissions.ask_each_time(person, tool, seen, effect=effect)
    else:
        tool_permissions.allow(person, tool, seen, effect=effect, limits=limits or {}, places=places, until=until)


def in_a_chat(monkeypatch):
    """Calls of this test come from a chat."""
    from contextvars import ContextVar

    monkeypatch.setattr(tool_permissions, "_place", ContextVar("place", default=tool_permissions.CHATS))


def permit_everything(monkeypatch):
    """For tests of something else: every external tool is allowed."""
    decision = tool_permissions.Decision(tool_permissions.Answer.ALLOWED)
    monkeypatch.setattr(tool_permissions, "decide", lambda *_args, **_kwargs: decision)
    monkeypatch.setattr(tool_permissions, "mark_of", lambda _tool: "unchanged")
