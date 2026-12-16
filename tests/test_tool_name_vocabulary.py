"""Tool names compared in backend code must be real tool names.

Tool names are an implicit contract: the agent loop, tool execution and
routes compare raw strings such as ``"web_search"`` against the tool a model
called. A misspelled name never matches and fails silently. This test reads
every comparison whose other side is a tool-name expression and checks each
string against the registered vocabulary: the capability registry, the tool
schemas, and the tools the bundled MCP servers declare (bare and as
``mcp__<server>__<tool>``).

Names that are deliberately not registered tools (stale aliases a router may
still emit, protocol words) are listed in ``_ACCEPTED_NON_TOOL_NAMES`` with the
reason, so adding one is a reviewed decision.
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SOURCE_DIRS = ("app.py", "core", "routes", "services", "src", "mcp_servers")

# Expressions that hold a tool name in the code base.
_TOOL_NAME_OPERAND = re.compile(
    r"^(_?tool_name|_?tool|(\w+\.)?tool_type|_resolved_tool_event_name\(\w+\))$"
)

_ACCEPTED_NON_TOOL_NAMES = {
    # Stale compact-router aliases normalized onto real tools in agent_loop.
    "mark_email_state",
    "mcp__email__mark_email_state",
    "manage_email",
    "email",
    "mcp",
    "mcp__private_browser",
    "list_files",
    "search_files",
    "file_search",
    "find",
    "find_files",
    "list_dir",
    "list_contacts",
    "search_contacts",
    "read_contact",
    # Builtin browser MCP tools, registered at runtime rather than in schemas.
    "builtin_browser",
    "mcp__builtin_browser__browser_navigate",
    "mcp__builtin_browser__browser_navigate_back",
    # Research navigator actions (src/deep_research.py), not agent tools.
    "browser_open",
    "browser_read",
    "browser_snapshot",
    # Tool-call wire formats and XML/JSON markup words (tool_parsing, tool_execution).
    "function_call",
    "invoke",
    "parameter",
    "tool_call",
    "json",
    "xml",
    # Empty-name guard in tool_security.
    "",
}


def _known_tool_names() -> set[str]:
    capabilities = (ROOT / "src" / "tool_capabilities.py").read_text(encoding="utf-8")
    schemas = (ROOT / "src" / "tool_schemas.py").read_text(encoding="utf-8")
    names = set(re.findall(r'"name":\s*"([a-z_0-9]+)"', schemas))
    tree = ast.parse(capabilities)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_register"
            and node.args
            and isinstance(node.args[0], (ast.Set, ast.List, ast.Tuple))
        ):
            names.update(
                e.value for e in node.args[0].elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            )
    for server in (ROOT / "mcp_servers").glob("*_server.py"):
        prefix = server.name[: -len("_server.py")]
        for tool in re.findall(r'name="([a-z_0-9]+)"', server.read_text(encoding="utf-8")):
            names.add(tool)
            names.add(f"mcp__{prefix}__{tool}")
    return names


def _source_files():
    for entry in _SOURCE_DIRS:
        path = ROOT / entry
        if path.is_file():
            yield path
        else:
            yield from sorted(path.rglob("*.py"))


def _compared_tool_names():
    for path in _source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            operands = [node.left, *node.comparators]
            variables = [
                o for o in operands
                if not isinstance(o, (ast.Constant, ast.Tuple, ast.Set, ast.List))
            ]
            if len(variables) != 1 or not _TOOL_NAME_OPERAND.match(ast.unparse(variables[0])):
                continue
            for operand in operands:
                elements = [operand] if isinstance(operand, ast.Constant) else getattr(operand, "elts", [])
                for element in elements:
                    if isinstance(element, ast.Constant) and isinstance(element.value, str):
                        yield element.value, f"{path.relative_to(ROOT)}:{node.lineno}"


def test_registry_and_schema_vocabulary_is_found():
    known = _known_tool_names()
    assert {"web_search", "web_fetch", "private_browser", "read_file", "write_file"} <= known
    assert "mcp__email__send_email" in known


def test_compared_tool_names_are_registered_or_accepted():
    known = _known_tool_names() | _ACCEPTED_NON_TOOL_NAMES
    unknown = sorted({f"{name!r} at {where}" for name, where in _compared_tool_names() if name not in known})
    assert not unknown, (
        "Tool-name comparisons use names that no tool registers. Fix the typo, "
        "or add the name to _ACCEPTED_NON_TOOL_NAMES with the reason:\n" + "\n".join(unknown)
    )


def test_accepted_non_tool_names_are_still_used():
    used = {name for name, _ in _compared_tool_names()}
    stale = sorted(_ACCEPTED_NON_TOOL_NAMES - used)
    assert not stale, f"Remove these from _ACCEPTED_NON_TOOL_NAMES, nothing compares them any more: {stale}"
