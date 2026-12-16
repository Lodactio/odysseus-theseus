#!/usr/bin/env python3
"""List the rule documents that govern given paths, and maintain the rules index.

Rule documents live in ``docs/theseus/rules/*.md`` and start with front matter::

    ---
    title: Short title
    when: The change that should make you read this rule.
    paths:
      - routes/**/*.py
      - app.py
    ---

``paths: []`` marks a topic rule that no path selects. The generated index is
``docs/theseus/rules/INDEX.md``. Standard library only.

Usage::

    python scripts/rules_for.py <path> [<path> ...]   # rules to read
    python scripts/rules_for.py --write-index         # regenerate the index
    python scripts/rules_for.py --check               # CI: stale index, bad front matter, dead globs
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RULES_DIR = "docs/theseus/rules"
INDEX_NAME = "INDEX.md"
INDEX_PATH = f"{RULES_DIR}/{INDEX_NAME}"

_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"}


class FrontMatterError(ValueError):
    pass


@dataclass(frozen=True)
class RuleDoc:
    path: str  # repository-relative
    title: str
    when: str
    globs: tuple[str, ...]

    @property
    def topic(self) -> bool:
        return not self.globs


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def parse_front_matter(text: str) -> dict[str, object]:
    """Parse the small YAML subset the rule docs use (scalars and a string list)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise FrontMatterError("missing front matter (first line must be '---')")
    data: dict[str, object] = {}
    current_list: list[str] | None = None
    for raw in lines[1:]:
        line = raw.rstrip()
        if line.strip() == "---":
            return data
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s+-\s+(.*)$", line)
        if item:
            if current_list is None:
                raise FrontMatterError(f"list item outside a list: {line.strip()!r}")
            current_list.append(_unquote(item.group(1)))
            continue
        field = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if not field:
            raise FrontMatterError(f"unreadable front matter line: {line.strip()!r}")
        key, value = field.group(1), field.group(2).strip()
        if key in data:
            raise FrontMatterError(f"duplicate key {key!r}")
        if value == "":
            current_list = []
            data[key] = current_list
        elif value == "[]":
            current_list = None
            data[key] = []
        else:
            current_list = None
            data[key] = _unquote(value)
    raise FrontMatterError("front matter is not closed with '---'")


def load_rule(root: Path, path: Path) -> RuleDoc:
    rel = path.relative_to(root).as_posix()
    data = parse_front_matter(path.read_text(encoding="utf-8"))
    title, when, globs = data.get("title"), data.get("when"), data.get("paths")
    if not isinstance(title, str) or not title:
        raise FrontMatterError(f"{rel}: 'title' is required")
    if not isinstance(when, str) or not when:
        raise FrontMatterError(f"{rel}: 'when' is required")
    if not isinstance(globs, list):
        raise FrontMatterError(f"{rel}: 'paths' must be a list (use 'paths: []' for a topic rule)")
    for glob in globs:
        if not glob or glob.startswith("/") or "\\" in glob:
            raise FrontMatterError(f"{rel}: path glob {glob!r} must be repository-relative with '/'")
    return RuleDoc(rel, title, when, tuple(globs))


def rule_files(root: Path) -> list[Path]:
    base = root / RULES_DIR
    if not base.is_dir():
        return []
    return sorted(p for p in base.glob("*.md") if p.name not in {INDEX_NAME, "README.md"})


def load_rules(root: Path) -> tuple[list[RuleDoc], list[str]]:
    rules: list[RuleDoc] = []
    errors: list[str] = []
    for path in rule_files(root):
        try:
            rules.append(load_rule(root, path))
        except FrontMatterError as exc:
            msg = str(exc)
            rel = path.relative_to(root).as_posix()
            errors.append(msg if msg.startswith(rel) else f"{rel}: {msg}")
    return rules, errors


def glob_to_regex(glob: str) -> re.Pattern[str]:
    out = []
    i = 0
    while i < len(glob):
        ch = glob[i]
        if ch == "*":
            if glob[i + 1:i + 2] == "*":
                i += 1
                if glob[i + 1:i + 2] == "/":
                    i += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
            else:
                out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(ch))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def _normalise(path: str, root: Path) -> str:
    p = Path(path)
    if p.is_absolute():
        try:
            p = p.resolve().relative_to(root.resolve())
        except ValueError:
            return p.as_posix()
    rel = p.as_posix()
    while rel.startswith("./"):
        rel = rel[2:]
    return rel


