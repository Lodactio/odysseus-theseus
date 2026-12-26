"""The portable Windows app must contain every module the app loads.

PyInstaller follows import statements. A module loaded by a name it cannot
read is left out without an error, and the feature fails only in the packaged
app. That is how calendar reminders and the built-in Email tools went missing.
tests/check_portable_app.py checks the real build.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ("app.py", "launcher.py", "companion", "core", "mcp_servers", "routes", "services", "src")
LOADERS = {"__import__", "import_module"}

# The loads by name that need nothing more packed. A literal name is no better
# than a computed one: PyInstaller packs neither.
ALLOWED = {
    # Cookbook asks whether a separately installed package is there.
    ("routes/shell_routes.py", "importlib.import_module(name)"),
    # Shortcuts such as `services.DocsService`; the app imports the
    # submodules directly.
    ("services/__init__.py", "import_module(f'{__name__}.{module_name}')"),
    # Both modules are also imported by statement elsewhere.
    ("src/tool_execution.py", "__import__('src.agent_tools', fromlist=['TOOL_HANDLERS'])"),
    ("src/youtube_handler.py", "importlib.import_module('services.youtube.youtube_handler')"),
}


def _loads_by_name(source: str) -> list[str]:
    """Every call that loads a module by name, and every renamed loader."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in LOADERS:
                found.append(ast.unparse(node))
        elif isinstance(node, ast.ImportFrom):
            if any(alias.name in LOADERS and alias.asname for alias in node.names):
                found.append(ast.unparse(node))
    return found


def _shipped_files():
    for entry in SHIPPED:
        path = ROOT / entry
        yield from [path] if path.is_file() else sorted(path.rglob("*.py"))


def test_shipped_code_loads_no_module_by_name():
    found = set()
    for path in _shipped_files():
        # source-read: what PyInstaller can follow is a property of the source
        source = path.read_text(encoding="utf-8-sig")
        found |= {(path.relative_to(ROOT).as_posix(), load) for load in _loads_by_name(source)}
    assert found == ALLOWED, (
        "PyInstaller leaves out modules that are loaded by name. "
        "Use an import statement inside a function instead."
    )


def test_the_check_sees_every_kind_of_load():
    assert _loads_by_name("for m in names:\n    __import__(m)") == ["__import__(m)"]
    assert _loads_by_name("importlib.import_module(module).server") == ["importlib.import_module(module)"]
    assert _loads_by_name("importlib.import_module('src.fixed')") == ["importlib.import_module('src.fixed')"]
    assert _loads_by_name("from importlib import import_module as load")
    assert _loads_by_name("import src.fixed\nfrom src import fixed") == []


def test_the_reminder_providers_and_the_email_tools_load():
    from src import builtin_mcp
    from src.reminders import scheduler

    assert {p.source for p in scheduler.providers()} >= {"calendar", "email"}
    assert builtin_mcp.builtin_connect_arguments("email")["in_process_server"].name == "email"
