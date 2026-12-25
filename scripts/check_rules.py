#!/usr/bin/env python3
"""Strict and ratchet rule checker for engineering guards.

Two kinds of rule:

* ``strict``: any violation fails the check.
* ``ratchet``: violations are counted per file and compared with the committed
  baseline (``scripts/check_rules_baseline.json``). A file may not exceed its
  allowance. When a count drops, the check fails until the baseline is
  tightened with ``--update-baseline``, so improvements are kept.

The allowance for a file is the lower of the working-tree baseline and the
trusted baseline read from ``--base-ref`` (``git show <ref>:<path>``), so a
pull request cannot raise its own allowance by editing the baseline file.

The rules, their detection and their known false positives are documented in
``docs/theseus/rules/engineering-guards.md``. Standard library only, so the
check runs without installing the application's dependencies.

Usage::

    python scripts/check_rules.py                       # check all rules
    python scripts/check_rules.py --base-ref origin/dev # CI: trusted baseline
    python scripts/check_rules.py --update-baseline     # tighten after fixes
    python scripts/check_rules.py --list                # print every finding
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

if __package__:
    from . import check_prompts
else:
    import check_prompts

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = "scripts/check_rules_baseline.json"
PUBLIC_ROUTES_PATH = "scripts/check_rules_public_routes.json"

STRICT = "strict"
RATCHET = "ratchet"


@dataclass(frozen=True)
class Finding:
    file: str
    line: int
    message: str


@dataclass(frozen=True)
class Rule:
    id: str
    kind: str
    description: str
    scan: Callable[[Path], list[Finding]]
    hint: str = ""
    # Lines of the findings in one file's text, given its path. A new ratchet
    # rule needs it, so that its first allowances come from the base commit.
    scan_text: Callable[[str, str], Iterable[int]] | None = None


@dataclass
class Report:
    strict_failures: dict[str, list[Finding]] = field(default_factory=dict)
    increases: list[tuple[str, str, int, int]] = field(default_factory=list)
    decreases: list[tuple[str, str, int, int]] = field(default_factory=list)
    counts: dict[str, dict[str, int]] = field(default_factory=dict)
    findings: dict[str, list[Finding]] = field(default_factory=dict)
    trusted_source: str = ""

    @property
    def ok(self) -> bool:
        return not self.strict_failures and not self.increases and not self.decreases


# ---------------------------------------------------------------------------
# File discovery and parsing helpers
# ---------------------------------------------------------------------------

_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"}


def _iter_py(root: Path, rel_dir: str) -> Iterable[Path]:
    base = root / rel_dir
    if base.is_file():
        if base.suffix == ".py":
            yield base
        return
    if not base.is_dir():
        return
    for path in sorted(base.rglob("*.py")):
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        yield path


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


_PARSE_CACHE: dict[tuple[str, int, int], tuple[ast.AST | None, list[str]]] = {}


def _parse(path: Path) -> tuple[ast.AST | None, list[str]]:
    try:
        st = path.stat()
    except OSError:
        return None, []
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key not in _PARSE_CACHE:
        _PARSE_CACHE[key] = _parse_uncached(path)
    return _PARSE_CACHE[key]


def _parse_uncached(path: Path) -> tuple[ast.AST | None, list[str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None, []
    try:
        return ast.parse(text, filename=str(path)), text.splitlines()
    except SyntaxError:
        return None, text.splitlines()


def _has_marker(lines: list[str], lineno: int, marker: str) -> bool:
    """A justified exception: ``# <marker>: <reason>`` on the line or above."""
    pattern = re.compile(r"#\s*" + re.escape(marker) + r":\s*\S")
    for idx in (lineno - 1, lineno - 2):
        if 0 <= idx < len(lines) and pattern.search(lines[idx]):
            return True
    return False


