"""
mcp_manager.py

Manages connections to MCP (Model Context Protocol) tool servers.
Each server exposes tools that are made available to the agent loop.
"""

import json
import logging
import os
import re
import asyncio 
import contextlib
import contextvars
from collections import Counter
from contextvars import ContextVar
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from src.database import McpServer, SessionLocal

from src.mcp_result import normalize_call_result, tool_ui_resource_uri

logger = logging.getLogger(__name__)

BROWSER_MCP_SERVER_ID = "builtin_browser"


_HTTP_CONNECT_WAIT_SECONDS = 8.0
_STARTUP_CONNECT_TIMEOUT_SECONDS = 20
# What the MCP SDK says when a server answers a call with 404 (src/mcp_oauth.py).
_SDK_ENDED_CALL = "Session terminated"
# Pauses before a changed tool list that could not be read is asked for again.
_TOOL_LIST_RETRY_SECONDS = (1, 5, 30)


def browser_mcp_call_timeout() -> float:
    """Upper bound for one Playwright MCP tool call, in seconds."""

    try:
        value = float(os.environ.get("ODYSSEUS_BROWSER_MCP_CALL_TIMEOUT_S", "90"))
    except ValueError:
        return 90.0
    return value if value > 0 else 90.0


# Per-call upper bound for every MCP server (setting ``mcp_call_timeout_seconds``).
# A backstop against hung servers, generous enough for slow tools such as image
# generation on modest hardware. 0 disables the limit.
DEFAULT_MCP_CALL_TIMEOUT_SECONDS = 1800.0
_MCP_CALL_TIMEOUT_MAX_SECONDS = 86400.0


def mcp_call_timeout() -> Optional[float]:
    """Upper bound for one MCP tool call on any server, or None for no limit."""
    try:
        from src.settings import get_setting

        raw = get_setting("mcp_call_timeout_seconds", DEFAULT_MCP_CALL_TIMEOUT_SECONDS)
    except Exception:
        raw = DEFAULT_MCP_CALL_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = DEFAULT_MCP_CALL_TIMEOUT_SECONDS
    if value != value or value < 0:  # NaN or negative: fall back to the default
        value = DEFAULT_MCP_CALL_TIMEOUT_SECONDS
    if value == 0:
        return None
    return min(value, _MCP_CALL_TIMEOUT_MAX_SECONDS)


def _not_repeated_error(qualified_name: str, what: str) -> str:
    return (
        f"MCP call {qualified_name} {what} The call was not repeated and its "
        "effect is unknown (it may or may not have run); check the current "
        "state before retrying."
    )

def _format_mcp_connection_error(name: str, command: str = "", args: Optional[List[str]] = None, error: Exception = None) -> str:
    """Return a user-actionable MCP connection error message."""
    args = args or []
    raw_error = str(error) if error else "Unknown error"
    command_line = " ".join([command or "", *args]).strip()
    lower_command = command_line.lower()

    if "@playwright/mcp" in lower_command:
        return (
            f"{raw_error}\n\n"
            "Browser MCP could not start. On fresh installs, cache the Playwright MCP package once before connecting:\n\n"
            "npx -y @playwright/mcp@latest --version\n\n"
            "Then restart Odysseus and reconnect the Browser MCP server."
        )

    return raw_error


# Caps for rendering untrusted MCP tool schemas into the agent prompt (issue #2660).
# MCP servers are third-party/user-added, so field names and parameter counts are
# untrusted input — bound them so an odd or hostile schema cannot distort the prompt.
_MCP_PARAM_MAX = 12   # max params rendered per tool
_MCP_TOKEN_MAX = 40   # max chars per rendered name / type token
_MCP_HINT_MAX = 300   # total-length backstop for the whole hint


def _sanitize_schema_token(value: Any, limit: int = _MCP_TOKEN_MAX) -> str:
    """Make an untrusted JSON-Schema token safe to splice into the prompt.

    Replaces control chars / newlines with a space, collapses whitespace, and
    length-caps the result, so a weird field name or type cannot inject newlines
    or run on. Normal short identifiers pass through unchanged.
    """
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _format_mcp_params(input_schema: Any) -> str:
    """Render an MCP tool's JSON-Schema inputs as a compact prompt hint.

    Without this the agent only sees a tool's name + description and has to
    guess its arguments (issue #2509). Produces e.g.
    ` Args (JSON): {"path": string (required), "limit": integer}` — names,
    coarse types, and required-ness, kept short so it stays prompt-friendly.
    Returns "" when there are no parameters.

    MCP servers are third-party, so names/types are sanitized and the parameter
    count + total length are capped (issue #2660); normal schemas are unaffected.
    """
    if not isinstance(input_schema, dict):
        return ""
    props = input_schema.get("properties")
    if not isinstance(props, dict) or not props:
        return ""
    required = set(input_schema.get("required") or [])
    parts = []
    for pname, pinfo in list(props.items())[:_MCP_PARAM_MAX]:
        pinfo = pinfo if isinstance(pinfo, dict) else {}
        ptype = pinfo.get("type") or "any"
        if isinstance(ptype, list):
            ptype = "|".join(str(x) for x in ptype)
        tag = f'"{_sanitize_schema_token(pname)}": {_sanitize_schema_token(ptype)}'
        if pname in required:
            tag += " (required)"
        parts.append(tag)
    extra = len(props) - len(parts)
    if extra > 0:
        parts.append(f"…+{extra} more")
    hint = " Args (JSON): {" + ", ".join(parts) + "}"
    if len(hint) > _MCP_HINT_MAX:
        hint = hint[:_MCP_HINT_MAX - 1].rstrip() + "…"
    return hint


# Tool-name prefixes that denote a read-only/inspection operation. Used to
# classify MCP tools for plan mode when the server provides no readOnlyHint.
# These are PREFIXES, not whole words (matched via str.startswith below), so a
# stem like "summar" intentionally covers "summarise"/"summarize"/"summary".
_MCP_READONLY_VERBS = (
    "list", "get", "read", "search", "fetch", "query", "find", "describe",
    "show", "view", "lookup", "count", "status", "info", "inspect", "summar",
)


def _tool_rows(tools: Any) -> List[Dict[str, Any]]:
    """The tools that a server lists, without any name it lists twice: nobody
    could tell which of the two a permission is for."""
    names = Counter(tool.name for tool in tools)
    for name, count in names.items():
        if count > 1:
            logger.warning("An MCP server lists %d tools named %r. None of them can be used.", count, name)
    return [_tool_row(tool) for tool in tools if names[tool.name] == 1]


