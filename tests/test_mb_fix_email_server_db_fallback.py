"""B7: the SCHEDULED_EMAILS_DB import fallback must not read DATA_DIR before it is assigned."""
import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "mcp_servers" / "email_server.py"


def _names_loaded(node):
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}


def test_fallback_runs_after_data_dir_assignment():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    assigned = set()
    found = False
    for stmt in tree.body:
        if isinstance(stmt, ast.Try) and any(
            isinstance(s, ast.ImportFrom) and any(a.name == "SCHEDULED_EMAILS_DB" for a in s.names)
            for s in stmt.body
        ):
            found = True
            for handler in stmt.handlers:
                for s in handler.body:
                    if "DATA_DIR" in _names_loaded(s):
                        assert "DATA_DIR" in assigned, "fallback reads DATA_DIR before it is assigned"
            break
        for target in getattr(stmt, "targets", []):
            if isinstance(target, ast.Name):
                assigned.add(target.id)
    assert found


def test_fallback_value_when_constant_missing(monkeypatch):
    # Execute just the module prologue with a src.constants that lacks the name.
    import types
    import sys

    fake = types.ModuleType("src.constants")
    fake.DATA_DIR = "/tmp/mb-fake-data"
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    prologue = []
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "src.constants" and any(
            a.name == "DATA_DIR" for a in stmt.names
        ):
            prologue.append(ast.ImportFrom(module="src.constants", names=[ast.alias("DATA_DIR", "_DATA_DIR")], level=0))
            continue
        if prologue:
            prologue.append(stmt)
            if isinstance(stmt, ast.Try):
                break
    assert prologue
    monkeypatch.setitem(sys.modules, "src.constants", fake)
    module = ast.Module(body=prologue, type_ignores=[])
    ast.fix_missing_locations(module)
    ns = {"Path": Path}
    exec(compile(module, str(SOURCE), "exec"), ns)
    assert ns["SCHEDULED_EMAILS_DB"] == "/tmp/mb-fake-data/scheduled_emails.db"