def _dotted(node: ast.AST) -> str:
    """``a.b.c`` for Name/Attribute chains, else ``""``."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _call_name(call: ast.Call) -> str:
    """Last segment of the called name (``x.y.require_admin`` -> ``require_admin``)."""
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


# ---------------------------------------------------------------------------
# Test hygiene rules (tests/**/*.py)
# ---------------------------------------------------------------------------

TESTS_DIR = "tests"


def scan_real_sleep(root: Path) -> list[Finding]:
    """Real ``time.sleep(...)`` calls in tests (``time.sleep(0)`` is a yield)."""
    findings: list[Finding] = []
    for path in _iter_py(root, TESTS_DIR):
        tree, lines = _parse(path)
        if tree is None:
            continue
        bare_sleep = any(
            isinstance(n, ast.ImportFrom)
            and n.module == "time"
            and any(a.name == "sleep" and a.asname in (None, "sleep") for a in n.names)
            for n in ast.walk(tree)
        )
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _dotted(node.func)
            if name != "time.sleep" and not (bare_sleep and name == "sleep"):
                continue
            if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == 0:
                continue
            if _has_marker(lines, node.lineno, "real-wait"):
                continue
            findings.append(Finding(_rel(root, path), node.lineno, "real time.sleep() in a test"))
    return findings


_SYS_MODULES_MUTATORS = {"pop", "update", "setdefault", "clear", "popitem", "__setitem__", "__delitem__"}


def scan_sys_modules_patch(root: Path) -> list[Finding]:
    """Uncontrolled ``sys.modules`` writes in tests.

    Counts ``sys.modules[...] = ...``, ``del sys.modules[...]`` and mutating
    method calls. ``monkeypatch.setitem(sys.modules, ...)``, ``patch.dict``
    and the ``tests.helpers.import_state`` helpers restore state themselves
    and are not counted (tests/TESTING_STANDARD.md, isolation rules).
    """
    findings: list[Finding] = []
    for path in _iter_py(root, TESTS_DIR):
        tree, lines = _parse(path)
        if tree is None:
            continue
        hits: list[int] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
                if _dotted(node.value) == "sys.modules":
                    hits.append(node.lineno)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in _SYS_MODULES_MUTATORS and _dotted(node.func.value) == "sys.modules":
                    hits.append(node.lineno)
        for lineno in hits:
            if _has_marker(lines, lineno, "sys-modules"):
                continue
            findings.append(Finding(_rel(root, path), lineno, "uncontrolled sys.modules write"))
    return findings


_SOURCE_ROOTS = {
    "app.py", "launcher.py", "static", "src", "routes", "core", "services",
    "frontend", "companion", "integrations", "mcp_servers", "scripts", ".github",
}
_SOURCE_EXTENSIONS = (".py", ".js", ".mjs", ".cjs", ".ts", ".css", ".html", ".yml", ".yaml")
_TEMP_NAMES = {"tmp_path", "tmpdir", "tmp_path_factory", "tmp", "temp_dir", "tmp_dir", "workspace"}
_READ_ATTRS = {"read_text", "read_bytes"}
_OPEN_NAMES = {"open", "io.open", "codecs.open", "builtins.open"}
_GETSOURCE = {"inspect.getsource", "inspect.getsourcelines", "getsource", "getsourcelines"}


def _is_source_literal(value: str) -> bool:
    if not value or any(ch.isspace() for ch in value) or "*" in value:
        return False
    head = value.split("/", 1)[0]
    if head in _SOURCE_ROOTS:
        return True
    return value.endswith(_SOURCE_EXTENSIONS) and "fixture" not in value and value[0] != "."


def _bind_names(tree: ast.AST) -> dict[str, list[ast.AST]]:
    """Every expression assigned to a simple name anywhere in the module."""
    bindings: dict[str, list[ast.AST]] = {}

    def bind(target: ast.AST, value: ast.AST) -> None:
        if isinstance(target, ast.Name):
            bindings.setdefault(target.id, []).append(value)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                bind(elt, value)

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind(target, node.value)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            bind(node.target, node.value)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            bind(node.target, node.iter)
        elif isinstance(node, ast.comprehension):
            bind(node.target, node.iter)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    bind(item.optional_vars, item.context_expr)
    return bindings


def _refers_to_source(
    expr: ast.AST, bindings: dict[str, list[ast.AST]], seen: set[str], memo: dict[str, bool] | None = None
) -> bool:
    memo = {} if memo is None else memo
    for node in ast.walk(expr):
        if isinstance(node, ast.Name):
            if node.id in _TEMP_NAMES:
                return False
        elif isinstance(node, ast.Call) and _dotted(node.func).startswith("tempfile."):
            return False
    for node in ast.walk(expr):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _is_source_literal(node.value):
                return True
        elif isinstance(node, ast.Name) and node.id not in seen and node.id in bindings:
            if node.id not in memo:
                seen.add(node.id)
                memo[node.id] = any(_refers_to_source(v, bindings, seen, memo) for v in bindings[node.id])
            if memo[node.id]:
                return True
    return False


def scan_source_read(root: Path) -> list[Finding]:
    """Tests that read repository source files as text.

    Counts ``inspect.getsource`` calls, and ``read_text``/``read_bytes``/
    ``open`` calls whose path expression (following simple name assignments
    in the same file) contains a source-path literal: a string starting with
    a source root such as ``static``, ``src`` or ``routes``, or ending in a
    source extension. Paths built from ``tmp_path`` or ``tempfile`` are skipped.
    """
    findings: list[Finding] = []
    for path in _iter_py(root, TESTS_DIR):
        tree, lines = _parse(path)
        if tree is None:
            continue
        bindings = _bind_names(tree)
        memo: dict[str, bool] = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _dotted(node.func)
            target: list[ast.AST] = []
            if name in _GETSOURCE:
                hit = True
            elif isinstance(node.func, ast.Attribute) and node.func.attr in _READ_ATTRS:
                target = [node.func.value, *node.args]
                hit = _refers_to_source(ast.Tuple(elts=target, ctx=ast.Load()), bindings, set(), memo)
            elif name in _OPEN_NAMES and node.args:
                hit = _refers_to_source(node.args[0], bindings, set(), memo)
            else:
                continue
            if not hit or _has_marker(lines, node.lineno, "source-read"):
                continue
            findings.append(Finding(_rel(root, path), node.lineno, f"reads source text ({name or 'read'})"))
    return findings


_KILL_BY_NAME = re.compile(r"(^|[\s;&|(])(pkill|killall)(\s|$)|taskkill\b.*\s/im\b", re.IGNORECASE)


def scan_kill_by_name(root: Path) -> list[Finding]:
    """Tests must kill only the PIDs they started, never processes by name."""
    findings: list[Finding] = []
    for path in _iter_py(root, TESTS_DIR):
        tree, lines = _parse(path)
        if tree is None:
            continue
        for node in ast.walk(tree):
            texts: list[str] = []
            if isinstance(node, ast.Call):
                for arg in node.args:
                    if isinstance(arg, (ast.List, ast.Tuple)):
                        parts = [e.value for e in arg.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                        if parts:
                            texts.append(" ".join(parts))
                    elif isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        texts.append(arg.value)
            if any(_KILL_BY_NAME.search(t) for t in texts) and not _has_marker(lines, node.lineno, "kill-by-name"):
                findings.append(Finding(_rel(root, path), node.lineno, "kills processes by name"))
    return findings


# ---------------------------------------------------------------------------
# Route privilege rule
# ---------------------------------------------------------------------------

ROUTE_SOURCES = ("app.py", "routes", "companion")
_HTTP_DECORATORS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket", "route"}
_GUARD_EXACT = {
    "get_current_user", "_get_current_user", "effective_user", "is_delegated_credential",
    "protect_native_control", "is_admin", "_current_user_is_admin",
}
_GUARD_NOT = {
    "_require_fitz", "require_launch", "require_process_admission", "verify_record",
    "verify_installed_basicsr_hardened", "_verify_basicsr_files_hardened",
    "verify_session_headers_readable",
}
_GUARD_PREFIX = re.compile(r"^_?require_")
_GUARD_SCOPED = re.compile(
    r"^_?(verify|assert|check|ensure)_\w*"
    r"(owner|owns|user|admin|access|scope|privilege|auth|token|session|grant|permission|caller|oauth|password)"
)


def is_guard_name(name: str) -> bool:
    if not name or name in _GUARD_NOT:
        return False
    return name in _GUARD_EXACT or bool(_GUARD_PREFIX.match(name) or _GUARD_SCOPED.match(name))


_IDENTITY_STATE = {"current_user", "api_token", "api_token_owner", "api_token_scopes"}


def _reads_current_user(node: ast.AST) -> bool:
    """``request.state.current_user`` style reads identify (and scope) the caller."""
    if isinstance(node, ast.Attribute) and node.attr in _IDENTITY_STATE:
        return _dotted(node.value).endswith("state")
    if isinstance(node, ast.Call) and _dotted(node.func) == "getattr" and len(node.args) >= 2:
        arg = node.args[1]
        return (
            isinstance(arg, ast.Constant)
            and arg.value in _IDENTITY_STATE
            and _dotted(node.args[0]).endswith("state")
        )
    return False


def _guard_in(expr: ast.AST, guarded_funcs: set[str]) -> bool:
    for node in ast.walk(expr):
        # Checked first: ``getattr(request.state, "current_user", None)`` is a Call.
        if _reads_current_user(node):
            return True
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if is_guard_name(name) or name in guarded_funcs:
                return True
            # run_in_threadpool(_guarded_helper, ...) passes the guard by reference.
            if any(isinstance(a, ast.Name) and a.id in guarded_funcs for a in node.args):
                return True
            # Depends(require_admin) passes the guard as a reference, not a call.
            if name in {"Depends", "Security"}:
                for arg in node.args:
                    ref = arg.attr if isinstance(arg, ast.Attribute) else getattr(arg, "id", "")
                    if is_guard_name(ref) or ref in guarded_funcs:
                        return True
    return False


@dataclass(frozen=True)
class RouteInfo:
    file: str
    function: str
    method: str
    path: str
    line: int
    guarded: bool


def _route_decorator(dec: ast.AST) -> tuple[str, str, str] | None:
    """(router name, method, path) for ``@router.get("/x")``-style decorators."""
    if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)):
        return None
    if dec.func.attr not in _HTTP_DECORATORS:
        return None
    owner = _dotted(dec.func.value)
    if not owner:
        return None
    path = ""
    if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
        path = dec.args[0].value
    for kw in dec.keywords:
        if kw.arg == "path" and isinstance(kw.value, ast.Constant):
            path = str(kw.value.value)
    if not path.startswith("/") and path != "":
        return None
    return owner, dec.func.attr.upper(), path


_ROUTE_CACHE: dict[str, list[RouteInfo]] = {}


def collect_routes(root: Path) -> list[RouteInfo]:
    """All route handlers; cached for one ``evaluate`` run."""
    key = str(root)
    if key not in _ROUTE_CACHE:
        _ROUTE_CACHE[key] = _collect_routes(root)
    return _ROUTE_CACHE[key]


def _collect_routes(root: Path) -> list[RouteInfo]:
    routes: list[RouteInfo] = []
    for rel_dir in ROUTE_SOURCES:
        for path in _iter_py(root, rel_dir):
            tree, _ = _parse(path)
            if tree is None:
                continue
            funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            # Local helpers that themselves perform a guard count as guards
            # (fixed point, so helper chains in one file resolve).
            guarded_funcs: set[str] = set()
            changed = True
            while changed:
                changed = False
                for fn in funcs:
                    if fn.name in guarded_funcs:
                        continue
                    if any(_guard_in(stmt, guarded_funcs) for stmt in fn.body):
                        guarded_funcs.add(fn.name)
                        changed = True
            guarded_routers: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                    if _call_name(node.value) == "APIRouter" and any(
                        kw.arg == "dependencies" and _guard_in(kw.value, guarded_funcs)
                        for kw in node.value.keywords
                    ):
                        for target in node.targets:
                            if isinstance(target, ast.Name):
                                guarded_routers.add(target.id)
            for fn in funcs:
                for dec in fn.decorator_list:
                    info = _route_decorator(dec)
                    if info is None:
                        continue
                    owner, method, route_path = info
                    guarded = (
                        owner in guarded_routers
                        or any(kw.arg == "dependencies" and _guard_in(kw.value, guarded_funcs) for kw in dec.keywords)
                        or any(_guard_in(d, guarded_funcs) for d in fn.args.defaults + fn.args.kw_defaults if d)
                        or any(
                            a.annotation is not None and _guard_in(a.annotation, guarded_funcs)
                            for a in fn.args.args + fn.args.kwonlyargs
                        )
                        or any(_guard_in(stmt, guarded_funcs) for stmt in fn.body)
                    )
                    routes.append(RouteInfo(_rel(root, path), fn.name, method, route_path, fn.lineno, guarded))
    return routes


def load_public_routes(root: Path) -> list[dict]:
    path = root / PUBLIC_ROUTES_PATH
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("routes", []))


def _public_key(entry: dict) -> tuple[str, str]:
    return entry.get("file", ""), entry.get("function", "")


def scan_route_privilege(root: Path) -> list[Finding]:
    """Route handlers with no declared caller check and no public allow-list entry."""
    public = {_public_key(e) for e in load_public_routes(root)}
    return [
        Finding(r.file, r.line, f"{r.method} {r.path or '?'} ({r.function}) has no auth/privilege guard")
        for r in collect_routes(root)
        if not r.guarded and (r.file, r.function) not in public
    ]


def scan_public_route_allowlist(root: Path) -> list[Finding]:
    """Every allow-list entry must name an existing unguarded route and give a reason."""
    routes = collect_routes(root)
    unguarded = {(r.file, r.function) for r in routes if not r.guarded}
    findings = []
    for entry in load_public_routes(root):
        key = _public_key(entry)
        where = f"{PUBLIC_ROUTES_PATH}: {key[0]}::{key[1]}"
        if not str(entry.get("reason", "")).strip():
            findings.append(Finding(PUBLIC_ROUTES_PATH, 0, f"{where} has no reason"))
        elif key not in unguarded:
            findings.append(Finding(PUBLIC_ROUTES_PATH, 0, f"{where} matches no unguarded route (stale entry)"))
    return findings


# ---------------------------------------------------------------------------
# Mail boundary rule
# ---------------------------------------------------------------------------

_MAIL_CALLER_ROOTS = ("app.py", "launcher.py", "core", "src", "routes", "services", "companion", "integrations",
                      "mcp_servers", "scripts")
# The mail server, its interface, and what only the server is built on.
_MAIL_INSIDE = ("src/mail/", "src/email_imap.py", "src/email_imap_search.py", "src/email_threading.py")
_MAIL_EXEMPT = {
    "core/database.py": "defines and migrates the accounts table",
    "scripts/resolve_legacy_mailbox.py": "gives accounts without an owner one, with the app stopped",
    "scripts/demo_email/": "fills a local demo mail server and adds its account",
}
_MAIL_SERVER = "src.mail.server"
_MAIL_LIBRARIES = {"aioimaplib", "aiosmtplib", "imapclient", "imaplib", "smtplib"}
_MAIL_NAMES = {
    # What opens a connection in the transport and in the server
    "PolicyIMAP4", "PolicyIMAP4_SSL", "PolicySMTP", "PolicySMTP_SSL", "open_imap4", "open_imap", "open_smtp",
    # The accounts table
    "EmailAccount",
}
# Tables of the accounts, the index and the outbox, in a statement. The AI's
# tables in the same database file belong to the AI features.
_MAIL_SQL = re.compile(
    r"\b(?:FROM|INTO|JOIN|UPDATE|TABLE(?:\s+IF\s+(?:NOT\s+)?EXISTS)?)\s+(?:email_accounts|scheduled_emails|email_message_index"
    r"|email_body_preview_cache|email_attachment_metadata_cache|email_folder_state|email_thread_ref)\b", re.IGNORECASE)
_MAIL_WORDS = re.compile(
    r"mail\.server|mail import|" + _MAIL_SQL.pattern + r"|\b(" + "|".join(sorted(_MAIL_NAMES | _MAIL_LIBRARIES)) + r")\b",
    re.IGNORECASE)


def _is_mail_server(module: str) -> bool:
    return module == _MAIL_SERVER or module.startswith(_MAIL_SERVER + ".")


def direct_mail_lines(file: str, text: str) -> Iterable[int]:
    """Lines in ``file`` that import the mail server or a mail library, use
    what opens a connection, or read or change a table of the mail server."""
    if file.startswith((*_MAIL_INSIDE, *_MAIL_EXEMPT)) or not _MAIL_WORDS.search(text):
        return
    try:
        tree = ast.parse(text, filename=file)
    except SyntaxError:
        return
    lines = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or "", *(f"{node.module}.{alias.name}" for alias in node.names)]
        else:
            modules = []
        name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
        if (any(_is_mail_server(module) or module.partition(".")[0] in _MAIL_LIBRARIES
                or module.rpartition(".")[2] in _MAIL_NAMES for module in modules)
                or name in _MAIL_NAMES
                or isinstance(node, ast.Constant) and isinstance(node.value, str) and _MAIL_SQL.search(node.value)):
            lines.add(node.lineno)
    yield from sorted(lines)


def scan_direct_mail(root: Path) -> list[Finding]:
    """Code outside the mail server that does its work itself."""
    paths = [path for rel_dir in _MAIL_CALLER_ROOTS for path in _iter_py(root, rel_dir)]
    # Command line tools have no extension.
    scripts = root / "scripts"
    if scripts.is_dir():
        paths += [path for path in sorted(scripts.iterdir()) if path.is_file() and not path.suffix]
    findings = []
    for path in paths:
        file = _rel(root, path)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        findings += [Finding(file, line, "reaches a mail provider or the mail tables without the mail interface")
                     for line in direct_mail_lines(file, text)]
    return findings


# ---------------------------------------------------------------------------
# Rule registry
# ---------------------------------------------------------------------------

def scan_inline_prompts(root: Path) -> list[Finding]:
    return [
        Finding(_rel(root, path), line, "inline prompt wall")
        for path in check_prompts.sources(root)
        for line in check_prompts.inline_lines(path, path.read_text(encoding="utf-8"))
    ]


def scan_prompt_library(root: Path) -> list[Finding]:
    return [Finding(*error) for error in check_prompts.library_errors(root)]


RULES: list[Rule] = [
    Rule("prompt_library", STRICT, "Prompt authoring and liveness", scan_prompt_library,
         "Follow ADR 0003 and reference each prompt ID in application code."),
    Rule("inline_prompt", RATCHET, "Long inline prompts", scan_inline_prompts,
         "Move the prompt to resources/prompts/.",
         lambda file, text: check_prompts.inline_lines(Path(file), text)),
    Rule("mail_direct_access", STRICT, "Mail connections and tables used outside src/mail/server/", scan_direct_mail,
         "Call src/mail/interface.py, which checks the caller and limits the work per mailbox."),
    Rule("test_real_sleep", RATCHET, "Real time.sleep() in tests", scan_real_sleep,
         "Use a fake clock or an event; justify a real wait with '# real-wait: <reason>'."),
    Rule("test_sys_modules_patch", RATCHET, "Uncontrolled sys.modules writes in tests", scan_sys_modules_patch,
         "Use monkeypatch.setitem(sys.modules, ...) or tests.helpers.import_state."),
    Rule("test_source_read", RATCHET, "Tests reading repository source files as text", scan_source_read,
         "Assert on behaviour; justify a contract test with '# source-read: <reason>'."),
    Rule("route_privilege", RATCHET, "Route handlers without a declared caller check", scan_route_privilege,
         f"Add a guard (Depends(require_user) / require_admin / require_privilege) "
         f"or list an intentionally public route in {PUBLIC_ROUTES_PATH}."),
    Rule("test_kill_by_name", STRICT, "Tests killing processes by name", scan_kill_by_name,
         "Kill only the PID the test started."),
    Rule("public_route_allowlist", STRICT, "Public route allow-list entries are live and justified",
         scan_public_route_allowlist, "Remove stale entries and give each entry a reason."),
]


# ---------------------------------------------------------------------------
# Baselines
# ---------------------------------------------------------------------------

Baseline = dict[str, dict[str, int]]


def _parse_baseline(text: str) -> Baseline:
    data = json.loads(text)
    rules = data.get("rules", {}) if isinstance(data, dict) else {}
    return {
        rule: {f: int(c) for f, c in files.items() if int(c) > 0}
        for rule, files in rules.items()
        if isinstance(files, dict)
    }


def load_local_baseline(root: Path) -> Baseline | None:
    path = root / BASELINE_PATH
    if not path.is_file():
        return None
    return _parse_baseline(path.read_text(encoding="utf-8"))


def load_trusted_baseline(root: Path, ref: str) -> tuple[Baseline | None, str]:
    """The baseline as committed at ``ref``; ``None`` when it is not available there."""
    try:
        proc = subprocess.run(
            ["git", "show", f"{ref}:{BASELINE_PATH}"],
            cwd=root, capture_output=True, text=True, check=False, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"git unavailable ({exc.__class__.__name__})"
    if proc.returncode != 0:
        return None, f"no baseline at {ref}"
    try:
        return _parse_baseline(proc.stdout), f"trusted baseline from {ref}"
    except (ValueError, TypeError):
        return None, f"unreadable baseline at {ref}"


def write_baseline(root: Path, counts: dict[str, dict[str, int]]) -> None:
    payload = {
        "_comment": "Generated by scripts/check_rules.py --update-baseline. Counts may only go down.",
        "version": 1,
        "rules": {rule: dict(sorted(files.items())) for rule, files in sorted(counts.items())},
    }
    target = root / BASELINE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _count(findings: list[Finding]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.file] = counts.get(f.file, 0) + 1
    return counts


def evaluate(
    root: Path,
    rules: list[Rule],
    local: Baseline | None,
    trusted: Baseline | None,
) -> Report:
    report = Report()
    _ROUTE_CACHE.clear()
    for rule in rules:
        findings = rule.scan(root)
        report.findings[rule.id] = findings
        if rule.kind == STRICT:
            if findings:
                report.strict_failures[rule.id] = findings
            continue
        counts = _count(findings)
        report.counts[rule.id] = counts
        local_rule = (local or {}).get(rule.id, {})
        trusted_rule = (trusted or {}).get(rule.id) if trusted is not None else None
        for file in sorted(set(counts) | set(local_rule)):
            current = counts.get(file, 0)
            allowance = local_rule.get(file, 0)
            if trusted is not None:
                allowance = min(allowance, (trusted_rule or {}).get(file, 0))
            if current > allowance:
                report.increases.append((rule.id, file, current, allowance))
            elif current < local_rule.get(file, 0):
                report.decreases.append((rule.id, file, current, local_rule.get(file, 0)))
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_report(report: Report, rules: list[Rule], verbose: bool) -> None:
    by_id = {r.id: r for r in rules}
    for rule in rules:
        findings = report.findings.get(rule.id, [])
        if rule.kind == RATCHET:
            print(f"[{rule.kind}] {rule.id}: {len(findings)} in {len(report.counts.get(rule.id, {}))} files")
        else:
            print(f"[{rule.kind}] {rule.id}: {len(findings)}")
        if verbose:
            for f in findings:
                print(f"    {f.file}:{f.line}: {f.message}")
    if report.trusted_source:
        print(f"baseline: {report.trusted_source}")
    for rule_id, findings in report.strict_failures.items():
        print(f"\nFAIL strict rule {rule_id}: {by_id[rule_id].hint}")
        for f in findings:
            print(f"  {f.file}:{f.line}: {f.message}")
    if report.increases:
        print("\nFAIL ratchet counts above the allowed baseline:")
        for rule_id, file, current, allowed in report.increases:
            print(f"  {rule_id}: {file}: {current} > {allowed}")
            for f in report.findings[rule_id]:
                if f.file == file:
                    print(f"      {f.file}:{f.line}: {f.message}")
            print(f"      hint: {by_id[rule_id].hint}")
    if report.decreases:
        print("\nFAIL ratchet counts went down; tighten the baseline:")
        for rule_id, file, current, allowed in report.decreases:
            print(f"  {rule_id}: {file}: {current} < {allowed}")
        print("  run: python scripts/check_rules.py --update-baseline")


def main(argv: list[str] | None = None, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-ref", help="git ref whose committed baseline is trusted (CI: the PR base)")
    parser.add_argument("--update-baseline", action="store_true", help="lower the baseline to current counts")
    parser.add_argument("--init-baseline", action="store_true",
                        help="write current counts as the baseline even if higher (new rules only; reviewed)")
    parser.add_argument("--rule", action="append", help="only run these rule ids")
    parser.add_argument("--list", action="store_true", help="print every finding")
    args = parser.parse_args(argv)

    rules = [r for r in RULES if not args.rule or r.id in args.rule]
    if args.rule and len(rules) != len(set(args.rule)):
        parser.error(f"unknown rule; known: {', '.join(r.id for r in RULES)}")

    local = load_local_baseline(root)
    trusted, source = (None, "")
    if args.base_ref:
        trusted, source = load_trusted_baseline(root, args.base_ref)
        if trusted is None:
            print(f"note: {source}; using the working-tree baseline only")
    # Bootstrap a new ratchet against actual base-commit source. Never trust a
    # PR-supplied count just because the old baseline predates the rule.
    for rule in rules if trusted is not None else ():
        if rule.scan_text is None or rule.id in trusted:
            continue
        trusted[rule.id] = {}
        for file in (local or {}).get(rule.id, {}):
            old = subprocess.run(["git", "show", f"{args.base_ref}:{file}"], cwd=root,
                                 capture_output=True, text=True, timeout=30)
            if old.returncode == 0:
                trusted[rule.id][file] = len(list(rule.scan_text(file, old.stdout)))
    report = evaluate(root, rules, local, trusted)
    report.trusted_source = source if trusted is not None else ""

    if args.update_baseline or args.init_baseline:
        if report.increases and not args.init_baseline:
            _print_report(report, rules, args.list)
            print("\nrefusing to update: counts above the baseline must be fixed first")
            return 1
        merged = dict(local or {})
        for rule in rules:
            if rule.kind == RATCHET:
                merged[rule.id] = report.counts.get(rule.id, {})
        write_baseline(root, merged)
        print(f"wrote {BASELINE_PATH}")
        report.decreases.clear()
        report.increases.clear()
        _print_report(report, rules, args.list)
        return 1 if report.strict_failures else 0

    _print_report(report, rules, args.list)
    if report.ok:
        print("\nOK")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
