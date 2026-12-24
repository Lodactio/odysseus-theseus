"""
memory_server.py

MCP server exposing memory management (list, add, edit, delete, search).
Uses the same store as the app, src/memory.py. The app's search index follows it.
"""

import asyncio
import os
import sys
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.information.access import Origin
from src.memory import MemoryOwnerUnknown, MemoryStoreUnreadable

server = Server("memory")

# Late-initialized managers (set during first tool call)
_memory_manager = None
_initialized = False

_OWNER_ENV_KEYS = ("ODYSSEUS_MCP_MEMORY_OWNER", "ODYSSEUS_MEMORY_OWNER")
_OWNER_SCOPE_ERROR = (
    "Error: Memory MCP owner is not configured for an owner-scoped memory store. "
    "Set ODYSSEUS_MCP_MEMORY_OWNER for this server or use the owner-aware native memory tool."
)
_UNREADABLE_STORE_ERROR = (
    "Error: The memory store is not available, and nothing was changed."
)


# Search action: relevance gate and result cap (the cap also applies to the substring fallback)
_MEMORY_SEARCH_THRESHOLD = 0.05
_MEMORY_SEARCH_MAX_RESULTS = 20
_LIST_TEXT_PREVIEW_CHARS = 150


def _configured_owner() -> str | None:
    for key in _OWNER_ENV_KEYS:
        owner = os.environ.get(key, "").strip()
        if owner:
            return owner
    return None


def _load() -> tuple[str | None, list[dict], str | None]:
    """The configured owner, the memories it may see, and an error to report."""
    owner = _configured_owner()
    scope = _memory_manager.scope(owner)
    if scope.nothing:
        return owner, [], f"Error: {scope.refused}" if scope.refused else _OWNER_SCOPE_ERROR
    try:
        return owner, _memory_manager.load(owner), None
    except MemoryStoreUnreadable as e:
        return owner, [], f"{_UNREADABLE_STORE_ERROR} ({e})"


def _find(memories: list[dict], prefix: str) -> tuple[dict | None, str | None]:
    found = [m for m in memories if m["id"].startswith(prefix)]
    if not found:
        return None, f"Error: Memory '{prefix}' not found"
    if len(found) > 1:
        return None, f"Error: More than one memory ID starts with '{prefix}'"
    return found[0], None


def _text_result(text: str) -> list[TextContent]:
    return [TextContent(type="text", text=text)]


def _ensure_init():
    """Lazy-init memory managers on first use."""
    global _memory_manager, _initialized
    if _initialized:
        return
    _initialized = True

    from src.memory import MemoryManager
    _memory_manager = MemoryManager()


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="manage_memory",
            description="Manage the user's memory system: list, add, edit, delete, or search memories.",
            inputSchema={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "add", "edit", "delete", "search"],
                        "description": "The action to perform",
                    },
                    "text": {"type": "string", "description": "Memory text (add/edit) or search query (search)"},
                    "memory_id": {"type": "string", "description": "Memory ID (edit/delete)"},
                    "category": {
                        "type": "string",
                        "enum": ["fact", "event", "contact", "preference"],
                        "description": "Memory category (add/list filter)",
                    },
                },
                "required": ["action"],
            },
        )
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    if name != "manage_memory":
        return _text_result(f"Unknown tool: {name}")

    _ensure_init()
    if not _memory_manager:
        return _text_result("Error: Memory manager not available")

    action = arguments.get("action", "")

    if action == "list":
        category_filter = arguments.get("category", "")
        _owner, memories, scope_error = _load()
        if scope_error:
            return _text_result(scope_error)
        if category_filter:
            memories = [m for m in memories if m.get("category", "").lower() == category_filter.lower()]
        if not memories:
            msg = "No memories found"
            if category_filter:
                msg += f" in category '{category_filter}'"
            return _text_result(msg + ".")

        lines = [f"Found {len(memories)} memory entries:\n"]
        for m in memories:
            cat = m.get("category", "fact")
            mid = m.get("id", "?")[:8]
            text = m.get("text", "")
            if len(text) > _LIST_TEXT_PREVIEW_CHARS:
                text = text[:_LIST_TEXT_PREVIEW_CHARS] + "..."
            lines.append(f"- [{cat}] `{mid}` — {text}")
        return _text_result("\n".join(lines))

    elif action == "add":
        text = arguments.get("text", "")
        category = arguments.get("category", "fact")
        if not text:
            return _text_result("Error: Memory text cannot be empty")
        owner, _memories, scope_error = _load()
        if scope_error:
            return _text_result(scope_error)
        try:
            entry = _memory_manager.add(text, owner=owner, source="ai_agent", category=category)
        except (MemoryStoreUnreadable, MemoryOwnerUnknown, ValueError) as e:
            return _text_result(f"Error: Nothing was saved. {e}")
        return _text_result(f"Memory added: [{category}] {text} (id: {entry['id'][:8]})")

    elif action == "edit":
        memory_id = arguments.get("memory_id", "")
        new_text = arguments.get("text", "")
        if not memory_id or not new_text:
            return _text_result("Error: edit needs memory_id and text")
        owner, memories, scope_error = _load()
        if scope_error:
            return _text_result(scope_error)
        target, error = _find(memories, memory_id)
        if error:
            return _text_result(error)
        try:
            _memory_manager.edit(target["id"], owner=owner, text=new_text, origin=Origin.MODEL)
        except (MemoryStoreUnreadable, ValueError) as e:
            return _text_result(f"Error: Nothing was changed. {e}")
        return _text_result(f"Memory updated: {new_text}")

    elif action == "delete":
        memory_id = arguments.get("memory_id", "")
        if not memory_id:
            return _text_result("Error: delete needs memory_id")
        owner, memories, scope_error = _load()
        if scope_error:
            return _text_result(scope_error)
        target, error = _find(memories, memory_id)
        if error:
            return _text_result(error)
        try:
            _memory_manager.delete(target["id"], owner=owner)
        except (MemoryStoreUnreadable, OSError, RuntimeError) as e:
            return _text_result(f"Error: Nothing was deleted. {e}")
        deleted_text = target["text"]
        cat = f"[{target['category']}] "
        snippet = deleted_text if len(deleted_text) <= 120 else deleted_text[:117] + "..."
        return _text_result(f"Memory deleted: {cat}{snippet} (id: {memory_id})")

    elif action == "search":
        query = arguments.get("text", "")
        if not query:
            return _text_result("Error: search needs text (query)")
        _owner, memories, scope_error = _load()
        if scope_error:
            return _text_result(scope_error)
        if hasattr(_memory_manager, 'get_relevant_memories'):
            results = _memory_manager.get_relevant_memories(query, memories, threshold=_MEMORY_SEARCH_THRESHOLD, max_items=_MEMORY_SEARCH_MAX_RESULTS)
        else:
            query_lower = query.lower()
            results = [m for m in memories if query_lower in m.get("text", "").lower()][:_MEMORY_SEARCH_MAX_RESULTS]
        if not results:
            return _text_result(f"No memories found matching '{query}'.")
        lines = [f"Found {len(results)} matching memories:\n"]
        for m in results:
            cat = m.get("category", "fact")
            mid = m.get("id", "?")[:8]
            text = m.get("text", "")
            lines.append(f"- [{cat}] `{mid}` — {text}")
        return _text_result("\n".join(lines))

    else:
        return _text_result(f"Error: Unknown action '{action}'. Use: list, add, edit, delete, search")


async def run():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(run())
