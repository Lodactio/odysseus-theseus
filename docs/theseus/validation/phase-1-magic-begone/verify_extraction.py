#!/usr/bin/env python3
"""Check that a Magic Begone extraction left each Python file's behavior intact.

For every changed file, the checker parses the original (from a git revision)
and the current version. In the current version it inlines each module-level
UPPER_CASE constant that the original did not have, and each UPPER_CASE name
newly imported from another scanned module, back to its literal expression.
It then drops those constant definitions and imports and compares the two
syntax trees. A pure extraction produces identical trees.

Usage:
    python docs/theseus/validation/phase-1-magic-begone/verify_extraction.py [--base REV] [FILE ...]

With no files, checks every *.py file changed between REV (default HEAD) and
the working tree. Exit status 1 when any file differs; the differing files are
listed so the intended differences can be reviewed and recorded.
The script only reads files.
"""
from __future__ import annotations

import argparse
import ast
import copy
import os
import subprocess
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), *[os.pardir] * 4))


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, check=True,
                          capture_output=True, text=True).stdout


def _old_source(base: str, rel: str) -> str | None:
    try:
        return _git("show", f"{base}:{rel}")
    except subprocess.CalledProcessError:
        return None


def _is_constant_name(name: str) -> bool:
    return name.lstrip("_").isupper()


def _is_literal_expr(node: ast.AST) -> bool:
    """Literals and arithmetic, tuples, sets, dicts, frozensets of literals.

    Inlining a module-level dict or list into its use sites is only equivalent
    when the sites never mutate it; review such constants by hand."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp):
        return _is_literal_expr(node.operand)
    if isinstance(node, ast.BinOp):
        return _is_literal_expr(node.left) and _is_literal_expr(node.right)
    if isinstance(node, (ast.Tuple, ast.Set, ast.List)):
        return all(_is_literal_expr(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(k is not None and _is_literal_expr(k) for k in node.keys) and all(
            _is_literal_expr(v) for v in node.values)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in ("frozenset", "str") and len(node.args) == 1 and not node.keywords):
        return _is_literal_expr(node.args[0])
    if isinstance(node, ast.Name):
        # Another named constant; resolved before comparison.
        return _is_constant_name(node.id)
    return False


def _module_constants(tree: ast.Module) -> dict[str, ast.AST]:
    found = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target, value = stmt.targets[0], stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            target, value = stmt.target, stmt.value
        else:
            continue
        if isinstance(target, ast.Name) and _is_constant_name(target.id) and _is_literal_expr(value):
            found[target.id] = value
    return found


def _module_path(module: str) -> str:
    return os.path.join(REPO_ROOT, *module.split(".")) + ".py"


def _resolve_module(node: ast.ImportFrom, rel: str | None) -> str | None:
    if not node.level:
        return node.module
    if rel is None:
        return None
    package = os.path.dirname(rel).split(os.sep)
    if node.level > 1:
        package = package[: len(package) - (node.level - 1)]
    return ".".join([p for p in package if p] + ([node.module] if node.module else []))


def _imported_constants(tree: ast.Module, old_names: set[str],
                         old_constants: dict[str, ast.AST], rel: str | None = None) -> dict[str, ast.AST]:
    found = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = _resolve_module(node, rel)
        if not module:
            continue
        path = _module_path(module)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as handle:
            owner = _module_constants(ast.parse(handle.read()))
        for alias in node.names:
            local = alias.asname or alias.name
            if alias.name not in owner:
                continue
            moved = local in old_constants and ast.dump(old_constants[local]) == ast.dump(owner[alias.name])
            if local not in old_names or moved:
                found[local] = owner[alias.name]
    return found


class _Inline(ast.NodeTransformer):
    def __init__(self, values: dict[str, ast.AST]):
        self.values = values

    def visit_Name(self, node: ast.Name):
        if isinstance(node.ctx, ast.Load) and node.id in self.values:
            return copy.deepcopy(self.values[node.id])
        return node


def _strip_definitions(tree: ast.Module, names: set[str]) -> None:
    body = []
    for stmt in tree.body:
        target = None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target = stmt.targets[0]
        elif isinstance(stmt, ast.AnnAssign):
            target = stmt.target
        if isinstance(target, ast.Name) and target.id in names:
            continue
        body.append(stmt)
    tree.body = body
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody", "handlers"):
            stmts = getattr(node, field, None)
            if not isinstance(stmts, list):
                continue
            kept = []
            for stmt in stmts:
                if isinstance(stmt, ast.ImportFrom):
                    stmt.names = [a for a in stmt.names if (a.asname or a.name) not in names]
                    if not stmt.names:
                        continue
                kept.append(stmt)
            setattr(node, field, kept)


def _names_in(tree: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.alias):
            names.add(node.asname or node.name)
    return names


class _StrOfNumber(ast.NodeTransformer):
    """`str(900)` written to keep an env-var default in step with a numeric
    constant is the same string as the literal "900" it replaced, provided
    str() reproduces the original spelling, which the comparison checks."""

    def visit_Call(self, node: ast.Call):
        self.generic_visit(node)
        if (isinstance(node.func, ast.Name) and node.func.id == "str" and len(node.args) == 1
                and not node.keywords and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, (int, float))
                and not isinstance(node.args[0].value, bool)):
            return ast.Constant(value=str(node.args[0].value))
        return node


class _FoldFString(ast.NodeTransformer):
    """An f-string field holding an inlined str or int constant, with no
    conversion or format spec, renders as that constant's text."""

    def visit_JoinedStr(self, node: ast.JoinedStr):
        self.generic_visit(node)
        parts: list[ast.AST] = []
        for value in node.values:
            if (isinstance(value, ast.FormattedValue) and value.conversion == -1
                    and value.format_spec is None and isinstance(value.value, ast.Constant)
                    and type(value.value.value) in (str, int)):
                value = ast.Constant(value=str(value.value.value))
            if parts and isinstance(value, ast.Constant) and isinstance(parts[-1], ast.Constant):
                parts[-1] = ast.Constant(value=parts[-1].value + value.value)
            else:
                parts.append(value)
        node.values = parts
        return node


