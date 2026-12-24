"""Error names shared by every call and job.

An area adds its own names only for things unique to it, and carries them in
``detail``. For example, a stopped mail server is ``unavailable`` with area
``mail``.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Mapping, Optional


class ErrorCode(str, Enum):
    NOT_ALLOWED = "not_allowed"
    INVALID_REQUEST = "invalid_request"
    NEEDS_SIGN_IN = "needs_sign_in"
    PROVIDER_UNREACHABLE = "provider_unreachable"
    REFUSED_BY_PROVIDER = "refused_by_provider"
    TIMED_OUT = "timed_out"
    OVERLOADED = "overloaded"
    UNAVAILABLE = "unavailable"          # the part of Theseus that does this is not running
    CANCELLED = "cancelled"
    # It may or may not have happened. Never repeat it without asking.
    OUTCOME_UNKNOWN = "outcome_unknown"


class ExecutionError(Exception):
    """A failure with a shared name, and a message that can be shown to a person."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        area: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = ErrorCode(code)
        self.message = message
        self.area = area
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code.value,
            "message": self.message,
            "area": self.area,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ExecutionError":
        """Read an error sent by another process.

        A name this version does not know becomes ``outcome_unknown``, because
        nothing can be assumed about what happened. The original name is kept
        in ``detail``.
        """
        raw = data.get("code")
        detail = data.get("detail")
        try:
            code = ErrorCode(raw)
        except ValueError:
            code = ErrorCode.OUTCOME_UNKNOWN
            detail = f"{raw}: {detail}" if detail else str(raw)
        return cls(code, str(data.get("message") or ""), area=data.get("area"), detail=detail)
