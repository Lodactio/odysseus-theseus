"""Request provenance for settings stores, including legacy direct JSON writers."""
from contextvars import ContextVar
from dataclasses import dataclass

from fastapi import HTTPException, Request


@dataclass
class _InternalRequest:
    # FastAPI may run the route dependency in a copied worker context.
    # Share this one request's verdict, never a process-wide exemption.
    server_step: bool = False


_internal: ContextVar[_InternalRequest | None] = ContextVar("settings_internal", default=None)


def confirm_server_step() -> None:
    current = _internal.get()
    if current is not None:
        current.server_step = True


def settings_restricted() -> bool:
    current = _internal.get()
    return current is not None and not current.server_step


def require_settings_write() -> None:
    if settings_restricted():
        raise HTTPException(403, "Internal tool requests cannot save settings.")


class SettingsAuthorityMiddleware:
    """Run inside either sign-in middleware, before dispatch to any route."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        from src.agent_runtime.authority import is_internal_tool_request

        if not is_internal_tool_request(Request(scope)):
            return await self.app(scope, receive, send)
        current = _InternalRequest()
        token = _internal.set(current)
        try:
            return await self.app(scope, receive, send)
        finally:
            current.server_step = False
            _internal.reset(token)
