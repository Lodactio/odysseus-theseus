"""Dependency-free ADR 0003 guards. Tests exercise the actual YAML registry."""
from __future__ import annotations

import ast
import json
import re
import warnings
from itertools import combinations
from pathlib import Path

SOURCE_ROOTS = ("app.py", "src", "core", "services", "routes", "companion", "static/js")
BULLET_LIMIT = 240
PARAGRAPH_LIMIT = 450
SIMILARITY_THRESHOLD = 0.7
PROMPT_NAME = re.compile(r"prompt|instruction|^_?system$|^_?system_text$", re.I)
SHOUTING = re.compile(r"\b(?:CRITICAL|IMPORTANT|ABSOLUTE RULE|NEVER|ALWAYS|MUST|DO NOT)\b|saw the agent do this")
JS_PROMPT = re.compile(
    r"""\b(?:const|let|var)\s+(?P<name>\w+)\s*=\s*"""
    r"""(?P<text>`(?:[^`\\]|\\.)*`|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|"""
    r"""\[(?:\s*(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|`[^`]*`|\w+\.join\([^)]*\))\s*,?)+\s*\])"""
)


def sources(root: Path):
    for folder in SOURCE_ROOTS:
        base = root / folder
        for path in ([base] if base.is_file() else sorted(base.rglob("*"))):
            if path.suffix in {".py", ".js"} and "node_modules" not in path.parts and path.is_file():
                yield path


def _long_literal(node: ast.AST) -> bool:
    return sum(len(n.value) for n in ast.walk(node)
               if isinstance(n, ast.Constant) and isinstance(n.value, str)) > BULLET_LIMIT


def inline_lines(path: Path, text: str):
    """Find long, named instruction literals including Python adjacent strings and JS arrays."""
    if not re.search(r"prompt|instruction|system", text, re.I):
        return
    if path.suffix == ".js":
        for match in JS_PROMPT.finditer(text):
            if PROMPT_NAME.search(match["name"]) and len(match["text"]) > BULLET_LIMIT:
                yield text.count("\n", 0, match.start()) + 1
        return
    for node in ast.walk(ast.parse(text, filename=str(path))):
        if isinstance(node, ast.Dict):
            fields = {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)}
            role = fields.get("role")
            if isinstance(role, ast.Constant) and role.value == "system" and "content" in fields:
                if _long_literal(fields["content"]):
                    yield node.lineno
            continue
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        elif isinstance(node, ast.keyword) and node.arg and PROMPT_NAME.search(node.arg):
            targets = None
        else:
            continue
        if targets and not any(isinstance(t, ast.Name) and PROMPT_NAME.search(t.id) for t in targets):
            continue
        if node.value and _long_literal(node.value):
            yield node.lineno


def style_errors(body: str):
    """Report body-relative locations. Code examples are data, not Markdown instructions."""
    heading = False
    divider = False
    depth = -1
    fence = None
    for line_no, line in enumerate(body.splitlines(), 1):
        clean = line.strip()
        if clean.startswith("```"):
            if fence is None:
                fence = clean[3:].strip().lower()
            else:
                fence = None
            continue
        if fence is not None or not clean:
            continue
        if clean == "***":
            divider = True
            depth = -1
            continue
        if clean.startswith("#"):
            if not re.match(r"^### \S", line):
                yield line_no, "expected ### heading"
            if heading and not divider:
                yield line_no, "missing *** section divider"
            heading, divider, depth = True, False, -1
        if SHOUTING.search(clean):
            yield line_no, "remove emphasis crutch"
        if re.match(r"^(?:[+*-]|\d+[.)])\s", clean):
            indent = len(line) - len(line.lstrip(" "))
            if not clean.startswith("* ") or line.lstrip(" ") != clean or indent % 2 or indent // 2 > depth + 1:
                yield line_no, "expected * bullets nested two spaces per level"
            depth = indent // 2
            if len(clean) > BULLET_LIMIT:
                yield line_no, "split oversized bullet"
        elif len(clean) > PARAGRAPH_LIMIT:
            yield line_no, "split oversized paragraph"
    if fence is not None:
        yield line_no, "unclosed code fence"
    if not heading:
        yield 1, "missing ### heading"


def json_examples(body: str):
    for match in re.finditer(r"^[ \t]*```json[ \t]*\n(.*?)^[ \t]*```[ \t]*$", body, re.M | re.S | re.I):
        yield json.loads(match[1])


def library_errors(root: Path):
    paths = sorted((root / "resources/prompts").rglob("*.md"))
    if not paths:
        return
    literals = set()
    for source in sources(root):
        literals.update(re.findall(r"""["'`]([\w-]+(?:\.[\w-]+)+)["'`]""", source.read_text(encoding="utf-8")))
    seen = set()
    fingerprints = {}
    for path in paths:
        rel = path.relative_to(root).as_posix()
        doc = path.read_text(encoding="utf-8")
        front = re.match(r"^---\n(.*?)^---\n", doc, re.S | re.M)
        ident = front and re.search(r"""^id:\s*['"]?([\w.-]+)""", front[1], re.M)
        if not ident:
            yield rel, 1, "expected YAML frontmatter with id"
            continue
        key = ident[1]
        if key in seen:
            yield rel, 1, f"duplicate prompt id {key}"
        seen.add(key)
        if key not in literals:
            yield rel, 1, f"no literal caller for {key}"
        body = doc[front.end():]
        offset = doc.count("\n", 0, front.end())
        for line, message in style_errors(body):
            yield rel, offset + line, message
        try:
            list(json_examples(body))
        except ValueError as error:
            yield rel, offset + 1, f"invalid JSON example: {error}"
        words = re.findall(r"\w+", body.lower())
        fingerprints[rel] = set(zip(words, words[1:], words[2:]))
    for left, right in combinations(fingerprints, 2):
        a, b = fingerprints[left], fingerprints[right]
        if a and b and len(a & b) / len(a | b) > SIMILARITY_THRESHOLD:
            warnings.warn(f"near-duplicate prompt bodies: {left}, {right}", stacklevel=2)