def rules_for(rules: list[RuleDoc], paths: list[str]) -> list[tuple[RuleDoc, list[str]]]:
    """Each path-scoped rule that matches at least one path, with the matched paths."""
    out = []
    for rule in rules:
        patterns = [glob_to_regex(g) for g in rule.globs]
        hits = [p for p in paths if any(rx.match(p) for rx in patterns)]
        if hits:
            out.append((rule, hits))
    return out


def tracked_files(root: Path) -> list[str]:
    """Tracked and untracked-but-not-ignored files from git; falls back to walking the tree."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root, capture_output=True, check=False, timeout=60,
        )
        if proc.returncode == 0 and proc.stdout:
            return [p for p in proc.stdout.decode("utf-8", "replace").split("\0") if p]
    except (OSError, subprocess.SubprocessError):
        pass
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for name in filenames:
            files.append((Path(dirpath) / name).relative_to(root).as_posix())
    return files


def dead_globs(rules: list[RuleDoc], files: list[str]) -> list[str]:
    errors = []
    for rule in rules:
        for glob in rule.globs:
            rx = glob_to_regex(glob)
            if not any(rx.match(f) for f in files):
                errors.append(f"{rule.path}: glob {glob!r} matches no tracked file")
    return errors


def render_index(rules: list[RuleDoc]) -> str:
    lines = [
        "# Rules index",
        "",
        "Generated by `python scripts/rules_for.py --write-index` from the front matter",
        "of each rule document in this folder. Do not edit by hand; CI checks that it",
        "is current. To find the rules for files you are about to change, run",
        "`python scripts/rules_for.py <path> ...`.",
        "",
        "## Rules",
        "",
        "| Rule | When to read |",
        "| --- | --- |",
    ]
    for rule in sorted(rules, key=lambda r: r.path):
        name = Path(rule.path).name
        lines.append(f"| [{rule.title}]({name}) | {rule.when.replace('|', '/')} |")
    lines += ["", "## Paths", "", "| Path glob | Rule |", "| --- | --- |"]
    for glob, rule in sorted(((g, r) for r in rules for g in r.globs), key=lambda x: (x[0], x[1].path)):
        lines.append(f"| `{glob}` | [{rule.title}]({Path(rule.path).name}) |")
    topics = sorted((r for r in rules if r.topic), key=lambda r: r.path)
    if topics:
        lines += ["", "## Topic rules", "", "No path selects these; decide from *When to read*.", ""]
        for rule in topics:
            lines.append(f"- [{rule.title}]({Path(rule.path).name})")
    return "\n".join(lines) + "\n"


def check(root: Path) -> list[str]:
    rules, errors = load_rules(root)
    if not rules and not errors:
        errors.append(f"no rule documents in {RULES_DIR}")
    errors += dead_globs(rules, tracked_files(root))
    index = root / INDEX_PATH
    expected = render_index(rules)
    if not index.is_file():
        errors.append(f"{INDEX_PATH} is missing; run: python scripts/rules_for.py --write-index")
    elif index.read_text(encoding="utf-8") != expected:
        errors.append(f"{INDEX_PATH} is stale; run: python scripts/rules_for.py --write-index")
    return errors


def main(argv: list[str] | None = None, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="*", help="repository paths you are about to change")
    parser.add_argument("--write-index", action="store_true", help=f"regenerate {INDEX_PATH}")
    parser.add_argument("--check", action="store_true", help="fail on stale index, bad front matter or dead globs")
    args = parser.parse_args(argv)

    if args.check:
        errors = check(root)
        for err in errors:
            print(f"FAIL {err}")
        if not errors:
            print("rules index OK")
        return 1 if errors else 0

    rules, errors = load_rules(root)
    if errors:
        for err in errors:
            print(f"FAIL {err}", file=sys.stderr)
        return 1

    if args.write_index:
        (root / INDEX_PATH).write_text(render_index(rules), encoding="utf-8")
        print(f"wrote {INDEX_PATH}")
        return 0

    if not args.paths:
        parser.error("give one or more paths, --write-index or --check")
    paths = [_normalise(p, root) for p in args.paths]
    matches = rules_for(rules, paths)
    for rule, hits in matches:
        print(f"{rule.path}: {rule.title}")
        print(f"    when: {rule.when}")
        print(f"    matches: {', '.join(hits)}")
    topics = [r for r in rules if r.topic]
    if topics:
        print("topic rules (check 'when'): " + ", ".join(r.path for r in topics))
    if not matches:
        print("no path-scoped rules match")
    return 0


if __name__ == "__main__":
    sys.exit(main())
