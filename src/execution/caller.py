"""Who asked for a call or a job, and what they may do.

A :class:`Caller` is plain data, so it means the same in the app process, a
worker process or a remote worker. It records a decision that was already made.
It does not authenticate anyone, and it does not replace
``src.agent_runtime.authority.RequestAuthority``, which decides what an agent
request may do.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Any, Iterable, Mapping, Optional

# "area.action", for example "mail.read" or "mail.send".
_PERMISSION = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")


class CallerKind(str, Enum):
    APP = "app"                    # a signed-in person using the interface
    AGENT = "agent"                # a model acting in a chat or a job
    TOKEN = "token"                # an API token
    TASK = "task"                  # a scheduled task
    SERVICE = "service"            # Theseus itself, doing what a user has set up
    COMMAND_LINE = "command_line"


@dataclass(frozen=True)
class Caller:
    # Empty when authentication is turned off, as in the rest of the app.
    user: str
    kind: CallerKind
    permissions: frozenset[str] = frozenset()
    chat_id: Optional[str] = None

    def __post_init__(self) -> None:
        if isinstance(self.permissions, str):
            raise ValueError("permissions must be a collection of strings")
        object.__setattr__(self, "kind", CallerKind(self.kind))
        object.__setattr__(self, "permissions", frozenset(self.permissions))
        for permission in self.permissions:
            if not isinstance(permission, str) or not _PERMISSION.fullmatch(permission):
                raise ValueError(f"permission must look like 'area.action': {permission!r}")

    def allows(self, permission: str) -> bool:
        """Exact match only: there are no wildcards or implied permissions."""
        return permission in self.permissions

    def narrowed(self, permissions: Iterable[str]) -> "Caller":
        """The same caller with at most ``permissions``. Never adds one."""
        return Caller(self.user, self.kind, self.permissions & frozenset(permissions), self.chat_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "user": self.user,
            "kind": self.kind.value,
            "permissions": sorted(self.permissions),
            "chat_id": self.chat_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Caller":
        return cls(
            user=data["user"],
            kind=data["kind"],
            permissions=data.get("permissions", ()),
            chat_id=data.get("chat_id"),
        )
