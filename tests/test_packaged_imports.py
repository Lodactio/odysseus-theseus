"""The portable Windows app must contain every module the app loads.

PyInstaller follows import statements. A module loaded by a name it cannot
read is left out without an error, and the feature fails only in the packaged
app. That is how calendar reminders and the built-in Email tools went missing.
tests/check_portable_app.py checks the real build.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ("app.py", "launcher.py", "core", "mcp_servers", "routes", "services", "src")
LOADERS = {"__import__", "import_module"}

# Loads by a computed name that need nothing packed.
ALLOWED = {
    # Cookbook asks whether a separately installed package is there.
    "routes/shell_routes.py",
    # Shortcuts such as `services.DocsService`; the app imports the
    # submodules directly.
    "services/__init__.py",
}


def _computed_loads(source: str) -> list[int]:
    """Lines that load a module by anything but a literal name."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name in LOADERS and not (node.args and isinstance(node.args[0], ast.Constant)):
            lines.append(node.lineno)
    return lines


def _shipped_files():
    for entry in SHIPPED:
        path = ROOT / entry
        yield from [path] if path.is_file() else sorted(path.rglob("*.py"))


def test_no_module_is_loaded_by_a_computed_name():
    found = {}
    for path in _shipped_files():
        # source-read: what PyInstaller can follow is a property of the source
        lines = _computed_loads(path.read_text(encoding="utf-8-sig"))
        if lines:
            found[path.relative_to(ROOT).as_posix()] = lines
    assert set(found) == ALLOWED, (
        "PyInstaller leaves out modules loaded by a computed name. "
        f"Use an import statement inside a function instead: {found}"
    )


def test_the_check_sees_the_loads_that_went_missing():
    assert _computed_loads("for m in names:\n    __import__(m)") == [2]
    assert _computed_loads("importlib.import_module(module).server") == [1]
    assert _computed_loads("importlib.import_module('src.fixed')") == []


def test_the_reminder_providers_and_the_email_tools_load():
    from src import builtin_mcp
    from src.reminders import scheduler

    assert {p.source for p in scheduler.providers()} >= {"calendar", "email"}
    assert builtin_mcp.builtin_connect_arguments("email")["in_process_server"].name == "email"