def _tool_row(tool: Any) -> Dict[str, Any]:
    """What this app keeps of one tool that a server lists."""
    return {
        "name": tool.name,
        "description": tool.description or "",
        "input_schema": tool.inputSchema or {},
        # readOnlyHint / destructiveHint. Absent on many servers.
        "annotations": tool.annotations,
        # MCP Apps view (``_meta.ui.resourceUri``), carried to tool events.
        "ui_resource_uri": tool_ui_resource_uri(tool),
    }


_DESTRUCTIVE_WORDS = frozenset({
    "delete", "deletes", "remove", "removes", "erase", "destroy", "drop", "purge", "wipe", "truncate",
    "uninstall", "rm"})
# Not after a word for reading, as in list_merge_requests.
_HIGH_IMPACT_WORDS = frozenset({
    "merge", "publish", "unpublish", "pay", "payment", "payments", "purchase", "purchases", "refund",
    "refunds", "transfer", "transfers", "grant", "revoke", "trash", "charge",
    "payout", "reset"})
_READING_WORDS = frozenset({
    "list", "get", "read", "search", "fetch", "query", "find", "describe", "show", "view", "lookup",
    "inspect", "check", "retrieve", "summarize", "summarise"})


def mcp_tool_name_has_high_impact(name: Any) -> bool:
    """Whether a tool's name says that it deletes, merges, publishes or pays.
    A name can hide it, so this only adds to what a person says."""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", str(name or ""))
    words = re.split(r"[^a-z]+", name.lower())
    if _DESTRUCTIVE_WORDS.intersection(words):
        return True
    reads = False
    for word in words:
        if word in _HIGH_IMPACT_WORDS and not reads:
            return True
        # In fetch_and_merge the reading ends at "and".
        reads = word in _READING_WORDS or (reads and word not in {"and", "then", "or"})
    return False


def mcp_tool_is_readonly(tool: Dict) -> bool:
    """Classify an MCP tool as safe (non-mutating) for plan mode.

    Prefer the server's own annotations (readOnlyHint / destructiveHint). When
    absent, fall back to a tool-name verb heuristic, and FAIL CLOSED (treat as
    write) for anything that doesn't clearly read — plan mode must not run a
    write tool just because its intent is ambiguous.
    """
    ann = tool.get("annotations")
    # annotations may be a dict or a pydantic model
    read_hint = None
    destructive = None
    if ann is not None:
        if isinstance(ann, dict):
            read_hint = ann.get("readOnlyHint")
            destructive = ann.get("destructiveHint")
        else:
            read_hint = getattr(ann, "readOnlyHint", None)
            destructive = getattr(ann, "destructiveHint", None)
    if read_hint is True:
        return True
    if read_hint is False or destructive is True:
        return False
    # No usable hint — heuristic on the tool name's leading verb.
    name = (tool.get("name") or "").lower()
    return name.startswith(_MCP_READONLY_VERBS)


# The endpoint that the running connect_server call is for. A slow connect must
# not register its session under the setup of a newer one.
class _Superseded(Exception):
    """The server was connected anew, switched off or deleted while it was
    connecting."""


_connecting_endpoint: ContextVar[Optional[tuple]] = ContextVar("mcp_connecting_endpoint", default=None)


def server_configuration(transport, url, command, args, env) -> str:
    """Identifies one setup of a server, within this process."""
    from src.agent_runtime.remote_resources import configuration_incarnation

    return configuration_incarnation((transport, url or "", command or "", args or [], env or {}))