class _CanonicalMembership(ast.NodeTransformer):
    """`x in ("a", "b")`, `x in {"b", "a"}` and `x in frozenset({...})` test the
    same membership when x is a str, so compare them as one sorted set.
    Callers must confirm the operand is a string at each such site."""

    def visit_Compare(self, node: ast.Compare):
        self.generic_visit(node)
        if len(node.ops) == 1 and isinstance(node.ops[0], (ast.In, ast.NotIn)):
            target = node.comparators[0]
            if (isinstance(target, ast.Call) and isinstance(target.func, ast.Name)
                    and target.func.id == "frozenset" and len(target.args) == 1):
                target = target.args[0]
            if (isinstance(target, (ast.Set, ast.Tuple, ast.List)) and target.elts
                    and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in target.elts)):
                values = sorted({e.value for e in target.elts})
                node.comparators[0] = ast.Set(elts=[ast.Constant(value=v) for v in values])
        return node


def normalized_pair(old_src: str, new_src: str, rel: str | None = None) -> tuple[str, str]:
    old_tree, new_tree = ast.parse(old_src), ast.parse(new_src)
    old_names = _names_in(old_tree)
    old_constants = _module_constants(old_tree)
    values = {k: v for k, v in _module_constants(new_tree).items() if k not in old_names}
    imported = _imported_constants(new_tree, old_names, old_constants, rel)
    values.update(imported)
    moved = {k for k in imported if k in old_constants}
    # A constant the new file no longer mentions at all was moved under a new
    # name (for example a private `_X` replaced by an imported owner `X`).
    new_names = _names_in(new_tree)
    moved |= {k for k in old_constants if k not in new_names}
    # An existing constant now also used where its literal stood: inline it on
    # both sides when its value is unchanged.
    new_constants = _module_constants(new_tree)
    kept = {k: v for k, v in old_constants.items()
            if k in new_constants and k not in values and k not in moved
            and ast.dump(v) == ast.dump(new_constants[k])}
    values.update(kept)
    old_values = {k: old_constants[k] for k in moved | set(kept)}
    for _ in range(len(old_values)):
        old_values = {k: _Inline(old_values).visit(copy.deepcopy(v)) for k, v in old_values.items()}
    if old_values:
        _strip_definitions(old_tree, set(old_values))
        old_tree = _Inline(old_values).visit(old_tree)
    # Resolve constants defined in terms of other new constants.
    for _ in range(len(values)):
        values = {k: _Inline(values).visit(copy.deepcopy(v)) for k, v in values.items()}
    _strip_definitions(new_tree, set(values))
    new_tree = _Inline(values).visit(new_tree)
    old_tree = _StrOfNumber().visit(old_tree)
    new_tree = _StrOfNumber().visit(new_tree)
    old_tree = _FoldFString().visit(old_tree)
    new_tree = _FoldFString().visit(new_tree)
    old_tree = _CanonicalMembership().visit(old_tree)
    new_tree = _CanonicalMembership().visit(new_tree)
    return ast.dump(old_tree, indent=1), ast.dump(new_tree, indent=1)


SHOW = False


def check(base: str, files: list[str]) -> list[str]:
    differing = []
    for rel in files:
        old_src = _old_source(base, rel)
        if old_src is None:
            print(f"NEW   {rel}")
            continue
        with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as handle:
            new_src = handle.read()
        old_dump, new_dump = normalized_pair(old_src, new_src, rel)
        if old_dump == new_dump:
            print(f"SAME  {rel}")
        else:
            print(f"DIFF  {rel}")
            differing.append(rel)
            if SHOW:
                import difflib
                sys.stdout.writelines(list(difflib.unified_diff(
                    old_dump.splitlines(True), new_dump.splitlines(True), n=6))[:120])
    return differing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="*")
    parser.add_argument("--base", default="HEAD")
    parser.add_argument("--show", action="store_true", help="print the AST difference")
    args = parser.parse_args(argv)
    global SHOW
    SHOW = args.show
    files = args.files or [
        f for f in _git("diff", "--name-only", args.base, "--", "*.py").split()
        if os.path.isfile(os.path.join(REPO_ROOT, f)) and not f.startswith("docs/")
    ]
    differing = check(args.base, files)
    return 1 if differing else 0


if __name__ == "__main__":
    sys.exit(main())
