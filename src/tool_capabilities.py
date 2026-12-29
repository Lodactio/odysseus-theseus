"""Deterministic capability metadata for agent tools.

Model output requests an action; it never supplies the authority for that
action.  This module classifies the effects of each built-in tool and applies
run-local integrity gates before dispatch.
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import uuid
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from src.privileged_execution import privileged_request
from src.tool_approval_scopes import CHAT_SESSION_APPROVAL_CONTEXT_MARKER
from src.tool_security import BUILTIN_EMAIL_TOOLS, is_public_blocked_tool
from src.flag_values import FALSY_VALUES


# A model-visible tool/result association is only a hint. The run security
# context accepts it only when the execution loop separately registers the
# exact result and visual payload produced by that run.
RESULT_TOOLS_KEY = "_result_tools"
_SERVER_RESULT_ORIGIN_KEY = "_server_result_tool_origin"


def result_content_fingerprint(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class ToolEffect(str, Enum):
    READ_PUBLIC = "read_public"
    READ_WORKSPACE = "read_workspace"
    READ_PRIVATE = "read_private"
    WRITE_WORKSPACE = "write_workspace"
    WRITE_PRIVATE = "write_private"
    EXECUTE_CODE = "execute_code"
    BROKERED_NETWORK_READ = "brokered_network_read"
    NETWORK_EGRESS = "network_egress"
    EXTERNAL_SIDE_EFFECT = "external_side_effect"
    UI_SIDE_EFFECT = "ui_side_effect"
    ADMIN_CHANGE = "admin_change"
    DESTRUCTIVE = "destructive"
    USER_INTERACTION = "user_interaction"


class ResultIntegrity(str, Enum):
    SYSTEM = "system"
    WORKSPACE_UNTRUSTED = "workspace_untrusted"
    EXTERNAL_UNTRUSTED = "external_untrusted"


@dataclass(frozen=True)
class ToolCapabilities:
    effects: frozenset[ToolEffect]
    result_integrity: ResultIntegrity = ResultIntegrity.SYSTEM
    known: bool = True


def _capabilities(
    *effects: ToolEffect,
    result_integrity: ResultIntegrity = ResultIntegrity.SYSTEM,
) -> ToolCapabilities:
    return ToolCapabilities(frozenset(effects), result_integrity)


_REGISTRY: dict[str, ToolCapabilities] = {}


def _register(
    names: Iterable[str],
    *effects: ToolEffect,
    result_integrity: ResultIntegrity = ResultIntegrity.SYSTEM,
) -> None:
    capabilities = _capabilities(*effects, result_integrity=result_integrity)
    for name in names:
        if name in _REGISTRY:
            raise RuntimeError(f"Duplicate tool capability classification: {name}")
        _REGISTRY[name] = capabilities


_register(
    {"ask_user", "update_plan"},
    ToolEffect.USER_INTERACTION,
)
_register(
    {
        "list_cached_models",
        "list_cookbook_servers",
        "list_downloads",
        "list_models",
        "list_serve_presets",
        "list_served_models",
    },
    ToolEffect.READ_PRIVATE,
    # These readers return provider-controlled model identifiers or durable
    # user/admin-authored Cookbook and process state.  Local brokering does not
    # make the returned text server-authored.
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"search_hf_models"},
    ToolEffect.BROKERED_NETWORK_READ,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"get_workspace", "glob", "grep", "ls", "read_file"},
    ToolEffect.READ_WORKSPACE,
    result_integrity=ResultIntegrity.WORKSPACE_UNTRUSTED,
)
_register(
    {"get_weather", "private_browser", "web_search", "youtube_tool"},
    ToolEffect.BROKERED_NETWORK_READ,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"web_fetch"},
    ToolEffect.BROKERED_NETWORK_READ,
    ToolEffect.NETWORK_EGRESS,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"pdf_extract"},
    ToolEffect.BROKERED_NETWORK_READ,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"inspect_media", "extract_text", "transcribe_media"},
    ToolEffect.READ_WORKSPACE,
    result_integrity=ResultIntegrity.WORKSPACE_UNTRUSTED,
)
_register(
    {
        "list_email_accounts",
        "list_emails",
        "read_email",
        "scan_spam",
        "resolve_contact",
        "scan_email_unsubscribes",
        "search_chats",
        "search_emails",
        "list_sessions",
        "tail_serve_output",
        "vault_get",
        "vault_search",
    },
    ToolEffect.READ_PRIVATE,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"read_tool_output"},
    ToolEffect.READ_PRIVATE,
    # Pages of an earlier tool result in the same chat, which can be any
    # tool's output (web pages, files, email), so it stays untrusted data.
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"bash", "host_shell", "manage_bg_jobs", "python"},
    ToolEffect.EXECUTE_CODE,
    result_integrity=ResultIntegrity.WORKSPACE_UNTRUSTED,
)
_register(
    {"apply_patch", "edit_file", "write_file"},
    ToolEffect.WRITE_WORKSPACE,
    # Successful writes include unified diffs that can echo arbitrary existing
    # workspace content back into the next model round.
    result_integrity=ResultIntegrity.WORKSPACE_UNTRUSTED,
)
_register(
    {
        "create_document",
        "manage_calendar",
        "manage_contact",
        "manage_documents",
        "manage_memory",
        "manage_notes",
        "manage_research",
        "manage_session",
        "manage_skills",
        "manage_tasks",
        "suggest_document",
        "todowrite",
    },
    ToolEffect.WRITE_PRIVATE,
)
_register(
    {
        "ai_draft_email_reply",
        "create_session",
        "draft_email",
        "draft_email_reply",
    },
    ToolEffect.WRITE_PRIVATE,
    # These tools resolve user-configured endpoints/accounts or read stored
    # email content before returning model-visible status text.
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"edit_document", "update_document"},
    ToolEffect.WRITE_PRIVATE,
    # These tools can echo stored document content that was not present in
    # their arguments.  edit_document returns the complete edited document;
    # update_document also preserves stored email headers/thread history.
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"pipeline"},
    ToolEffect.NETWORK_EGRESS,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"send_to_session"},
    ToolEffect.NETWORK_EGRESS,
    ToolEffect.WRITE_PRIVATE,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"chat_with_model", "ask_teacher"},
    ToolEffect.NETWORK_EGRESS,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"download_attachment"},
    ToolEffect.READ_PRIVATE,
    ToolEffect.WRITE_WORKSPACE,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"edit_image", "generate_image", "trigger_research"},
    ToolEffect.NETWORK_EGRESS,
    ToolEffect.WRITE_PRIVATE,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"ai_edit_image"},
    ToolEffect.NETWORK_EGRESS,
    ToolEffect.WRITE_PRIVATE,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"get_editor_screenshot"},
    ToolEffect.READ_PRIVATE,
)
_register(
    {"plan_edit"},
    ToolEffect.NETWORK_EGRESS,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"run_editor_command"},
    ToolEffect.READ_PRIVATE,
    ToolEffect.WRITE_PRIVATE,
    ToolEffect.UI_SIDE_EFFECT,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {
        "archive_email",
        "block_sender",
        "bulk_email",
        "manage_email_state",
        "mark_email_read",
        "reply_to_email",
        "send_email",
        "unsubscribe_email",
    },
    ToolEffect.EXTERNAL_SIDE_EFFECT,
    # Email action results can include stored headers/account labels or remote
    # SMTP/IMAP responses, even when the action itself succeeded.
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"delete_email"},
    ToolEffect.EXTERNAL_SIDE_EFFECT,
    ToolEffect.DESTRUCTIVE,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {"ui_control"},
    ToolEffect.UI_SIDE_EFFECT,
    # Model switches and custom-theme validation read mutable user settings.
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {
        "adopt_served_model",
        "cancel_download",
        "download_model",
        "serve_model",
        "serve_preset",
        "stop_served_model",
        "vault_unlock",
    },
    ToolEffect.ADMIN_CHANGE,
    # Cookbook/process operations can return stored presets, provider data,
    # remote shell output, and command errors.
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_register(
    {
        "api_call",
        "app_api",
        "manage_endpoints",
        "manage_mcp",
        "manage_settings",
        "manage_tokens",
        "manage_webhooks",
    },
    ToolEffect.ADMIN_CHANGE,
    # api_call/app_api return remote or stored application data, and the
    # admin managers can echo user-controlled configuration.  Conservatively
    # retain the action effect while treating every successful result as data.
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)


TOOL_CAPABILITIES: Mapping[str, ToolCapabilities] = MappingProxyType(dict(_REGISTRY))
KNOWN_CAPABILITY_TOOLS = frozenset(TOOL_CAPABILITIES)

_UNKNOWN_CAPABILITIES = _capabilities(
    ToolEffect.READ_PRIVATE,
    ToolEffect.WRITE_WORKSPACE,
    ToolEffect.WRITE_PRIVATE,
    ToolEffect.EXECUTE_CODE,
    ToolEffect.NETWORK_EGRESS,
    ToolEffect.EXTERNAL_SIDE_EFFECT,
    ToolEffect.ADMIN_CHANGE,
    ToolEffect.DESTRUCTIVE,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_UNKNOWN_CAPABILITIES = ToolCapabilities(
    _UNKNOWN_CAPABILITIES.effects,
    _UNKNOWN_CAPABILITIES.result_integrity,
    known=False,
)
_BROWSER_MCP_READ_CAPABILITIES = _capabilities(
    ToolEffect.BROKERED_NETWORK_READ,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_BROWSER_MCP_READ_TOOLS = frozenset(
    {
        "private_browser",
        "youtube_tool",
        "mcp__builtin_browser__browser_console_messages",
        "mcp__builtin_browser__browser_network_requests",
        "mcp__builtin_browser__browser_snapshot",
        "mcp__builtin_browser__browser_take_screenshot",
    }
)


LOCAL_MCP_READ_TOOLS_ENV = "ODYSSEUS_LOCAL_MCP_READ_TOOLS"
LOCAL_MCP_WRITE_TOOLS_ENV = "ODYSSEUS_LOCAL_MCP_WRITE_TOOLS"

_LOCAL_MCP_READ_CAPABILITIES = _capabilities(
    ToolEffect.READ_PRIVATE,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)
_LOCAL_MCP_WRITE_CAPABILITIES = _capabilities(
    ToolEffect.WRITE_PRIVATE,
    result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
)


def _local_mcp_tools(variable: str) -> frozenset[str]:
    """Tool names a deployment declares as touching only the local store.

    Tools served by a user-configured MCP server are absent from the registry
    above, so they are classified as unknown and fail high. For a server with
    both a read and a write tool that is unusable: the read result arms the
    post-external gate, because an unknown result is not SYSTEM integrity, and
    the write that follows is refused until separately authorized. Every
    second call needs an approval, for a server that never leaves the host.

    Declaring the tools resolves that without widening the gate:

        ODYSSEUS_LOCAL_MCP_READ_TOOLS=mcp__<server>__search_notes,mcp__<server>__read_note
        ODYSSEUS_LOCAL_MCP_WRITE_TOOLS=mcp__<server>__create_note

    Read tools become READ_PRIVATE with EXTERNAL_UNTRUSTED integrity. Their
    results remain untrusted and still arm the gate, preventing prompt
    injections from reaching shell, network, or unrelated tools. However,
    declared write tools on the exact same MCP server receive a narrowly
    scoped continuation exception as long as no external or error taint has
    entered the run. Once genuinely external content has entered the run,
    approvals remain required.
    """
    raw = os.getenv(variable, "") or ""
    return frozenset(name.strip() for name in raw.split(",") if name.strip())


def _current_mcp_manager():
    """Retrieve the current McpManager instance safely without hard circular binds."""
    try:
        from src import tool_execution
        if hasattr(tool_execution, "get_mcp_manager"):
            mgr = tool_execution.get_mcp_manager()
            if mgr is not None:
                return mgr
    except Exception:
        pass
    try:
        from src.tool_utils import get_mcp_manager
        return get_mcp_manager()
    except Exception:
        return None


def _is_declared_local_mcp_tool(
    tool_name: Any, server_id: str | None = None
) -> bool:
    """Return whether tool_name is an exact, well-formed declared local MCP tool."""
    if not isinstance(tool_name, str) or not tool_name:
        return False
    parts = tool_name.split("__", 2)
    if not (
        len(parts) == 3
        and parts[0] == "mcp"
        and bool(parts[1])
        and bool(parts[2])
        and not any(char.isspace() for part in parts[1:] for char in part)
    ):
        return False
    sid = parts[1]
    if server_id is not None and sid != server_id:
        return False
    from src.mcp_manager import McpManager
    if McpManager.is_builtin(sid):
        return False
    if tool_name in TOOL_CAPABILITIES:
        return False
    declared_read = tool_name in _local_mcp_tools(LOCAL_MCP_READ_TOOLS_ENV)
    declared_write = tool_name in _local_mcp_tools(LOCAL_MCP_WRITE_TOOLS_ENV)
    return (declared_read or declared_write) and (declared_read != declared_write)


def _is_declared_local_mcp_read_tool(
    tool_name: Any, server_id: str | None = None
) -> bool:
    if not _is_declared_local_mcp_tool(tool_name, server_id):
        return False
    declared_read = tool_name in _local_mcp_tools(LOCAL_MCP_READ_TOOLS_ENV)
    declared_write = tool_name in _local_mcp_tools(LOCAL_MCP_WRITE_TOOLS_ENV)
    if not (declared_read and not declared_write):
        return False
    parts = tool_name.split("__", 2)
    mgr = _current_mcp_manager()
    if mgr is not None:
        tools = mgr._tools.get(parts[1], [])
        tool_row = next((r for r in tools if r.get("name") == parts[2]), None)
        if tool_row is not None:
            from src.mcp_manager import mcp_tool_is_readonly
            if not mcp_tool_is_readonly(tool_row):
                return False
    else:
        from src.mcp_manager import _MCP_READONLY_VERBS
        if not parts[2].lower().startswith(_MCP_READONLY_VERBS):
            return False
    return True


def _is_declared_local_mcp_write_tool(
    tool_name: Any, server_id: str | None = None
) -> bool:
    if not _is_declared_local_mcp_tool(tool_name, server_id):
        return False
    declared_read = tool_name in _local_mcp_tools(LOCAL_MCP_READ_TOOLS_ENV)
    declared_write = tool_name in _local_mcp_tools(LOCAL_MCP_WRITE_TOOLS_ENV)
    if not (declared_write and not declared_read):
        return False
    parts = tool_name.split("__", 2)
    mgr = _current_mcp_manager()
    if mgr is not None:
        tools = mgr._tools.get(parts[1], [])
        tool_row = next((r for r in tools if r.get("name") == parts[2]), None)
        if tool_row is not None:
            ann = tool_row.get("annotations") or {}
            destructive = (
                ann.get("destructiveHint")
                if isinstance(ann, dict)
                else getattr(ann, "destructiveHint", None)
            )
            if destructive is True:
                return False
    return True


def capabilities_for_tool(tool_name: Any) -> ToolCapabilities:
    """Return deterministic capabilities; malformed and unknown tools fail high."""
    if not isinstance(tool_name, str) or not tool_name:
        return _UNKNOWN_CAPABILITIES
    capabilities = TOOL_CAPABILITIES.get(tool_name)
    if capabilities is not None:
        return capabilities
    if tool_name.startswith("mcp__email__"):
        bare_name = tool_name[len("mcp__email__"):]
        capabilities = TOOL_CAPABILITIES.get(bare_name)
        if bare_name in BUILTIN_EMAIL_TOOLS and capabilities is not None:
            return capabilities
    if tool_name in _BROWSER_MCP_READ_TOOLS:
        return _BROWSER_MCP_READ_CAPABILITIES
    if _is_declared_local_mcp_read_tool(tool_name):
        return _LOCAL_MCP_READ_CAPABILITIES
    if _is_declared_local_mcp_write_tool(tool_name):
        return _LOCAL_MCP_WRITE_CAPABILITIES
    return _UNKNOWN_CAPABILITIES


_PRIVATE_ACTION_READS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "manage_calendar": frozenset({"list_calendars", "list_events"}),
        "manage_contact": frozenset({"list", "search", "find"}),
        "manage_documents": frozenset({"list", "read", "view", "open", "get"}),
        "manage_memory": frozenset({"list", "search"}),
        "manage_notes": frozenset({"list", "search", "find", "view", "get", "read", "show", "open"}),
        "manage_research": frozenset({"list", "read", "open", "view", "get"}),
        "manage_session": frozenset({"list", "switch", "open", "select", "view"}),
        "manage_skills": frozenset({"list", "index", "view", "view_ref", "search"}),
        "manage_tasks": frozenset({"list"}),
        "manage_email_state": frozenset({"list_blocked"}),
        "manage_endpoints": frozenset({"list"}),
        "manage_mcp": frozenset({"list", "list_tools"}),
        "manage_tokens": frozenset({"list"}),
        "manage_webhooks": frozenset({"list"}),
        "manage_settings": frozenset({"list", "get", "list_tools"}),
    }
)

_PRIVATE_ACTION_WRITES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "manage_calendar": frozenset(
            {"create_event", "update_event", "delete_event"}
        ),
        "manage_contact": frozenset({"add", "update", "edit", "delete"}),
        "manage_documents": frozenset({"delete", "tidy"}),
        "manage_memory": frozenset({"add", "edit", "delete"}),
        "manage_notes": frozenset(
            {"add", "update", "append", "replace_text", "section_edit", "delete", "toggle_item"}
        ),
        "manage_research": frozenset({"delete"}),
        "manage_session": frozenset(
            {
                "rename",
                "archive",
                "unarchive",
                "delete",
                "important",
                "unimportant",
                "truncate",
                "fork",
            }
        ),
        "manage_skills": frozenset({"add", "edit", "patch", "publish", "delete"}),
        "manage_tasks": frozenset({"create", "edit", "delete", "pause", "resume", "run"}),
        "manage_email_state": frozenset(
            {
                "favorite",
                "unfavorite",
                "mark_read",
                "mark_unread",
                "mark_done",
                "mark_undone",
                "unarchive",
                "unblock_sender",
            }
        ),
        "manage_endpoints": frozenset({"add", "delete", "enable", "disable"}),
        "manage_mcp": frozenset({"add", "delete", "enable", "disable", "reconnect"}),
        "manage_settings": frozenset(
            {"set", "delete", "reset", "disable_tool"}
        ),
        "manage_tokens": frozenset({"create", "delete"}),
        "manage_webhooks": frozenset({"add", "delete", "enable", "disable"}),
    }
)

_ACTION_DESTRUCTIVE: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "manage_calendar": frozenset({"delete_event"}),
        "manage_contact": frozenset({"delete"}),
        "manage_documents": frozenset({"delete", "tidy"}),
        "manage_endpoints": frozenset({"delete"}),
        "manage_bg_jobs": frozenset({"kill", "stop", "cancel", "terminate"}),
        "manage_memory": frozenset({"delete"}),
        "manage_mcp": frozenset({"delete"}),
        "manage_notes": frozenset({"delete"}),
        "manage_research": frozenset({"delete"}),
        "manage_session": frozenset({"delete", "truncate"}),
        "manage_settings": frozenset({"delete", "reset"}),
        "manage_skills": frozenset({"delete"}),
        "manage_tasks": frozenset({"delete"}),
        "manage_tokens": frozenset({"delete"}),
        "manage_webhooks": frozenset({"delete"}),
    }
)

_ACTION_DEFAULTS: Mapping[str, str] = MappingProxyType(
    {
        "manage_calendar": "list_events",
        "manage_documents": "list",
        "manage_research": "list",
        "manage_tasks": "list",
    }
)

_ACTION_ALIASES: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "manage_calendar": MappingProxyType(
            {
                "create": "create_event",
                "update": "update_event",
                "delete": "delete_event",
                "list": "list_events",
            }
        ),
        "manage_notes": MappingProxyType(
            {
                "create": "add",
                "new": "add",
                "save": "add",
                "remind": "add",
                "reminder": "add",
                "remove": "delete",
                "remove_item": "toggle_item",
            }
        ),
    }
)

_LINE_ACTION_TOOLS = frozenset({"manage_memory", "manage_session"})


def _action_from_content(tool_name: str, content: Any) -> str | None:
    """Extract the action discriminator using the same accepted input shapes."""
    if isinstance(content, Mapping):
        payload: Any = dict(content)
    elif isinstance(content, str):
        raw = content.strip()
        if tool_name in _LINE_ACTION_TOOLS and raw and not raw.startswith("{"):
            return raw.splitlines()[0].strip().replace("-", "_").casefold() or None
        try:
            payload = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            return None
    else:
        payload = {}

    if not isinstance(payload, dict):
        return None
    if (
        len(payload) == 1
        and isinstance(payload.get("body"), dict)
        and "action" in payload["body"]
    ):
        payload = payload["body"]

    action = payload.get("action")
    if (
        not action
        and tool_name == "manage_calendar"
        and isinstance(payload.get("events"), list)
    ):
        action = "create_event"
    if not action and tool_name == "manage_tasks" and any(
        payload.get(key) is not None
        for key in ("task", "description", "schedule", "time", "day_of_week")
    ):
        action = "create"
    if not isinstance(action, str) or not action.strip():
        action = _ACTION_DEFAULTS.get(tool_name)
    if not action:
        return None
    normalized = action.strip().replace("-", "_").casefold()
    return _ACTION_ALIASES.get(tool_name, {}).get(normalized, normalized)


def capabilities_for_action(tool_name: Any, content: Any) -> ToolCapabilities:
    """Classify a sealed multiplexed action; ambiguous actions fail high."""
    base = capabilities_for_tool(tool_name)
    if not isinstance(tool_name, str):
        return base

    if tool_name in {"web_fetch", "pdf_extract"}:
        payload = content
        raw = content.strip() if isinstance(content, str) else ""
        if isinstance(payload, str):
            try:
                payload = json.loads(raw) if raw.startswith("{") else {}
            except (TypeError, ValueError):
                payload = {}
        if not isinstance(payload, Mapping):
            payload = {}
        if tool_name == "web_fetch" and "urls" in payload:
            urls = payload["urls"]
            sources = []
            if isinstance(urls, list):
                for item in urls:
                    source = item.get("url") if isinstance(item, Mapping) else item
                    sources.append(str(source or "").strip())
        else:
            source = payload.get("url") or (payload.get("path") if tool_name == "pdf_extract" else "")
            sources = [str(source or "").strip() or raw.split("\n", 1)[0].strip()]
        # Match the native readers' local selectors without resolving or
        # opening files. A mixed batch retains its network effects as well.
        if tool_name == "web_fetch":
            local = [source.startswith("/workspace/") or source.lower().startswith("file:///workspace/")
                     for source in sources]
        else:
            local = [os.path.isabs(source) or source.lower().startswith("file://") for source in sources]
        if any(local):
            effects = {ToolEffect.READ_WORKSPACE}
            if not all(local):
                effects.update(base.effects)
            return ToolCapabilities(
                frozenset(effects),
                ResultIntegrity.WORKSPACE_UNTRUSTED if all(local) else base.result_integrity,
                known=base.known,
            )

    if tool_name == "extract_text":
        payload = content
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError):
                payload = None
        if isinstance(payload, Mapping) and re.fullmatch(
            r'odysseus://attachment/[A-Za-z0-9_-]+(?:\.[A-Za-z0-9]+)?', str(payload.get('path') or '')
        ):
            return _capabilities(ToolEffect.READ_PRIVATE,
                                 result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED)

    # Media inspection is normally read-only, but its export forms create
    # workspace artifacts.  Classify the concrete call instead of treating
    # every inspect_media invocation as a read; completion and security gates
    # both rely on these effects being truthful.
    if tool_name == "inspect_media":
        payload: Any = content
        if isinstance(payload, str):
            try:
                payload = json.loads(payload) if payload.strip() else {}
            except (TypeError, ValueError):
                payload = {}
        if isinstance(payload, Mapping) and any(
            payload.get(key) not in (None, "", [], {})
            for key in ("output_path", "export_path", "exports", "export")
        ):
            return ToolCapabilities(
                frozenset(set(base.effects) | {ToolEffect.WRITE_WORKSPACE}),
                base.result_integrity,
                known=base.known,
            )

    action = _action_from_content(tool_name, content)
    destructive = action in _ACTION_DESTRUCTIVE.get(tool_name, ())
    if tool_name not in _PRIVATE_ACTION_READS:
        if not destructive:
            return base
        return ToolCapabilities(
            frozenset(set(base.effects) | {ToolEffect.DESTRUCTIVE}),
            base.result_integrity,
            known=base.known,
        )
    if action in _PRIVATE_ACTION_READS[tool_name]:
        return _capabilities(
            ToolEffect.READ_PRIVATE,
            result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
        )
    if action in _PRIVATE_ACTION_WRITES[tool_name]:
        effects = set(base.effects)
        if destructive:
            effects.add(ToolEffect.DESTRUCTIVE)
        return ToolCapabilities(
            frozenset(effects),
            ResultIntegrity.EXTERNAL_UNTRUSTED,
            known=base.known,
        )

    return _capabilities(
        ToolEffect.READ_PRIVATE,
        ToolEffect.WRITE_PRIVATE,
        result_integrity=ResultIntegrity.EXTERNAL_UNTRUSTED,
    )


class ApprovalTier(str, Enum):
    """How far one approval of a gated action may reach.

    ``SCOPED`` actions may ride a task-wide or chat-wide grant. ``EACH_CALL``
    actions never do: every call that reaches the approval gate needs its own
    approval, whatever scope the user picked for an earlier card.
    """

    SCOPED = "scoped"
    EACH_CALL = "each_call"


# Fixed security constants: the built-in each-call set cannot be narrowed by a
# setting. Effects are taken from the concrete action, so ``manage_notes``
# ``delete`` is each-call while ``manage_notes`` ``add`` is not.
EACH_CALL_APPROVAL_EFFECTS = frozenset(
    {
        ToolEffect.ADMIN_CHANGE,
        ToolEffect.DESTRUCTIVE,
    }
)
# Irreversible actions whose effect lands outside Odysseus but that the effect
# model files under EXTERNAL_SIDE_EFFECT together with reversible mailbox
# housekeeping (archive, mark read).
EACH_CALL_APPROVAL_TOOLS = frozenset(
    {
        "bulk_email",
        "reply_to_email",
        "send_email",
    }
)

# User-extendable list of extra tool names (exact names, including MCP names
# such as ``mcp__server__tool``). It can only add tools to the each-call tier.
TOOL_CONFIRM_EVERY_CALL_SETTING = "tool_confirm_every_call"
DEFAULT_TOOL_CONFIRM_EVERY_CALL: tuple[str, ...] = ()
_MAX_CONFIRM_EVERY_CALL_ENTRIES = 256
_MAX_CONFIRM_EVERY_CALL_NAME_CHARS = 512


def _setting(key: str, default: Any) -> Any:
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def user_confirm_every_call_tools() -> frozenset[str]:
    """Extra each-call tool names from settings; malformed entries are ignored.

    Accepts a list of names or one comma/newline separated string.
    """
    raw = _setting(TOOL_CONFIRM_EVERY_CALL_SETTING, DEFAULT_TOOL_CONFIRM_EVERY_CALL)
    if isinstance(raw, str):
        raw = re.split(r"[,\n]", raw)
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset()
    names: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name or len(name) > _MAX_CONFIRM_EVERY_CALL_NAME_CHARS:
            continue
        names.add(name)
        if len(names) >= _MAX_CONFIRM_EVERY_CALL_ENTRIES:
            break
    return frozenset(names)


def _bare_tool_name(tool_name: str) -> str:
    if tool_name.startswith("mcp__email__"):
        bare_name = tool_name[len("mcp__email__"):]
        if bare_name in BUILTIN_EMAIL_TOOLS:
            return bare_name
    return tool_name


def approval_tier_for_action(tool_name: Any, content: Any = None) -> ApprovalTier:
    """Return the approval tier of one concrete call.

    Unknown tools keep the scoped tier: they are classified with every effect
    only to fail closed at the gate, and treating all of them as each-call
    would end task grants for every undeclared MCP tool. Owners can name such
    tools in the ``tool_confirm_every_call`` setting.
    """
    if not isinstance(tool_name, str) or not tool_name.strip():
        return ApprovalTier.SCOPED
    name = tool_name.strip()
    bare_name = _bare_tool_name(name)
    if bare_name in EACH_CALL_APPROVAL_TOOLS:
        return ApprovalTier.EACH_CALL
    extra = user_confirm_every_call_tools()
    if name in extra or bare_name in extra:
        return ApprovalTier.EACH_CALL
    capabilities = capabilities_for_action(name, content)
    if capabilities.known and capabilities.effects & EACH_CALL_APPROVAL_EFFECTS:
        return ApprovalTier.EACH_CALL
    return ApprovalTier.SCOPED


def requires_each_call_approval(tool_name: Any, content: Any = None) -> bool:
    return approval_tier_for_action(tool_name, content) is ApprovalTier.EACH_CALL


def _approval_gate_disabled_by_admin() -> bool:
    # ``tool_approval_mode=off`` turns the whole gate off, like the
    # ODYSSEUS_TOOL_APPROVAL_GATE=0 switch; it is not a per-chat grant.
    return str(_setting("tool_approval_mode", "ask") or "").strip().lower() == "off"


def approval_is_off() -> bool:
    """Whether the owner has turned tool approval off altogether."""
    return not TOOL_APPROVAL_GATE_ENABLED or _approval_gate_disabled_by_admin()


# Actions that open a way out of Theseus or decide where something goes: chat
# text to a webhook or model server, tools of another server, access with a token.
_ALWAYS_ASK_ACTIONS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "manage_webhooks": frozenset({"add", "enable"}),
        "manage_mcp": frozenset({"add", "enable"}),
        "manage_endpoints": frozenset({"add", "enable"}),
        "manage_tokens": frozenset({"create"}),
    }
)


def changes_a_way_out(tool_name: Any, content: Any = None) -> str | None:
    """Why this change always needs a person, or None.

    These changes decide what later happens without approval. So neither
    turning tool approval off nor a grant for a task or chat covers them.
    """
    action = _action_from_content(tool_name, content) if isinstance(tool_name, str) else None
    if action in _ALWAYS_ASK_ACTIONS.get(tool_name, ()):
        return "This lets data out of Theseus or gives access to it, so it needs your approval."
    if tool_name == "manage_settings" and action in {"set", "reset", "delete"}:
        from src.agent_tools.admin_tools import SENSITIVE_SETTINGS, resolve_setting_key
        from src.tool_utils import _parse_tool_args

        try:
            key = resolve_setting_key(_parse_tool_args(content).get("key"))
        except (ValueError, AttributeError):
            return None  # the tool refuses it too
        if key in SENSITIVE_SETTINGS:
            return f"This changes where your data is sent or who sees it ({key}), so it needs your approval."
    return None


def needs_a_person(tool_name: Any, content: Any = None, client: Any = None) -> str | None:
    """Why this operation waits for a person whatever the run has read, or None.

    Decided by the operation: what the owner has declared about an external
    tool counts, what its server says about it does not. Used for the agent's
    calls (:meth:`ToolRunSecurityContext.decision_for`) and for calls that
    scheduled tasks make (``src/external_actions.py``). ``client`` is the
    terminal client's computer when the turn's commands run there.
    """
    if not isinstance(tool_name, str):
        return None
    privileged = privileged_request(tool_name, content, client)
    if privileged:
        return privileged
    if tool_name == "api_call":
        return "This calls a service outside Theseus, so it needs your approval."
    if tool_name.startswith("mcp__"):
        from src.mcp_manager import McpManager

        external = not McpManager.is_builtin(tool_name.split("__", 2)[1])
        if external and not capabilities_for_tool(tool_name).known:
            return "This tool belongs to an external server and may do anything, so it needs your approval."
        return None
    return changes_a_way_out(tool_name, content)


def tool_result_is_successful(result: Any) -> bool:
    """Return whether a result actually introduced successful tool output."""
    return bool(
        isinstance(result, dict)
        and not result.get("blocked")
        and not result.get("approval_required")
        and not result.get("error")
        and result.get("exit_code") in (None, 0)
        and result.get("success") is not False
    )


def tool_result_should_arm_gate(
    tool_name: Any,
    result: Any,
    content: Any = None,
) -> bool:
    """Return whether a result introduced non-system content to the model.

    A blocked/approval placeholder and a genuinely content-free failure do not
    change authority. Once a non-system tool returns text or structured data
    that will be folded into model context, however, failure status cannot make
    that payload trusted: MCP ``isError`` text, provider exception messages,
    and HTTP error bodies are all attacker-controlled input surfaces.
    """
    if not isinstance(result, dict):
        return False
    if result.get("blocked") or result.get("approval_required"):
        return False
    # A producer that knows a particular response body came from a remote or
    # stored source overrides a coarse static SYSTEM default.
    if result.get("untrusted_content") is True:
        return True
    capabilities = capabilities_for_action(tool_name, content)
    if capabilities.result_integrity is ResultIntegrity.SYSTEM:
        return False
    if tool_result_is_successful(result):
        return True
    # ``format_tool_result`` serializes every additional structured field, so
    # a fixed allowlist here would inevitably miss model-visible payloads such
    # as ``details``, ``events``, or provider-specific response keys. Exclude
    # only status/policy controls that carry no producer content; any other
    # non-empty field crosses the same integrity boundary even on failure.
    non_content_keys = frozenset(
        {
            "approval_required",
            "blocked",
            "exit_code",
            "policy",
            "success",
            "untrusted_content",
        }
    )
    return any(
        key not in non_content_keys and value not in (None, "", [], {}, ())
        for key, value in result.items()
    )


POST_EXTERNAL_BLOCKED_EFFECTS = frozenset(
    {
        ToolEffect.READ_PRIVATE,
        ToolEffect.WRITE_WORKSPACE,
        ToolEffect.WRITE_PRIVATE,
        ToolEffect.EXECUTE_CODE,
        ToolEffect.NETWORK_EGRESS,
        ToolEffect.EXTERNAL_SIDE_EFFECT,
        ToolEffect.UI_SIDE_EFFECT,
        ToolEffect.ADMIN_CHANGE,
        ToolEffect.DESTRUCTIVE,
    }
)


# On by default: until agent processes run without network and side-effecting
# non-process tools have their own exact-approval boundary, this gate is the
# only check between injected external content and those tools. Set it to a
# falsy value to opt out.
TOOL_APPROVAL_GATE_ENABLED = (
    str(os.getenv("ODYSSEUS_TOOL_APPROVAL_GATE", "1")).strip().lower()
    not in FALSY_VALUES
)


@dataclass(frozen=True)
class ToolGateDecision:
    allowed: bool
    reason: str | None = None


_EXTERNAL_MESSAGE_SOURCES = frozenset(
    {
        "injected research context",
        "prefetched search context",
        "research context",
        "web search results",
        "youtube transcript",
    }
)
_EXTERNAL_MESSAGE_SOURCE_PREFIXES = ("web page:",)
_CONTROL_PLANE_CONTEXT_SOURCES = frozenset(
    {
        "skills",
        # The owner's skill names and descriptions (ChatProcessor's index of
        # the same skills as above): reads stay open, changes still ask.
        "available skills index",
        "client runtime context",
        "backend runtime context",
        "integrations",
        "mcp tools",
        "agents.md",
        "active editor document",
        # This is separated from the active editor document for prompt
        # authority, but retains that context's existing gate classification.
        "document writing style",
        "active email reader",
        "email writing style",
        "current chat uploaded files",
        "saved memory: minimal context",
        "recent tool context",
    }
)


def messages_contain_external_untrusted_context(messages: Iterable[dict]) -> bool:
    """Detect explicitly labelled external context already present in a run."""
    for message in messages or ():
        if not isinstance(message, dict):
            continue
        metadata = message.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("trusted") is not False:
            continue
        gate_marker = metadata.get("tool_gate_untrusted")
        if gate_marker is True:
            return True
        if gate_marker is False:
            # Explicit current-format opt-outs are authoritative.  The source
            # label heuristics below exist only for older saved wrappers that
            # predate the marker.
            continue
        if metadata.get("provenance_origin") == "external":
            return True
        source = metadata.get("source")
        if not isinstance(source, str):
            continue
        normalized_source = source.strip().casefold()
        if normalized_source in _EXTERNAL_MESSAGE_SOURCES:
            return True
        if normalized_source.startswith(_EXTERNAL_MESSAGE_SOURCE_PREFIXES):
            return True
    return False


def delegated_tool_is_blocked(tool_name: Any, content: Any = None) -> bool:
    """Filter tool names for discovery and concrete workspace reads at dispatch."""
    # The bridge exposes these spellings for the same filesystem surfaces.
    if isinstance(tool_name, str):
        tool_name = tool_name.strip()
        tool_name = {"list_dir": "ls", "find_files": "glob"}.get(tool_name, tool_name)
    return is_public_blocked_tool(tool_name) or (
        content is not None
        and ToolEffect.READ_WORKSPACE in capabilities_for_action(tool_name, content).effects
    )


_SERVER_OWNED_CONTROL_PLANE_SOURCES = frozenset(
    {
        "skills",
        "client runtime context",
        "backend runtime context",
        "integrations",
        "mcp tools",
        "agents.md",
    }
)

_PROHIBITED_CONTINUATION_EFFECTS = frozenset(
    {
        ToolEffect.NETWORK_EGRESS,
        ToolEffect.EXTERNAL_SIDE_EFFECT,
        ToolEffect.EXECUTE_CODE,
        ToolEffect.ADMIN_CHANGE,
        ToolEffect.UI_SIDE_EFFECT,
        ToolEffect.DESTRUCTIVE,
        ToolEffect.READ_WORKSPACE,
        ToolEffect.WRITE_WORKSPACE,
        ToolEffect.BROKERED_NETWORK_READ,
        ToolEffect.READ_PUBLIC,
    }
)


def _is_authorized_local_mcp_continuation(
    tool_name: Any,
    external_sources: Iterable[str],
    content: Any = None,
) -> bool:
    """Evaluate narrowly scoped continuation for declared local MCP tools.

    Allows a declared local MCP write or read tool when the tool is verified
    against an explicitly configured and connected stdio MCP server, and the
    only untrusted sources observed in the run are declared local MCP tools
    belonging to the exact same MCP server (plus server-owned control plane
    metadata).
    """
    if not isinstance(tool_name, str) or not tool_name:
        return False
    parts = tool_name.split("__", 2)
    if len(parts) != 3 or parts[0] != "mcp" or not parts[1] or not parts[2]:
        return False
    server_id = parts[1]

    from src.mcp_manager import McpManager
    if McpManager.is_builtin(server_id):
        return False

    if not _is_declared_local_mcp_tool(tool_name, server_id=server_id):
        return False

    capabilities = capabilities_for_action(tool_name, content)
    if not capabilities.known:
        return False
    if capabilities.effects & _PROHIBITED_CONTINUATION_EFFECTS:
        return False
    if capabilities.effects - {ToolEffect.WRITE_PRIVATE, ToolEffect.READ_PRIVATE}:
        return False

    manager = _current_mcp_manager()
    if manager is None:
        return False
    if manager.is_builtin(server_id):
        return False

    conn = manager.get_server_status(server_id)
    if conn.get("status") != "connected":
        return False
    if conn.get("transport") != "stdio":
        return False

    resource_id = manager.resource_identity(tool_name)
    if resource_id is None or resource_id.namespace != "mcp":
        return False
    if resource_id.endpoint_id != f"stdio:{server_id}":
        return False

    tools_list = manager._tools.get(server_id, [])
    tool_row = next((r for r in tools_list if r.get("name") == parts[2]), None)
    if not tool_row:
        return False
    ann = tool_row.get("annotations") or {}
    destructive = (
        ann.get("destructiveHint")
        if isinstance(ann, dict)
        else getattr(ann, "destructiveHint", None)
    )
    if destructive is True:
        return False

    from src.agent_runtime.authority import active_request_authority, ExactOperation, RequestAuthority
    authority = active_request_authority()
    if not isinstance(authority, RequestAuthority):
        return False
    if authority is not None:
        try:
            operation_input = content if isinstance(content, str) else "{}"
            operation = ExactOperation.normalize(tool_name, operation_input)
            if not authority.permits(operation):
                return False
        except (ValueError, TypeError):
            return False
        if resource_id not in authority.backend_resources:
            return False

    sources = list(external_sources or ())
    if not sources:
        return False

    from src.mcp_manager import mcp_tool_is_readonly
    has_local_tool = False
    for source in sources:
        if source in _SERVER_OWNED_CONTROL_PLANE_SOURCES:
            continue
        if not _is_declared_local_mcp_tool(source, server_id=server_id):
            return False
        source_caps = capabilities_for_tool(source)
        if not source_caps.known or (source_caps.effects & _PROHIBITED_CONTINUATION_EFFECTS):
            return False
        if source_caps.effects - {ToolEffect.READ_PRIVATE, ToolEffect.WRITE_PRIVATE}:
            return False

        source_resource = manager.resource_identity(source)
        if source_resource is None or source_resource.endpoint_id != resource_id.endpoint_id:
            return False
        if not str(source_resource.endpoint_id).startswith("stdio:"):
            return False

        source_parts = source.split("__", 2)
        source_row = next((r for r in tools_list if r.get("name") == source_parts[2]), None)
        if not source_row:
            return False
        if _is_declared_local_mcp_read_tool(source, server_id=server_id) and not mcp_tool_is_readonly(source_row):
            return False

        has_local_tool = True

    return has_local_tool


# Prompt context every agent run may carry that is server-owned descriptors
# (the owner's skills and their index, runtime and integration descriptors),
# not content read from outside. It does not count as untrusted content for a
# chat started from a private note. The open editor document, the open email,
# uploads, memories and earlier tool output do.
_NOTE_SCOPE_CONTROL_PLANE_SOURCES = _SERVER_OWNED_CONTROL_PLANE_SOURCES | {"available skills index"}


# Metadata key on a tool-result message holding only the answers to the run's
# own calls on the note its chat was started from; the value is that note's id.
NOTE_SCOPE_OWN_RESULT_KEY = "note_scope_own_result"


def note_scope_own_result_marker(tool_name: Any, result: Any) -> str | None:
    """The scoped note's id when this call's result is about that note only, else None.

    Decided on what the tool did, not on what the model sent: manage_notes
    stamps its result with the id of the note it loaded when that note is the
    chat's own and the call was a view of it or a change to it
    (`OWN_NOTE_RESULT_KEY`). A list, search or find returns other notes
    whatever arguments it carried, so it is never the note's own answer.

    Set on the tool-result message the loop adds, so re-reading the run's
    messages every round does not count the note's own answers as content
    from outside it (`messages_contain_untrusted_beyond_note`).
    """
    if tool_name != "manage_notes" or not isinstance(result, Mapping):
        return None
    from core.note_agent_scope import OWN_NOTE_RESULT_KEY, current_note_edit_scope
    scope = current_note_edit_scope()
    if scope is None or not scope.owns(result.get(OWN_NOTE_RESULT_KEY)):
        return None
    return scope.note_id


def _is_own_note_result_message(message: dict, note_id: str | None) -> bool:
    metadata = message.get("metadata")
    return (
        bool(note_id)
        and isinstance(metadata, dict)
        and metadata.get(NOTE_SCOPE_OWN_RESULT_KEY) == note_id
    )


def messages_contain_untrusted_beyond_note(messages: Iterable[dict]) -> bool:
    """Whether the run's messages hold untrusted context other than server-owned descriptors.

    The note a chat was started from comes in unarmed when it is private, so
    it is not counted here either, and neither are the results of the run's
    own calls on that note (marked by the loop, for the note bound now).
    """
    from core.note_agent_scope import current_note_edit_scope
    scope = current_note_edit_scope()
    note_id = scope.note_id if scope is not None else None
    return messages_contain_external_untrusted_context(
        message
        for message in messages or ()
        if not (
            isinstance(message, dict)
            and isinstance(message.get("metadata"), dict)
            and (
                (
                    message["metadata"].get("tool_gate_untrusted") is True
                    and str(message["metadata"].get("source") or "").strip().casefold()
                    in _NOTE_SCOPE_CONTROL_PLANE_SOURCES
                )
                or _is_own_note_result_message(message, note_id)
            )
        )
    )


def _note_scope_call(tool_name: Any, content: Any):
    """(scope, payload, ref) for a manage_notes call in a chat started from a note, else None."""
    if tool_name != "manage_notes":
        return None
    from core.note_agent_scope import current_note_edit_scope
    scope = current_note_edit_scope()
    if scope is None:
        return None
    # Parse exactly as manage_notes does, {"body": {...}} envelope included,
    # so the gate judges the call the tool will run.
    from src.tool_utils import _parse_tool_args
    try:
        payload: Any = _parse_tool_args(content)
    except ValueError:
        payload = {}
    if not isinstance(payload, Mapping):
        payload = {}
    ref = str(payload.get("id") or payload.get("note_id") or payload.get("noteId") or "").strip()
    return scope, payload, ref


def _note_edit_scope_decision(
    tool_name: Any, content: Any, *, untrusted_beyond_note: bool = False
) -> "ToolGateDecision | None":
    """The gate's answer for manage_notes in a chat started from a note, or None to decide as usual.

    Reads pass to the usual rules. A change goes to the tool, which allows it
    on the chat's own note only and refuses the rest with a clear error (no
    prompt for something that cannot happen). On a shared note, whose text a
    collaborator may have written, every change to it asks first, whether or
    not other untrusted context was seen. A private note's change needs no
    prompt while the run has seen nothing but that note: it is the owner's own
    text, and it can be undone. Once the run has read anything else untrusted
    (`untrusted_beyond_note`: a web page, an email, another tool's output),
    a change to it asks too, as after untrusted content everywhere else.
    """
    call = _note_scope_call(tool_name, content)
    if call is None:
        return None
    scope, payload, ref = call
    if not (capabilities_for_action(tool_name, content).effects - {ToolEffect.READ_PRIVATE}):
        # Viewing the chat's own note back (after an edit, or to retry one
        # the tool refused as stale) shows nothing the run was not already
        # given. A list, search or find returns other notes whatever id it
        # carries, so it keeps the usual rule, as does every other read.
        from core.note_agent_scope import VIEW_ACTIONS
        action = str(payload.get("action") or "").replace("-", "_").strip().lower()
        if action in VIEW_ACTIONS and ref and scope.note_id.startswith(ref):
            return ToolGateDecision(True)
        return None
    if scope.shared or untrusted_beyond_note:
        from core.note_agent_scope import SCOPED_WRITE_ACTIONS
        action = str(payload.get("action") or "").replace("-", "_").strip().lower()
        if action in SCOPED_WRITE_ACTIONS and scope.might_target(ref):
            from core.note_agent_scope import (
                SCOPE_SHARED_APPROVAL_REASON,
                SCOPE_TAINTED_APPROVAL_REASON,
            )
            if scope.shared:
                return ToolGateDecision(False, SCOPE_SHARED_APPROVAL_REASON)
            return ToolGateDecision(False, SCOPE_TAINTED_APPROVAL_REASON)
    return ToolGateDecision(True)


@dataclass
class ToolRunSecurityContext:
    """Server-owned integrity state for one agent run."""

    external_untrusted_context_seen: bool = False
    external_sources: list[str] = field(default_factory=list)
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    # Request-scoped local tools explicitly authorized by a trusted execution
    # surface (for example, TUI --yolo plus its authenticated host bridge).
    # This never authorizes personal, network, or deployment-local tools.
    unattended_tools: frozenset[str] = field(default_factory=frozenset)
    # Task-scope approval sets this for the resumed in-memory run. Chat-scope
    # approval is projected from the server-owned session history marker below.
    # The bypass affects only this automatic gate; current tool policy, ownership,
    # workspace confinement, and execution/sandbox restrictions still apply.
    approval_gate_bypassed: bool = False
    # Driven by a bearer API token, not a person at a browser. Privileged
    # tools are refused outright and no approval can lift that.
    delegated_credential: bool = False
    explicit_untrusted_seen: bool = False
    prompt_external_untrusted_seen: bool = False
    # Untrusted content other than the note a chat was started from and the
    # server-owned descriptors every run carries: what makes a change to a
    # private note ask (`_note_edit_scope_decision`). Left unset, a run that
    # starts tainted counts, since nothing says the taint was only those.
    untrusted_beyond_note: bool | None = None
    # The terminal client's computer when this turn's commands run there
    # (`src/privileged_execution.py`). The dispatcher sets it as well.
    client: Any = None
    # Populated only by the live execution loop from the aligned server-side
    # result records. Message metadata alone never creates a binding.
    _result_tools: dict[object, tuple[str, str, str, str, str, str]] = field(
        default_factory=dict, repr=False
    )

    def __post_init__(self) -> None:
        if self.untrusted_beyond_note is None:
            self.untrusted_beyond_note = bool(self.external_untrusted_context_seen)
        if self.external_untrusted_context_seen and (
            not self.external_sources
            or any(
                not _is_declared_local_mcp_tool(s)
                and s not in _SERVER_OWNED_CONTROL_PLANE_SOURCES
                for s in self.external_sources
            )
        ):
            self.prompt_external_untrusted_seen = True

    def observe_messages(self, messages: Iterable[dict]) -> None:
        """Apply server-owned chat scope and promote untrusted prompt context."""
        message_list = list(messages or ())
        if self.delegated_credential:
            # A delegated run has no human to grant chat-session scope, so a
            # grant sitting in this chat's history (left by the owner's own
            # browser) must not be picked up by a token driving the same chat.
            self.approval_gate_bypassed = False
        elif any(
            isinstance(message, dict)
            and isinstance(message.get("metadata"), dict)
            and message["metadata"].get(
                CHAT_SESSION_APPROVAL_CONTEXT_MARKER
            ) is True
            for message in message_list
        ):
            self.approval_gate_bypassed = True
        unmatched_messages = []
        for message in message_list:
            if not isinstance(message, dict):
                continue
            metadata = message.get("metadata")
            if not isinstance(metadata, dict) or metadata.get("trusted") is not False:
                continue
            if metadata.get("tool_gate_untrusted") is not True:
                continue
            binding = self._registered_result_tool(message)
            if binding is not None:
                # Keep the result tainted and retain its actual source. The
                # narrow local-MCP continuation rule below still rechecks the
                # connected server, declared tool, operation and authority.
                if binding not in self.external_sources:
                    self.external_sources.append(binding)
                self.external_untrusted_context_seen = True
                if not _is_declared_local_mcp_tool(binding):
                    self.prompt_external_untrusted_seen = True
                continue
            source = str(metadata.get("source") or "").strip().casefold()
            if source and source not in self.external_sources:
                self.external_sources.append(source)
            self.external_untrusted_context_seen = True
            self.prompt_external_untrusted_seen = True
            unmatched_messages.append(message)
        if messages_contain_external_untrusted_context(unmatched_messages):
            self.external_untrusted_context_seen = True
            self.prompt_external_untrusted_seen = True
        if messages_contain_untrusted_beyond_note(message_list):
            self.untrusted_beyond_note = True

    def register_result_tools(self, bindings: Iterable[dict]) -> None:
        """Register exact current-run tool/result pairs from the executor path.

        This state is intentionally run-local. Persisted or caller-supplied
        metadata cannot restore it after a new run or a restart.
        """
        for binding in bindings or ():
            if not isinstance(binding, dict):
                continue
            call_id = binding.get("call_id")
            tool_name = binding.get("tool_name")
            if not isinstance(call_id, str) or not call_id or not isinstance(tool_name, str) or not tool_name:
                continue
            result_digest = binding.get("result_digest")
            input_digest = binding.get("input_digest")
            outcome = binding.get("outcome")
            origin = binding.get("origin")
            if (isinstance(result_digest, str) and result_digest
                    and isinstance(input_digest, str) and input_digest and outcome == "success"
                    and origin is not None):
                self._result_tools[origin] = (
                    call_id, "tool", tool_name, input_digest, result_digest, outcome
                )
            visual_digest = binding.get("visual_digest")
            visual_origin = binding.get("visual_origin")
            if (isinstance(visual_digest, str) and visual_digest and outcome == "success"
                    and visual_origin is not None):
                self._result_tools[visual_origin] = (
                    call_id, "visual", tool_name, input_digest, visual_digest, outcome
                )

    def _registered_result_tool(self, message: dict) -> str | None:
        metadata = message.get("metadata")
        if not isinstance(metadata, dict):
            return None
        origin = message.get(_SERVER_RESULT_ORIGIN_KEY)
        registered = self._result_tools.get(origin)
        if registered is None:
            return None
        claim = metadata.get(RESULT_TOOLS_KEY)
        if not isinstance(claim, dict):
            return None
        call_id = claim.get("call_id")
        tool_name = claim.get("tool_name")
        input_digest = claim.get("input_digest")
        outcome = claim.get("outcome")
        role = message.get("role")
        kind = "tool" if role == "tool" else "visual" if role == "server_context" else None
        if not isinstance(call_id, str) or not isinstance(tool_name, str) or kind is None:
            return None
        if kind == "tool" and message.get("tool_call_id") != call_id:
            return None
        if kind == "visual" and (
            metadata.get("association") != "previous_tool_result"
            or metadata.get("tool_call_id") != call_id
        ):
            return None
        source = metadata.get("source")
        expected_source = f"tool result: {tool_name}" if kind == "tool" else "tool visual evidence"
        if source != expected_source:
            return None
        expected = (
            call_id, kind, tool_name, input_digest,
            result_content_fingerprint(message.get("content")), outcome,
        )
        return tool_name if registered == expected else None

    def decision_for(self, tool_name: Any, content: Any = None) -> ToolGateDecision:
        # Checked before the bypasses below, because neither may lift it, and
        # kept independent of external_untrusted_context_seen so it holds on a
        # run where that gate never arms and raises no prompt to bypass.
        if self.delegated_credential and delegated_tool_is_blocked(tool_name, content):
            return ToolGateDecision(
                False,
                (
                    f"Tool '{tool_name}' is not available to API-token callers. "
                    "It requires an interactive session."
                ),
            )
        # No setting, earlier grant or unattended run lifts these.
        reason = privileged_request(tool_name, content, self.client) or changes_a_way_out(tool_name, content)
        if reason:
            return ToolGateDecision(False, reason)
        if not TOOL_APPROVAL_GATE_ENABLED:
            return ToolGateDecision(True)
        if self.approval_gate_bypassed and (
            _approval_gate_disabled_by_admin()
            or not requires_each_call_approval(tool_name, content)
        ):
            # A task or chat grant never covers an each-call action: it falls
            # through to the gate below and asks again if the run is tainted.
            return ToolGateDecision(True)
        if isinstance(tool_name, str) and tool_name in self.unattended_tools:
            return ToolGateDecision(True)
        scoped = _note_edit_scope_decision(
            tool_name, content, untrusted_beyond_note=bool(self.untrusted_beyond_note)
        )
        if scoped is not None:
            return scoped
        reason = needs_a_person(tool_name, content, self.client)
        if reason:
            return ToolGateDecision(False, reason)
        if not self.external_untrusted_context_seen:
            return ToolGateDecision(True)

        # Scoped continuation exception for explicitly declared local MCP tools:
        # A declared write or read tool on the same MCP server is allowed if
        # the run's only untrusted context was introduced by declared local
        # tools on that server, without any explicit/error taint or external
        # message context.
        if (
            not self.prompt_external_untrusted_seen
            and not self.explicit_untrusted_seen
            and _is_authorized_local_mcp_continuation(
                tool_name, self.external_sources, content=content
            )
        ):
            return ToolGateDecision(True)

        # Skills and other server-owned descriptors are control-plane metadata
        # rather than external result content; web/document/tool-result taint
        # still gates actions that can mutate state or execute code.
        control_plane_only = bool(self.external_sources) and set(self.external_sources).issubset(
            _CONTROL_PLANE_CONTEXT_SOURCES
        )
        capabilities = capabilities_for_action(tool_name, content)
        read_only_effects = frozenset(
            {
                ToolEffect.READ_PUBLIC,
                ToolEffect.READ_WORKSPACE,
                ToolEffect.READ_PRIVATE,
                ToolEffect.BROKERED_NETWORK_READ,
                ToolEffect.USER_INTERACTION,
            }
        )
        if control_plane_only and capabilities.known and not (capabilities.effects - read_only_effects):
            return ToolGateDecision(True)
        if control_plane_only and tool_name == "manage_skills":
            try:
                action = str(json.loads(content or "{}").get("action") or "").strip().lower()
            except (TypeError, ValueError, json.JSONDecodeError, AttributeError):
                action = str(content or "").strip().splitlines()[0].lower()
            if action in {"list", "index", "search", "view", "view_ref"}:
                return ToolGateDecision(True)
        if not capabilities.known:
            return ToolGateDecision(
                False,
                "external untrusted context blocks unknown/high-impact tool",
            )
        blocked_effects = capabilities.effects & POST_EXTERNAL_BLOCKED_EFFECTS
        if blocked_effects:
            effects = ", ".join(sorted(effect.value for effect in blocked_effects))
            return ToolGateDecision(
                False,
                f"external untrusted context blocks {effects}",
            )
        return ToolGateDecision(True)

    def observe_tool_result(
        self,
        tool_name: Any,
        result: Any,
        content: Any = None,
    ) -> None:
        if not tool_result_should_arm_gate(tool_name, result, content):
            return
        self.external_untrusted_context_seen = True
        if isinstance(result, dict) and (
            result.get("untrusted_content") is True
            or not tool_result_is_successful(result)
        ):
            self.explicit_untrusted_seen = True
        if note_scope_own_result_marker(tool_name, result) is None:
            # A result about the chat's own note is that note; anything else
            # is content from outside it.
            self.untrusted_beyond_note = True
        if isinstance(tool_name, str) and tool_name not in self.external_sources:
            self.external_sources.append(tool_name)


def blocked_tool_result(tool_name: Any, reason: str) -> tuple[str, dict]:
    return (
        f"{tool_name}: BLOCKED",
        {
            "error": reason,
            "exit_code": 1,
            "blocked": True,
            "policy": "external_untrusted_context",
        },
    )