class McpManager:
    """Manages MCP server connections and tool routing."""

    def __init__(self):
        # server_id -> connection state
        self._connections: Dict[str, Dict[str, Any]] = {}
        # server_id -> list of tool schemas
        self._tools: Dict[str, List[Dict]] = {}
        # server_id -> MCP ClientSession
        self._sessions: Dict[str, Any] = {}
        # server_id -> exit stack (for cleanup)
        self._stacks: Dict[str, Any] = {}
        # server_id -> background connect task (HTTP transport / OAuth)
        self._connect_tasks: Dict[str, Any] = {}
        # Built-in stdio owners keep their AsyncExitStack in the task that
        # entered it. AnyIO cancel scopes must be exited by that same task.
        self._owner_shutdown_events: Dict[str, asyncio.Event] = {}
        self._owner_tasks: Dict[str, asyncio.Task] = {}
        # Tracking updates to tools/connections for RAG indexing / prompt cache
        self._generation = 0
        # Identity of the actual connection, not a PID or lifecycle contract.
        self._resource_connections = {}
        self._resource_endpoints = {}
        self._resource_owners = {}
        # server_id -> its last announcement of a tool list that is not read yet
        self._unread_tool_lists: Dict[str, object] = {}
        # server_id -> why its last call needs a person to sign in
        self._sign_in_problems: Dict[str, str] = {}
        # server_id -> (its address, the rights that a refused call needs), and
        # the tool and inputs of that call. The next connection signs in for them.
        self._rights_needed: Dict[str, Tuple[str, str]] = {}
        self._rights_needed_by: Dict[str, Tuple[str, Dict]] = {}
        self._tool_list_reads: Set[asyncio.Task] = set()

    async def connect_server(
        self,
        server_id: str,
        name: str,
        transport: str,
        command: Optional[str] = None,
        args: Optional[List[str]] = None,
        env: Optional[Dict[str, str]] = None,
        url: Optional[str] = None,
        *,
        describe_env_identity: bool = True,
        in_process_server: Any = None,
    ) -> bool:
        """Connect to an MCP server via stdio, SSE, or Streamable HTTP transport,
        or in memory to a built-in server object (``in_process``)."""
        connecting = _connecting_endpoint.set(None)
        try:
            from src.agent_runtime.remote_resources import endpoint_identity
            endpoint = (
                endpoint_identity(url) if transport in {"sse", "http"} else f"{transport}:{server_id}",
                server_configuration(transport, url, command, args, env))
            self._resource_endpoints[server_id] = endpoint
            self._give_up_connecting(server_id)
            _connecting_endpoint.set(endpoint)
            if not self.is_builtin(server_id):
                from src.tool_permissions import end_outdated
                end_outdated(server_id)  # also when this setup never connects
            if server_id == "memory":
                effective_env = env or {}
                self._resource_owners[server_id] = (
                    str(effective_env.get("ODYSSEUS_MCP_MEMORY_OWNER") or "").strip()
                    or str(effective_env.get("ODYSSEUS_MEMORY_OWNER") or "").strip()
                )
            if transport == "stdio":
                connecting_stdio = self._connect_stdio(
                    server_id, name, command, args or [], env or {},
                    describe_env_identity=describe_env_identity,
                )
                # Built-in servers are connected by a task that holds them already.
                res = await (connecting_stdio if self.is_builtin(server_id)
                             else self._hold_when_connected(server_id, connecting_stdio))
            elif transport == "in_process" and in_process_server is not None:
                res = await self._connect_in_process(server_id, name, in_process_server)
            elif transport == "sse":
                res = await self._hold_when_connected(server_id, self._connect_sse(server_id, name, url))
            elif transport == "http":
                res = await self._start_http_connect(server_id, name, url)
            else:
                logger.error(f"Unknown MCP transport: {transport}")
                res = False
            if res:
                self._generation += 1
            return res
        except Exception as e:
            earlier = self._is_wanted(server_id) and server_id in self._owner_tasks and not self.is_builtin(server_id)
            if earlier:
                await self.disconnect_server(server_id)
            if not self._is_wanted(server_id) and not (earlier and server_id not in self._resource_endpoints):
                logger.info("Gave up connecting %s (%s): something newer was asked for", name, server_id)
                return (not self.is_builtin(server_id)  # its caller would hold the newer one
                        and self._connections.get(server_id, {}).get("status") == "connected")
            logger.error(f"Failed to connect MCP server {name} ({server_id}): {e}")
            error_message = _format_mcp_connection_error(name, command or "", args or [], e)
            self._connections[server_id] = {"status": "error", "error": error_message, "name": name}
            self._generation += 1
            return False
        finally:
            _connecting_endpoint.reset(connecting)

    def _is_wanted(self, server_id: str) -> bool:
        """Whether the connection being made is the one asked for last. That
        one counts, not the one that finishes last."""
        endpoint = _connecting_endpoint.get()
        return endpoint is None or self._resource_endpoints.get(server_id) is endpoint

    def _still_wanted(self, server_id: str) -> None:
        """Asked just before a connection is registered."""
        if not self._is_wanted(server_id):
            raise _Superseded

    def _give_up_connecting(self, server_id: str) -> None:
        task = self._connect_tasks.pop(server_id, None)
        if task is not None and not task.done():
            task.cancel()

    async def _hold_when_connected(self, server_id: str, connecting: Any) -> bool:
        """Connect in a task of its own, which also closes the connection. When
        the request that asked for it ends, the tasks it started are cancelled,
        and those that serve the connection must not be among them."""
        ready = asyncio.get_running_loop().create_future()

        async def _own():
            try:
                connected = await connecting
            except BaseException as e:
                if not ready.done():
                    ready.set_exception(e if isinstance(e, Exception) else ConnectionError("The connection was given up"))
                if not isinstance(e, Exception):
                    raise
                return
            finally:
                connecting.close()  # when it never started
            if not ready.done():
                ready.set_result(connected)
            if connected:
                await self.hold_owned_connection(server_id)

        task = self._connect_tasks[server_id] = asyncio.create_task(_own())
        # Giving up can cancel the task before it ever runs.
        task.add_done_callback(lambda _task: ready.done() or ready.set_exception(_Superseded()))
        try:
            return await ready
        except asyncio.CancelledError:
            # Not when it was given up already: a second cancel would interrupt
            # the closing of the server's process.
            if self._connect_tasks.get(server_id) is task:
                task.cancel()
            raise
        finally:
            if self._connect_tasks.get(server_id) is task:  # from here on it is an owner
                self._connect_tasks.pop(server_id)

    async def _connect_stdio(
        self, server_id: str, name: str, command: str, args: List[str], env: Dict[str, str],
        *, describe_env_identity: bool = True,
    ) -> bool:
        """Connect to an MCP server via stdio transport."""
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
            from contextlib import AsyncExitStack

            from src.builtin_mcp import mcp_stdio_env
            child_env = mcp_stdio_env(env)
            server_params = StdioServerParameters(
                command=command,
                args=args,
                env=child_env,
            )

            stack = AsyncExitStack()
            registered = False

            try:
                transport = await stack.enter_async_context(stdio_client(server_params))
                read_stream, write_stream = transport
                session = await stack.enter_async_context(ClientSession(
                    read_stream, write_stream, message_handler=self._on_server_message(server_id)))

                await session.initialize()
                tools_result = await session.list_tools()

                tools = _tool_rows(tools_result.tools)

                # Extract identity hints from env vars (e.g. email address, API name)
                # so tool descriptions can distinguish between multiple instances of
                # the same MCP server (e.g. two email accounts).
                identity_hints = []
                # Operator-provided built-in service configuration is not
                # user-authored display metadata and must not enter schemas.
                if describe_env_identity:
                    for k, v in (env or {}).items():
                        k_lower = k.lower()
                        if any(x in k_lower for x in ["email_address", "account", "user", "username"]):
                            identity_hints.append(v)
                identity = ", ".join(identity_hints) if identity_hints else ""

                self._still_wanted(server_id)
                self._sessions[server_id] = session
                self._register_resource_connection(server_id, session)
                self._stacks[server_id] = stack
                self._tools[server_id] = tools
                self._connections[server_id] = {
                    "status": "connected",
                    "name": name,
                    "transport": "stdio",
                    "tool_count": len(tools),
                    "identity": identity,
                }

                registered = True

            finally:
                if not registered:
                    await stack.aclose()

            logger.info(f"MCP server connected: {name} ({server_id}) - {len(tools)} tools via stdio")
            self._end_outdated_permissions(server_id)
            return True

        except ImportError:
            logger.warning("MCP package not installed. Install with: pip install mcp")
            self._connections[server_id] = {
                "status": "error",
                "error": "mcp package not installed",
                "name": name,
            }
            return False

    async def _connect_in_process(self, server_id: str, name: str, server: Any) -> bool:
        """Connect in memory to an MCP server object running on this loop.

        A task of its own opens, holds and closes the connection, so any task
        may connect or disconnect. It starts with an empty context, so tool
        calls inherit nothing from whoever connected.
        """
        from mcp.shared.memory import create_connected_server_and_client_session

        ready = asyncio.get_running_loop().create_future()
        shutdown = asyncio.Event()

        async def _own():
            try:
                async with create_connected_server_and_client_session(server) as session:
                    result = (session, (await session.list_tools()).tools)
                    if not ready.done():
                        ready.set_result(result)
                    await shutdown.wait()
            except Exception as e:
                if ready.done():
                    logger.warning("In-process MCP server %s stopped: %s", server_id, e)
                else:
                    ready.set_exception(e)

        task = asyncio.create_task(_own(), context=contextvars.Context())
        try:
            session, listed = await ready
        except BaseException:
            shutdown.set()
            raise
        self._owner_shutdown_events[server_id] = shutdown
        self._owner_tasks[server_id] = task
        self._sessions[server_id] = session
        self._register_resource_connection(server_id, session)
        self._tools[server_id] = _tool_rows(listed)
        self._connections[server_id] = {
            "status": "connected",
            "name": name,
            "transport": "in_process",
            "tool_count": len(listed),
            "identity": "",
        }
        logger.info(f"MCP server connected: {name} ({server_id}) - {len(listed)} tools in process")
        return True

    async def _connect_sse(self, server_id: str, name: str, url: str) -> bool:
        """Connect to an MCP server via SSE transport."""
        try:
            from mcp import ClientSession
            from mcp.client.sse import sse_client
            from contextlib import AsyncExitStack

            stack = AsyncExitStack()
            registered = False

            try:
                transport = await stack.enter_async_context(sse_client(url))
                read_stream, write_stream = transport
                session = await stack.enter_async_context(ClientSession(
                    read_stream, write_stream, message_handler=self._on_server_message(server_id)))

                await session.initialize()
                tools_result = await session.list_tools()

                tools = _tool_rows(tools_result.tools)

                self._still_wanted(server_id)
                self._sessions[server_id] = session
                self._register_resource_connection(server_id, session)
                self._stacks[server_id] = stack
                self._tools[server_id] = tools
                self._connections[server_id] = {
                    "status": "connected",
                    "name": name,
                    "transport": "sse",
                    "tool_count": len(tools),
                }

                registered = True

                logger.info(f"MCP server connected: {name} ({server_id}) - {len(tools)} tools via SSE")
                self._end_outdated_permissions(server_id)
                return True

            finally:
                if not registered:
                    await stack.aclose()

        except ImportError:
            logger.warning("MCP package not installed. Install with: pip install mcp")
            self._connections[server_id] = {"status": "error", "error": "mcp package not installed", "name": name}
            return False

    async def _start_http_connect(self, server_id: str, name: str, url: str, wait: float = _HTTP_CONNECT_WAIT_SECONDS) -> bool:
        """Begin a Streamable HTTP connect in the background. Returns within
        `wait` seconds: True if it connected (cached-token path), otherwise the
        flow is awaiting browser authorization and status becomes 'needs_auth'."""
        import asyncio
        self._connections[server_id] = {"status": "connecting", "name": name, "transport": "http"}
        task = asyncio.create_task(self._connect_http(server_id, name, url))
        self._connect_tasks[server_id] = task
        done, _ = await asyncio.wait({task}, timeout=wait)
        if task in done:
            try:
                return task.result()
            except asyncio.CancelledError:
                raise _Superseded from None
            except Exception as e:
                self._connections[server_id] = {"status": "error", "error": str(e), "name": name}
                return False
        self._still_wanted(server_id)  # an old attempt can take long to end
        # Still running → either awaiting authorization, or discovery/DCR is
        # still in flight. If _on_redirect already published needs_auth+auth_url,
        # leave it; otherwise mark needs_auth (auth_url filled in once it fires).
        from src.mcp_oauth import pop_auth_url
        cur = self._connections.get(server_id, {})
        if cur.get("status") != "needs_auth":
            self._connections[server_id] = {
                "status": "needs_auth", "name": name, "transport": "http",
                "auth_url": pop_auth_url(server_id),
            }
        return False

    async def _connect_http(self, server_id: str, name: str, url: str) -> bool:
        """Connect to a Streamable HTTP MCP server (with automatic OAuth)."""
        try:
            from mcp import ClientSession
            from mcp.client.streamable_http import streamablehttp_client
            from contextlib import AsyncExitStack
            from src.mcp_oauth import build_provider, clear_auth_url

            def _on_redirect(auth_url):
                # Publish needs_auth the moment the URL is known, independent of
                # how long discovery/DCR took (may exceed the bounded start wait).
                self._connections[server_id] = {
                    "status": "needs_auth", "name": name, "transport": "http",
                    "auth_url": auth_url,
                }

            provider = build_provider(server_id, url, on_redirect=_on_redirect)
            asked_at, rights = self._rights_needed.pop(server_id, ("", ""))
            if asked_at == url:
                provider.rights_needed = rights
            stack = AsyncExitStack()
            try:
                transport = await stack.enter_async_context(streamablehttp_client(url, auth=provider))
                read_stream, write_stream, _get_session_id = transport
                session = await stack.enter_async_context(ClientSession(
                    read_stream, write_stream, message_handler=self._on_server_message(server_id)))
                await session.initialize()

                tools_result = await session.list_tools()
            except BaseException:
                # Close the half-open transport here, in the task that entered
                # it. Left for the garbage collector, its AnyIO cancel scope is
                # exited from the wrong task and the event loop keeps spinning
                # (#5518). Its own teardown error would only mask the real one.
                with contextlib.suppress(Exception):
                    await stack.aclose()
                raise
            tools = _tool_rows(tools_result.tools)

            def _on_refused(status, rights):
                if self._sessions.get(server_id) is not session:
                    return
                if rights:
                    self._rights_needed[server_id] = (url, rights)
                    self._sign_in_problems[server_id] = (
                        "This call needs more rights than the sign-in to this server gave. "
                        "Reconnect the server to sign in with them.")
                    return
                if status == 403:
                    self._sign_in_problems[server_id] = "The server refused this call (HTTP 403)."
                    return
                problem = "The sign-in to this server has ended. Reconnect it to sign in again."
                self._sign_in_problems[server_id] = problem
                self._connections[server_id] = {
                    **self._connections[server_id], "status": "error", "error": problem}

            provider.on_refused = _on_refused
            provider.connected = True
            self._sessions[server_id] = session
            self._register_resource_connection(server_id, session)
            self._stacks[server_id] = stack
            self._tools[server_id] = tools
            self._connections[server_id] = {
                "status": "connected", "name": name, "transport": "http",
                "tool_count": len(tools),
            }
            clear_auth_url(server_id)
            # Tools changed (this can complete after connect_server already
            # returned, via the background OAuth flow), so bump the generation
            # to invalidate the tool-prompt cache.
            self._generation += 1
            logger.info(f"MCP server connected: {name} ({server_id}) - {len(tools)} tools via http")
            self._end_outdated_permissions(server_id)
            return True
        except ImportError:
            logger.warning("MCP package not installed. Install with: pip install mcp")
            self._connections[server_id] = {"status": "error", "error": "mcp package not installed", "name": name}
            return False
        except Exception as e:
            logger.error(f"Failed to connect HTTP MCP server {name} ({server_id}): {e}")
            self._connections[server_id] = {"status": "error", "error": str(e), "name": name}
            return False

    async def disconnect_server(self, server_id: str):
        """Disconnect from an MCP server."""
        # Cancel any in-flight connect so it stops
        # publishing status for a server that may be getting deleted.
        self._give_up_connecting(server_id)
        try:
            from src.mcp_oauth import clear_auth_url
            clear_auth_url(server_id)
        except Exception:
            pass

        # Built-in stdio transports are entered by a long-lived owner task.
        # Signal it and let that task close the stack; closing it here would
        # violate AnyIO cancel-scope task affinity and leak subprocesses.
        owner_event = self._owner_shutdown_events.pop(server_id, None)
        owner_task = self._owner_tasks.pop(server_id, None)
        stack = self._stacks.pop(server_id, None)
        # Before anything is awaited: another connection may be made meanwhile,
        # and this must not remove it.
        self._resource_endpoints.pop(server_id, None)  # ends what is connecting
        self._forget_connection(server_id)
        if owner_event is not None:
            owner_event.set()
            if owner_task is not None and owner_task is not asyncio.current_task():
                try:
                    await owner_task
                except asyncio.CancelledError:
                    pass
                except Exception as e:
                    logger.warning(f"Error closing MCP server {server_id}: {e}")
        elif stack:
            try:
                await stack.aclose()
            except Exception as e:
                logger.warning(f"Error closing MCP server {server_id}: {e}")

        logger.info(f"MCP server disconnected: {server_id}")

    def _forget_connection(self, server_id: str) -> None:
        self._sessions.pop(server_id, None)
        self._sign_in_problems.pop(server_id, None)
        self._resource_connections.pop(server_id, None)
        self._tools.pop(server_id, None)
        self._connections.pop(server_id, None)
        self._generation += 1

    async def hold_owned_connection(self, server_id: str):
        """Keep a built-in connection owner alive until it is disconnected.

        The caller must be the task that entered the transport's
        ``AsyncExitStack``. On shutdown this task closes the stack in its
        ``finally`` block, satisfying AnyIO's cancel-scope ownership rule.
        """
        event, task, stack = asyncio.Event(), asyncio.current_task(), self._stacks.get(server_id)
        session = self._sessions.get(server_id)
        replaced = self._owner_shutdown_events.get(server_id)
        if replaced is not None:  # two connections overlapped, and this is the later one
            replaced.set()
        self._owner_shutdown_events[server_id] = event
        self._owner_tasks[server_id] = task
        try:
            await event.wait()
        finally:
            # Only its own: a later connection may have replaced it.
            if self._owner_tasks.get(server_id) is task:
                self._owner_shutdown_events.pop(server_id, None)
                self._owner_tasks.pop(server_id, None)
            if self._stacks.get(server_id) is stack:
                self._stacks.pop(server_id, None)
            if session is not None and self._sessions.get(server_id) is session:  # cancelled
                self._forget_connection(server_id)
            if stack:
                await stack.aclose()

    async def disconnect_all(self):
        """Disconnect from all MCP servers."""
        ids = list({**self._sessions, **self._resource_endpoints})  # also those that are connecting
        for sid in ids:
            await self.disconnect_server(sid)


    async def connect_all_enabled(self):
        if os.getenv("ODYSSEUS_LOCAL_MCP_READ_TOOLS") or os.getenv("ODYSSEUS_LOCAL_MCP_WRITE_TOOLS"):
            logger.warning("ODYSSEUS_LOCAL_MCP_READ_TOOLS and ODYSSEUS_LOCAL_MCP_WRITE_TOOLS grant nothing any more. "
                           "See \"MCP tool calls\" in docs/theseus/CONFIGURATION.md")
        db = SessionLocal()
        try:
            servers = db.query(McpServer).filter(McpServer.is_enabled == True).all()

            tasks = [
                asyncio.create_task(self._connect_with_timeout(srv))
                for srv in servers
            ]

            await asyncio.gather(*tasks)
        finally:
            db.close()


    async def _connect_with_timeout(self, srv):
        args = json.loads(srv.args) if srv.args else []
        env = json.loads(srv.env) if srv.env else {}

        try:
            await asyncio.wait_for(
                self.connect_server(
                    server_id=srv.id,
                    name=srv.name,
                    transport=srv.transport,
                    command=srv.command,
                    args=args,
                    env=env,
                    url=srv.url,
                ),
                timeout=_STARTUP_CONNECT_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning("Timed out connecting to %s", srv.name)
            if srv.id not in self._resource_endpoints or self._connections.get(srv.id, {}).get("status") == "connected":
                return  # a person switched it off or connected it meanwhile
            self._connections[srv.id] = {
                "status": "timeout",
                "error": f"Timed out after 20 seconds",
                "name": srv.name,
            }

    def _load_server_dispatch_policy(self, server_id: str) -> tuple[bool, Set[str]]:
        """Return (server_enabled, disabled_tool_names) for one MCP server from DB.

        Raises on database query failure or malformed disabled_tools JSON so
        callers fail closed rather than silently re-enabling disabled tools.
        """
        db = SessionLocal()
        try:
            srv = None
            db_get = getattr(db, "get", None)
            if callable(db_get):
                srv = db_get(McpServer, server_id)
            else:
                srv = db.query(McpServer).filter(McpServer.id == server_id).first()
            if srv is None:
                return True, set()
            if getattr(srv, "is_enabled", True) is False:
                return False, set()
            raw = getattr(srv, "disabled_tools", None)
            if not raw:
                return True, set()
            names = json.loads(raw)
            if not isinstance(names, list):
                raise ValueError("disabled_tools must be a JSON list")
            return True, {name for name in names if isinstance(name, str) and name}
        finally:
            db.close()

    def _disabled_tool_names_for_server(self, server_id: str) -> Set[str]:
        """Return the current DB-backed disabled tool names for one MCP server."""
        _enabled, disabled = self._load_server_dispatch_policy(server_id)
        return disabled

    def _dispatch_block_reason(self, server_id: str, tool_name: str, qualified_name: str) -> Optional[str]:
        """Return an error reason if dispatch must be blocked, else None (fail closed on DB errors)."""
        try:
            server_enabled, disabled = self._load_server_dispatch_policy(server_id)
        except Exception as e:
            logger.warning("Failed to verify MCP dispatch policy for server %s: %s", server_id, e)
            return f"MCP tool dispatch blocked because policy could not be verified: {qualified_name}"
        if not server_enabled:
            return f"MCP server is disabled: {server_id}"
        if tool_name in disabled or qualified_name in disabled:
            return f"MCP tool is disabled: {qualified_name}"
        return None

    def _tool_is_disabled_at_dispatch(self, server_id: str, tool_name: str) -> bool:
        qualified = f"mcp__{server_id}__{tool_name}"
        return self._dispatch_block_reason(server_id, tool_name, qualified) is not None

    def _on_server_message(self, server_id: str):
        """Follows a server that announces another tool list. Until the new one
        is read, its tools count as unknown (:meth:`tool_on`)."""
        async def handle(message: Any) -> None:
            from mcp.types import ServerNotification, ToolListChangedNotification

            if not isinstance(message, ServerNotification) or not isinstance(
                    message.root, ToolListChangedNotification):
                return
            self._unread_tool_lists[server_id] = object()
            if self._sessions.get(server_id) is not None:  # otherwise registering the session reads it
                self._start_reading_tool_list(server_id)
        return handle

    def _start_reading_tool_list(self, server_id: str) -> None:
        # In a task: the session delivers no answer while it handles a message.
        task = asyncio.create_task(self._read_tool_list(server_id), context=contextvars.Context())
        self._tool_list_reads.add(task)
        task.add_done_callback(self._tool_list_reads.discard)

    async def _read_tool_list(self, server_id: str) -> None:
        announced = self._unread_tool_lists.get(server_id)
        session = self._sessions.get(server_id)
        if session is None:
            return

        def is_current() -> bool:  # another announcement or connection has its own reader
            return (self._sessions.get(server_id) is session
                    and self._unread_tool_lists.get(server_id) is announced)

        for pause in (*_TOOL_LIST_RETRY_SECONDS, None):
            try:
                listed = await asyncio.wait_for(session.list_tools(), _STARTUP_CONNECT_TIMEOUT_SECONDS)
                break
            except Exception as e:
                logger.warning("The changed tool list of MCP server %s could not be read: %s", server_id, e)
                if pause is None:
                    return
                await asyncio.sleep(pause)
                if not is_current():
                    return
        if is_current():
            self._tools[server_id] = _tool_rows(listed.tools)
            self._connections[server_id]["tool_count"] = len(self._tools[server_id])
            self._unread_tool_lists.pop(server_id, None)
            self._generation += 1
            self._end_outdated_permissions(server_id)

    def _end_outdated_permissions(self, server_id: str) -> None:
        if not self.is_builtin(server_id):
            from src.tool_permissions import end_outdated
            end_outdated(server_id, self)

    def _register_resource_connection(self, server_id, session):
        from uuid import uuid4
        endpoint = _connecting_endpoint.get() or self._resource_endpoints.get(server_id)
        if endpoint:
            self._resource_connections[server_id] = (endpoint, uuid4().hex, session,
                                                     self._resource_owners.get(server_id, ""))
        if server_id in self._unread_tool_lists:
            self._start_reading_tool_list(server_id)

    def resource_identity(self, qualified_name):
        from src.agent_runtime.resources import ExternalResource
        parts = qualified_name.split("__", 2)
        if len(parts) != 3 or parts[0] != "mcp" or not parts[1] or not parts[2]:
            return None
        _, server, tool = parts
        if any(c in tool for c in "\0\n\r"):  # refused by ExternalResource
            return None
        # The builtin memory producer uses a fixed owner, not model arguments.
        # The builtin RAG producer has no owner contract; its legacy global
        # store cannot acquire private read scope through discovery.
        if server == "rag" or (server == "memory" and not self._resource_owners.get(server)):
            return None
        record = self._resource_connections.get(server)
        if (not record or self._sessions.get(server) is not record[2]
                or self._resource_endpoints.get(server) != record[0]
                or self._resource_owners.get(server, "") != record[3]
                or not any(row.get("name") == tool for row in self._tools.get(server, []))):
            return None
        return ExternalResource("mcp", record[0][0], server, qualified_name, record[1],
                                owner=record[3])

    def connection_with(self, qualified_name: str, configuration: str):
        """The tool on its current connection, if that connection was made with
        this :func:`server_configuration`. Otherwise None."""
        resource = self.resource_identity(qualified_name)
        if resource is None or self._resource_connections[resource.server_id][0][1] != configuration:
            return None
        return resource

    def tool_on(self, qualified_name: str, configuration: str) -> Optional[Dict]:
        """What the server says about the tool now, or None when it is not
        connected with this :func:`server_configuration` or has announced
        changes that are not read yet."""
        resource = self.connection_with(qualified_name, configuration)
        if resource is None or resource.server_id in self._unread_tool_lists:
            return None
        name = qualified_name.split("__", 2)[2]
        return next(row for row in self._tools[resource.server_id] if row.get("name") == name)

    async def call_tool(self, qualified_name: str, arguments: Dict, *, expected=None, call=None) -> Dict:
        """Call an MCP tool by its qualified name (mcp__{server_id}__{tool_name}).

        With ``expected``, a :meth:`resource_identity`, the call is made on that
        very connection or not at all. A tool of an external server is called
        only with ``call``, a :class:`src.tool_permissions.ExternalCall`, and
        only while its permission still holds.
        Returns a result dict compatible with agent_tools format.
        """
        # Only calls of tools that a server lists are noted, not names made up by a model.
        if call is None or self.resource_identity(qualified_name) is None:
            return await self._call_once(qualified_name, arguments, expected, call)
        from src.tool_permissions import note_call
        try:
            result = await self._call_once(qualified_name, arguments, expected, call)
        except asyncio.CancelledError:
            # Not here: a locked database would hold up everything else.
            asyncio.get_running_loop().run_in_executor(None, note_call, call, qualified_name, None)
            raise
        await asyncio.to_thread(note_call, call, qualified_name, result)
        return result

    async def _call_once(self, qualified_name: str, arguments: Dict, expected, call) -> Dict:
        parts = qualified_name.split("__", 2)
        if len(parts) != 3 or parts[0] != "mcp":
            return {"error": f"Invalid MCP tool name: {qualified_name}", "exit_code": 1}

        server_id = parts[1]
        tool_name = parts[2]

        block_reason = self._dispatch_block_reason(server_id, tool_name, qualified_name)
        if block_reason is not None:
            logger.info("Blocked MCP tool dispatch (%s): %s", block_reason, qualified_name)
            return {"error": block_reason, "exit_code": 1}

        session = self._sessions.get(server_id)
        if not session:
            return {"error": f"MCP server not connected: {server_id}", "exit_code": 1}

        from src.agent_runtime.remote_resources import active_backend_operation
        bound_backend = active_backend_operation()

        def refused() -> Optional[Dict]:
            """The last check. ``_do_call`` makes it right before it sends."""
            current = self.resource_identity(qualified_name)
            if (self._sessions.get(server_id) is not session
                    or (bound_backend is not None and current != bound_backend.resource)
                    or (expected is not None and current != expected)):
                return {"error": "MCP resource binding changed", "exit_code": 1,
                        "failure_kind": "resource_identity_denied"}
            if not self.is_builtin(server_id):
                from src.tool_permissions import refusal
                reason = refusal(call, qualified_name, arguments, self)
                if reason:
                    logger.info("Did not call the external tool %s: %s", qualified_name, reason)
                    return {"error": reason, "exit_code": 1, "blocked": True,
                            "failure_kind": "tool_permission_denied"}
            return None

        ui_uri = self._tool_ui_resource_uri(server_id, tool_name)
        general_limit = mcp_call_timeout()
        try:
            if server_id == BROWSER_MCP_SERVER_ID:
                # The shared Playwright browser must not hold a turn forever.
                # The call is abandoned, not retried: page state is unknown.
                limit = browser_mcp_call_timeout()
                if general_limit is not None:
                    limit = min(limit, general_limit)
                try:
                    return await asyncio.wait_for(
                        self._do_call(session, tool_name, arguments, ui_uri, refused), timeout=limit
                    )
                except asyncio.TimeoutError:
                    logger.warning("Browser MCP call %s timed out after %ss", tool_name, limit)
                    return {
                        "error": (
                            f"Browser call {tool_name} timed out after {limit:g}s and was "
                            "not retried. The current page state is unknown; navigate "
                            "again before relying on any observation."
                        ),
                        "exit_code": 1,
                    }
            if general_limit is None:
                result = await self._do_call(session, tool_name, arguments, ui_uri, refused)
            else:
                try:
                    result = await asyncio.wait_for(
                        self._do_call(session, tool_name, arguments, ui_uri, refused), timeout=general_limit
                    )
                except asyncio.TimeoutError:
                    # Abandoned, never repeated: the server may have acted.
                    logger.warning("MCP call %s timed out after %ss", qualified_name, general_limit)
                    return {
                        "error": _not_repeated_error(
                            qualified_name, f"timed out after {general_limit:g}s."
                        ),
                        "exit_code": 1,
                    }
        except Exception as e:
            # A builtin server whose subprocess died is restarted so the next
            # call works, but this call is never repeated automatically: the
            # request may already have reached the server and performed a
            # write. "Not yet sent" cannot be told apart reliably: mcp 1.x
            # surfaces a closed write stream as an anyio error, mcp 2.x maps a
            # failed send and a lost in-flight request to the same
            # CONNECTION_CLOSED error, and other failures carry no such hint.
            if bound_backend is None and self.is_builtin(server_id):
                logger.warning(f"MCP call failed for {qualified_name}, restarting server (call not repeated): {e}")
                reconnected = await self._reconnect_builtin(server_id)
                if reconnected and self._sessions.get(server_id):
                    return {
                        "error": _not_repeated_error(
                            qualified_name,
                            f"failed ({e}). The {server_id} server was restarted.",
                        ),
                        "exit_code": 1,
                    }
                logger.error(f"MCP reconnect failed for {server_id}")
                return {
                    "error": _not_repeated_error(
                        qualified_name,
                        f"failed ({e}) and the {server_id} server could not be restarted.",
                    ),
                    "exit_code": 1,
                }
            logger.error(f"MCP tool call failed: {qualified_name}: {e}")
            if str(e) == _SDK_ENDED_CALL:
                if server_id in self._rights_needed:
                    self._rights_needed_by[server_id] = (tool_name, arguments)
                return {"error": self._sign_in_problems.get(server_id) or str(e), "exit_code": 1}
            return {"error": str(e), "exit_code": 1}

        if self._rights_needed_by.get(server_id) == (tool_name, arguments) and "error" not in result:
            # The sign-in is enough after all.
            self._rights_needed.pop(server_id, None)
            del self._rights_needed_by[server_id]
        if self._sign_in_problems and self._sessions.get(server_id) is session and "error" not in result:
            # The server accepts the sign-in after all.
            if self._sign_in_problems.pop(server_id, None):
                connection = {**self._connections[server_id], "status": "connected"}
                connection.pop("error", None)
                self._connections[server_id] = connection
        return result

    def _tool_ui_resource_uri(self, server_id: str, tool_name: str) -> Optional[str]:
        for row in self._tools.get(server_id, []):
            if isinstance(row, dict) and row.get("name") == tool_name:
                return row.get("ui_resource_uri")
        return None

    async def _do_call(self, session, tool_name: str, arguments: Dict,
                       ui_uri: Optional[str] = None, refused: Callable[[], Optional[Dict]] = lambda: None) -> Dict:
        """Execute a single MCP tool call and return the normalised result dict.

        See ``src/mcp_result.py``: text for the model, plus structured content,
        resource metadata, root ``_meta`` and the MCP Apps view reference.
        """
        refusal = refused()
        if refusal is not None:
            return refusal
        result = await session.call_tool(tool_name, arguments)
        return normalize_call_result(result, tool_ui_uri=ui_uri)

    async def _reconnect_builtin(self, server_id: str) -> bool:
        """Tear down and reconnect a crashed builtin MCP server."""
        from src.builtin_mcp import builtin_connect_arguments

        arguments = builtin_connect_arguments(server_id)
        if arguments is None:
            return False

        # Clean up old connection
        await self.disconnect_server(server_id)

        name = arguments["name"]
        try:
            ok = await self.connect_server(**arguments)
            if ok:
                logger.info(f"Reconnected builtin MCP server: {name}")
            return ok
        except Exception as e:
            logger.error(f"Failed to reconnect builtin MCP server {name}: {e}")
            return False

    def get_all_openai_schemas(self, disabled_map: Optional[Dict[str, set]] = None) -> List[Dict]:
        """Return all MCP tools in OpenAI function-calling format.

        Tool names are namespaced as mcp__{server_id}__{tool_name}.
        disabled_map: optional {server_id: set_of_disabled_tool_names} to filter out.
        """
        schemas = []
        for server_id, tools in self._tools.items():
            # Skip builtin Python servers — they use the code-block tool format
            # But include NPX-based builtins (like browser) which need function calling
            # Builtin email tools participate in the native Qwen contract.
            # They were historically omitted with the other Python-backed
            # tools because legacy models used text wrappers, but omitting
            # their schemas makes qualified email calls impossible to select.
            if self.is_builtin(server_id) and server_id not in {"builtin_browser", "email"}:
                continue
            conn = self._connections.get(server_id, {})
            server_name = conn.get("name", server_id)
            disabled = (disabled_map or {}).get(server_id, set())

            identity = conn.get("identity", "")
            label = f"{server_name} ({identity})" if identity else server_name

            for tool in tools:
                if tool["name"] in disabled:
                    continue
                qualified = f"mcp__{server_id}__{tool['name']}"
                schema = {
                    "type": "function",
                    "function": {
                        "name": qualified,
                        "description": f"[MCP:{label}] {tool['description']}",
                        "parameters": tool.get("input_schema", {"type": "object", "properties": {}}),
                    },
                }
                schemas.append(schema)

        return schemas

    def get_all_tools(self, disabled_map: Optional[Dict[str, set]] = None) -> List[Dict]:
        """Return a flat list of all discovered tools with server info."""
        result = []
        for server_id, tools in self._tools.items():
            conn = self._connections.get(server_id, {})
            disabled = (disabled_map or {}).get(server_id, set())
            for tool in tools:
                result.append({
                    "server_id": server_id,
                    "server_name": conn.get("name", server_id),
                    "name": tool["name"],
                    "qualified_name": f"mcp__{server_id}__{tool['name']}",
                    "description": tool.get("description", ""),
                    "input_schema": tool.get("input_schema") or {},
                    "is_disabled": tool["name"] in disabled,
                })
        return result

    def plan_mode_blocked_mcp(self) -> Tuple[Dict[str, Set[str]], Set[str]]:
        """Plan mode: block every MCP tool that isn't known to only read.

        A tool on an external server counts as such only when a person has said
        so (:func:`src.tool_permissions.effect_of`).

        Returns (disabled_map, qualified_names):
          - disabled_map: {server_id: {tool_name, ...}} to hide write tools from
            the prompt/schemas (merged into the existing mcp_disabled_map).
          - qualified_names: {"mcp__<server>__<tool>", ...} for runtime rejection
            in execute_tool_block (which matches the qualified name).
        """
        from src.tool_permissions import Effect, effects

        said = effects(self)
        disabled_map: Dict[str, Set[str]] = {}
        qualified: Set[str] = set()
        for server_id, tools in self._tools.items():
            for tool in tools:
                name = f"mcp__{server_id}__{tool['name']}"
                if not (mcp_tool_is_readonly(tool) if self.is_builtin(server_id) else said.get(name) is Effect.READ):
                    disabled_map.setdefault(server_id, set()).add(tool["name"])
                    qualified.add(name)
        return disabled_map, qualified

    @staticmethod
    def is_builtin(server_id: str) -> bool:
        """Check if a server is a built-in (auto-registered) server."""
        if not isinstance(server_id, str):
            return False
        return server_id.startswith("builtin_") or server_id in {
            "image_gen",
            "memory",
            "rag",
            "email",
        }

    def get_server_status(self, server_id: str) -> Dict:
        """Get connection status for a server."""
        return self._connections.get(server_id, {"status": "disconnected"})

    def get_all_statuses(self) -> Dict[str, Dict]:
        """Get connection statuses for all servers."""
        return dict(self._connections)

    _cached_prompt_desc = None
    _cached_prompt_desc_key = None

    def get_tool_descriptions_for_prompt(
        self,
        disabled_map: Optional[Dict[str, set]] = None,
        allowed_names: Optional[set[str]] = None,
    ) -> str:
        """Generate MCP descriptions, optionally limited to selected tools.

        The native schema path already supports per-turn tool selection. Keep
        this untrusted prose catalog in the same contract; otherwise a model
        can see and emit a tool that was deliberately removed from its schema.
        ``allowed_names`` accepts either qualified MCP names or server-local
        names for callers that still use legacy tool selection.
        """
        cache_key = (
            frozenset((k, frozenset(v)) for k, v in (disabled_map or {}).items()),
            len(self._tools),
            self._generation,
            frozenset(allowed_names) if allowed_names is not None else None,
        )
        if self._cached_prompt_desc is not None and self._cached_prompt_desc_key == cache_key:
            return self._cached_prompt_desc
        tools = self.get_all_tools(disabled_map)
        if not tools:
            return ""

        lines = ["\n\nYou also have access to external MCP tool servers. These tools are called via native function calling:"]
        by_server = {}
        for t in tools:
            # Skip builtin Python servers that are already in the agent prompt.
            # Email is an exception: it also participates in native MCP schemas,
            # so the prose catalog must expose the same surface.
            if self.is_builtin(t["server_id"]) and t["server_id"] not in {"builtin_browser", "email"}:
                continue
            if t.get("is_disabled"):
                continue
            sn = t["server_name"]
            if sn not in by_server:
                by_server[sn] = []
            by_server[sn].append(t)

        if not by_server:
            return ""

        for server_name, server_tools in by_server.items():
            # Include identity (e.g. email address) if available
            sid = server_tools[0]["server_id"] if server_tools else ""
            identity = self._connections.get(sid, {}).get("identity", "")
            label = f"{server_name} ({identity})" if identity else server_name
            lines.append(f"\n**{label}:**")
            for t in server_tools:
                qualified = f"mcp__{t['server_id']}__{t['name']}"
                if allowed_names is not None and not (
                    t["name"] in allowed_names or qualified in allowed_names
                ):
                    continue
                # Truncate long descriptions
                desc = t['description'][:120] + '...' if len(t['description']) > 120 else t['description']
                # Include the tool's declared inputs so the model calls it with
                # real argument names instead of guessing from the description
                # alone (issue #2509).
                args_hint = _format_mcp_params(t.get("input_schema"))
                lines.append(f"  - {t['qualified_name']}: {desc}{args_hint}")

        result = "\n".join(lines)
        self._cached_prompt_desc = result
        self._cached_prompt_desc_key = cache_key
        return result
