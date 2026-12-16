#!/usr/bin/env python3
"""Heuristic literal inventory for Magic Begone (Theseus Phase 1).

Walks Python sources with ``ast`` and reports candidate magic numbers and
strings. The output is an inventory to review, not a defect count: each
category is a heuristic and every finding still needs a FIX / NAME /
CONTRACT / FINE verdict from a person or agent reading the code.

Usage:
    python docs/theseus/validation/phase-1-magic-begone/scan.py [--json OUT] [PATH ...]

With no paths, scans the default backend scope listed in DEFAULT_SCOPE.
The script only reads files; it never modifies sources.
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import os
import sys

DEFAULT_SCOPE = (
    "app.py",
    "launcher.py",
    "core",
    "routes",
    "services",
    "src",
    "companion",
    "integrations",
    "mcp_servers",
)
SKIP_DIRS = {"__pycache__", "node_modules", ".git", "vendor"}

# Values treated as inherent arithmetic rather than decisions.
TRIVIAL_NUMBERS = {0, 1, -1}
HTTP_STATUS_RANGE = range(100, 600)
UNIT_FACTORS = {60, 1000, 1024, 3600, 86400, 1024 * 1024, 1_000_000}
TUNING_NAME_HINTS = (
    "timeout", "limit", "max", "min", "retries", "retry", "delay", "interval",
    "ttl", "size", "chars", "tokens", "rounds", "window", "threshold",
    "temperature", "budget", "concurrency", "port", "depth", "top_k", "count",
)
MIN_STRING_LEN = 2
MAX_STRING_LEN = 60
CROSS_FILE_STRING_MIN_FILES = 5
TOP_N = 40


def iter_python_files(root: str, scope: list[str]):
    for entry in scope:
        path = os.path.join(root, entry)
        if os.path.isfile(path) and path.endswith(".py"):
            yield path
            continue
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in sorted(filenames):
                if name.endswith(".py"):
                    yield os.path.join(dirpath, name)


def _parent_map(tree: ast.AST) -> dict:
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _in_named_constant(node, parents) -> bool:
    """True when the literal is the value of an UPPER_CASE assignment."""
    scope_types = (ast.Assign, ast.AnnAssign, ast.FunctionDef,
                   ast.AsyncFunctionDef, ast.ClassDef, ast.Module)
    parent = parents.get(node)
    while parent is not None and not isinstance(parent, scope_types):
        parent = parents.get(parent)
    if isinstance(parent, (ast.Assign, ast.AnnAssign)):
        targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
        return any(isinstance(t, ast.Name) and t.id.lstrip("_").isupper() for t in targets)
    return False


def _docstring_nodes(tree) -> set:
    nodes = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                nodes.add(body[0].value)
    return nodes


def _is_tuning_name(name: str | None) -> bool:
    return bool(name) and any(hint in name.lower() for hint in TUNING_NAME_HINTS)


def classify_number(node, parents) -> str:
    value = node.value
    parent = parents.get(node)
    if isinstance(parent, ast.UnaryOp):
        parent = parents.get(parent)
    if isinstance(value, int) and value in HTTP_STATUS_RANGE:
        if isinstance(parent, ast.keyword) and parent.arg == "status_code":
            return "FINE: HTTP status"
        if isinstance(parent, (ast.Call, ast.Compare, ast.Return, ast.Tuple)):
            return "FINE: HTTP status (heuristic)"
    if isinstance(parent, ast.BinOp) and value in UNIT_FACTORS:
        return "FINE: unit conversion"
    if isinstance(parent, ast.BinOp) and value == 2:
        return "FINE: arithmetic 2"
    if isinstance(parent, ast.keyword) and _is_tuning_name(parent.arg):
        return "NAME: tuning keyword argument"
    if isinstance(parent, ast.arguments):
        return "NAME: parameter default"
    if isinstance(parent, ast.Call) and isinstance(parent.func, ast.Name) and parent.func.id in ("min", "max"):
        return "NAME: clamp bound"
    if isinstance(parent, ast.Call) and isinstance(parent.func, ast.Attribute) and parent.func.attr == "sleep":
        return "NAME: sleep or poll delay"
    if isinstance(parent, ast.Compare):
        return "REVIEW: comparison threshold"
    return "REVIEW: other"


def scan_file(path: str, rel: str, report: dict) -> None:
    try:
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
    except (SyntaxError, UnicodeDecodeError) as exc:
        report["unparsed"].append(f"{rel}: {exc.__class__.__name__}")
        return
    parents = _parent_map(tree)
    docstrings = _docstring_nodes(tree)
    file_count = 0

    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or node in docstrings:
            continue
        if isinstance(parents.get(node), ast.JoinedStr):
            continue
        value = node.value
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, float)):
            if value in TRIVIAL_NUMBERS or _in_named_constant(node, parents):
                continue
            if isinstance(parents.get(node), (ast.Subscript, ast.Slice)):
                continue
            category = classify_number(node, parents)
            report["number_categories"][category] += 1
            if not category.startswith("FINE"):
                file_count += 1
        elif isinstance(value, str) and MIN_STRING_LEN <= len(value) <= MAX_STRING_LEN and " " not in value:
            if _in_named_constant(node, parents):
                continue
            parent = parents.get(node)
            if isinstance(parent, (ast.Tuple, ast.List, ast.Set)):
                parent = parents.get(parent)
            if isinstance(parent, ast.Compare):
                report["compared_strings"][value].add(rel)
                report["compared_string_uses"][value] += 1

    # Parameter defaults and `param or <same literal>` fallbacks that can drift.
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        args = func.args
        positional = args.posonlyargs + args.args
        pairs = list(zip(positional[len(positional) - len(args.defaults):], args.defaults))
        pairs += [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
        defaults = {}
        for arg, default in pairs:
            if (isinstance(default, ast.Constant) and isinstance(default.value, (int, float))
                    and not isinstance(default.value, bool) and default.value not in TRIVIAL_NUMBERS):
                defaults[arg.arg] = default.value
                if _is_tuning_name(arg.arg):
                    report["param_defaults"][arg.arg].append([rel, default.lineno, default.value])
        for inner in ast.walk(func):
            if isinstance(inner, ast.BoolOp) and isinstance(inner.op, ast.Or) and len(inner.values) == 2:
                left, right = inner.values
                if (isinstance(left, ast.Name) and left.id in defaults
                        and isinstance(right, ast.Constant) and right.value == defaults[left.id]):
                    report["default_fallback_duplicates"].append(
                        [rel, inner.lineno, left.id, defaults[left.id]])

    report["files"][rel] = file_count


def build_report(root: str, scope: list[str]) -> dict:
    report = {
        "scope": scope,
        "files": {},
        "unparsed": [],
        "number_categories": collections.Counter(),
        "compared_strings": collections.defaultdict(set),
        "compared_string_uses": collections.Counter(),
        "param_defaults": collections.defaultdict(list),
        "default_fallback_duplicates": [],
    }
    for path in iter_python_files(root, scope):
        scan_file(path, os.path.relpath(path, root), report)
    return report


def summarize(report: dict) -> dict:
    areas = collections.Counter()
    for rel, count in report["files"].items():
        parts = rel.split(os.sep)
        areas[os.sep.join(parts[:2]) if len(parts) > 1 else rel] += count
    shared_strings = sorted(
        ((len(files), report["compared_string_uses"][value], value)
         for value, files in report["compared_strings"].items()
         if len(files) >= CROSS_FILE_STRING_MIN_FILES),
        reverse=True,
    )
    disagreeing = []
    for name, rows in report["param_defaults"].items():
        values = collections.Counter(row[2] for row in rows)
        if len(values) > 1:
            disagreeing.append({"param": name, "sites": len(rows), "values": dict(values)})
    disagreeing.sort(key=lambda row: -row["sites"])
    return {
        "scope": report["scope"],
        "files_scanned": len(report["files"]),
        "unparsed": report["unparsed"],
        "number_categories": dict(report["number_categories"].most_common()),
        "candidate_numbers_by_area": dict(areas.most_common()),
        "default_fallback_duplicates": report["default_fallback_duplicates"],
        "compared_strings_in_many_files": [
            {"value": v, "files": f, "uses": u} for f, u, v in shared_strings
        ],
        "param_defaults_that_disagree": disagreeing,
    }


def print_summary(summary: dict) -> None:
    print(f"Files scanned: {summary['files_scanned']}  unparsed: {len(summary['unparsed'])}")
    print("\nNumeric literal categories:")
    for name, count in summary["number_categories"].items():
        print(f"  {count:6}  {name}")
    print("\nCandidate numbers by area (non-FINE):")
    for area, count in list(summary["candidate_numbers_by_area"].items())[:TOP_N]:
        print(f"  {count:6}  {area}")
    print("\nDefault/fallback duplicates (param default restated as `param or N`):")
    for rel, line, name, value in summary["default_fallback_duplicates"]:
        print(f"  {rel}:{line}  {name} = {value}")
    print(f"\nCompared strings used in >= {CROSS_FILE_STRING_MIN_FILES} files:")
    for row in summary["compared_strings_in_many_files"][:TOP_N]:
        print(f"  {row['files']:3} files {row['uses']:4} uses  {row['value']!r}")
    print("\nTuning parameter names whose defaults disagree across sites:")
    for row in summary["param_defaults_that_disagree"][:TOP_N]:
        print(f"  {row['sites']:3} sites  {row['param']}: {row['values']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", help="files or directories relative to the repo root")
    parser.add_argument("--json", dest="json_out", help="write the full summary as JSON")
    parser.add_argument("--root", default=os.path.abspath(os.path.join(os.path.dirname(__file__), *[os.pardir] * 4)))
    args = parser.parse_args(argv)
    scope = args.paths or list(DEFAULT_SCOPE)
    summary = summarize(build_report(args.root, scope))
    print_summary(summary)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(summary, handle, indent=2, sort_keys=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
