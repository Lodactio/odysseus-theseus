"""Request provenance for settings stores, including legacy direct JSON writers."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
from typing import Any

from fastapi import HTTPException, Request

DEFAULT_MODEL_CHANGE_AUTHORITY_KEY = "default_model_change"
DEFAULT_MODEL_CHANGE_OPERATOR = "operator"
DEFAULT_MODEL_CHANGE_APPROVED = "approved_exact"
ALLOWED_DEFAULT_MODEL_CHANGE_SOURCES = frozenset(
    {DEFAULT_MODEL_CHANGE_OPERATOR, DEFAULT_MODEL_CHANGE_APPROVED}
)
_COOKBOOK_CREATE_HINT_KEYS = ("task", "description", "schedule", "time", "day_of_week")


@dataclass
class _InternalRequest:
    # FastAPI may run the route dependency in a copied worker context.
    # Share this one request's verdict, never a process-wide exemption.
    server_step: bool = False


_internal: ContextVar[_InternalRequest | None] = ContextVar("settings_internal", default=None)
_cookbook_default_change: ContextVar[bool] = ContextVar("cookbook_default_change", default=False)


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


@contextmanager
def bind_cookbook_default_change(allowed: bool):
    """Bind verified default-model change authority for one action execution."""
    token = _cookbook_default_change.set(allowed is True)
    try:
        yield
    finally:
        _cookbook_default_change.reset(token)


def cookbook_default_change_allowed() -> bool:
    """Whether the active action execution holds verified default-change provenance."""
    return _cookbook_default_change.get() is True


def _loads_no_duplicate_keys(raw: str) -> Any:
    def _pairs(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError("Duplicate JSON key")
            out[key] = value
        return out

    return json.loads(raw, object_pairs_hook=_pairs)


def parse_cookbook_serve_set_default(config: Any) -> bool:
    """Return whether a cookbook_serve config changes default models (fail closed).

    Only an explicit JSON boolean ``false`` opts out. Omitted ``set_default``,
    non-boolean values (including ``"false"`` or ``0``), malformed JSON, and
    duplicate keys all return ``True``.
    """
    if isinstance(config, dict):
        cfg = config
    elif config is None or (isinstance(config, str) and not config.strip()):
        cfg = {}
    elif isinstance(config, str):
        try:
            cfg = _loads_no_duplicate_keys(config)
        except (TypeError, ValueError):
            return True
        if not isinstance(cfg, dict):
            return True
    else:
        return True

    if "set_default" not in cfg:
        return True
    return cfg["set_default"] is not False


def _unwrap_manage_tasks_args(content: Any) -> dict[str, Any] | None:
    if isinstance(content, dict):
        payload = content
    elif isinstance(content, str):
        try:
            payload = _loads_no_duplicate_keys(content or "{}")
        except (TypeError, ValueError):
            return None
    else:
        return None
    if not isinstance(payload, dict):
        return None
    if (
        len(payload) == 1
        and isinstance(payload.get("body"), dict)
    ):
        payload = payload["body"]
    return payload


def cookbook_serve_task_changes_default(content: Any) -> bool:
    """Whether a manage_tasks call creates or edits a default-changing cookbook_serve task."""
    args = _unwrap_manage_tasks_args(content)
    if args is None:
        return False
    action = args.get("action")
    if not action and any(args.get(k) is not None for k in _COOKBOOK_CREATE_HINT_KEYS):
        action = "create"
    action = str(action or "list").strip().replace("-", "_").casefold()
    if action not in {"create", "edit"}:
        return False
    action_name = str(args.get("action_name") or "").strip()
    if action_name != "cookbook_serve":
        return False
    task_type = args.get("task_type")
    if action == "create" and task_type is not None and str(task_type).strip() != "action":
        return False
    if action == "create" and task_type is None:
        return False
    if action == "edit" and task_type is not None and str(task_type).strip() != "action":
        return False
    if args.get("prompt"):
        config = args.get("prompt")
    elif args.get("task"):
        config = args.get("task")
    elif args.get("description"):
        config = args.get("description")
    else:
        config = {}
    return parse_cookbook_serve_set_default(config)


def task_snapshot_allows_default_model_change(
    snapshot: Any,
    prompt: Any,
    task_type: Any,
    action: Any,
) -> bool:
    """Verify explicit default-model change provenance inside a sealed task snapshot."""
    if task_type != "action" or action != "cookbook_serve":
        return False
    if not isinstance(snapshot, str) or not snapshot:
        return False
    try:
        value = json.loads(snapshot)
    except (TypeError, ValueError):
        return False
    if not isinstance(value, dict):
        return False
    if value.get("task_input") != [prompt, task_type, action]:
        return False
    source = value.get(DEFAULT_MODEL_CHANGE_AUTHORITY_KEY)
    if source not in ALLOWED_DEFAULT_MODEL_CHANGE_SOURCES:
        return False
    authority = value.get("authority")
    if not isinstance(authority, dict):
        return False
    if source == DEFAULT_MODEL_CHANGE_OPERATOR and authority.get("inherited") is not False:
        return False
    return True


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
