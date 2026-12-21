#!/usr/bin/env python3
"""Deterministic documentation-drift checker for Odysseus-Theseus.

Reports broken relative Markdown and HTML links, missing heading anchors,
unindexed documentation files, stale inventory rows, and active navigation
that points into ``docs/archive/`` without a historical or archive label.

External URL availability is out of scope. Runtime prompts, generated pages
and other intentional exclusions stay covered by the documentation inventory.

Existing findings may be recorded in ``scripts/check_docs_baseline.json``.
The check passes when every current finding is in that baseline and every
baseline row still occurs. New drift fails. After a repair, shrink the
baseline with ``--update-baseline``. A pull request cannot enlarge its own
allowance: CI passes ``--base-ref`` so the trusted baseline is the one
committed on the pull-request base.

Usage::

    python scripts/check_docs.py
    python scripts/check_docs.py --list
    python scripts/check_docs.py --base-ref origin/dev
    python scripts/check_docs.py --write-baseline    # record current findings
    python scripts/check_docs.py --update-baseline   # shrink after repairs
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = "scripts/check_docs_baseline.json"
INVENTORY_DIR = "docs/theseus/documentation-inventory"
DOCUMENTS_TSV = f"{INVENTORY_DIR}/documents.tsv"
EXCLUSIONS_TSV = f"{INVENTORY_DIR}/exclusions.tsv"
RUNTIME_TSV = f"{INVENTORY_DIR}/runtime-generated-licenses.tsv"
COVERAGE_TSV = f"{INVENTORY_DIR}/coverage.tsv"

ACTIVE_NAVIGATION = (
    "README.md",
    "docs/README.md",
    "docs/theseus/README.md",
    "AGENTS.md",
    "CONTRIBUTING.md",
)
ARCHIVE_PREFIX = "docs/archive/"
ARCHIVE_LABEL = re.compile(
    r"\b(historical|history|archive|archived|inherited|provenance|unadopted)\b",
    re.IGNORECASE,
)
SKIP_SCAN_PREFIXES = ("resources/prompts/", "resources/skills/")
DOC_SUFFIXES = {".md", ".rst", ".markdown"}
HTML_SUFFIXES = {".html", ".htm"}

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
INLINE_CODE = re.compile(r"`[^`]*`")
MD_INLINE_LINK = re.compile(r"!?\[([^\]]*)\]\(([^)]+)\)")
MD_REF_DEF = re.compile(r"^ {0,3}\[([^\]]+)\]:\s*(\S+)")
MD_REF_USE = re.compile(r"!?\[([^\]]+)\]\[([^\]]*)\]")
HTML_ATTR = re.compile(r"""(?:href|src)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
ATX_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
HTML_HEADING = re.compile(r"<h([1-6])\b[^>]*>(.*?)</h\1>", re.IGNORECASE | re.DOTALL)
HTML_ID = re.compile(r"""\b(?:id|name)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
SLUG_DROP = re.compile(r"[^\w\- ]+", re.UNICODE)
EXTERNAL_SCHEMES = ("http://", "https://", "mailto:", "tel:", "data:", "irc://")


@dataclass(frozen=True, order=True)
class Finding:
    kind: str
    file: str
    detail: str
    line: int = 0
    message: str = ""

    @property
    def fingerprint(self) -> str:
        return f"{self.kind}\t{self.file}\t{self.detail}"


def glob_to_regex(glob: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(glob):
        ch = glob[i]
        if ch == "*":
            if glob[i + 1 : i + 2] == "*":
                i += 1
                if glob[i + 1 : i + 2] == "/":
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


def github_slug(text: str) -> str:
    """Return the GitHub heading slug: lowercase, drop punctuation, spaces to hyphens."""
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]+\)", r"\1", text)
    text = text.replace("`", "")
    text = text.strip().lower()
    text = SLUG_DROP.sub("", text)
    return text.replace(" ", "-")


def _read_tsv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def tracked_files(root: Path) -> list[str]:
    git_dir = root / ".git"
    if git_dir.exists():
        proc = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0:
            files = [item for item in proc.stdout.decode("utf-8").split("\0") if item]
            if files:
                return files
    found: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        found.append(rel)
    return sorted(found)


def exclusion_globs(pattern: str) -> list[str]:
    head = pattern.split(" except ", 1)[0]
    globs: list[str] = []
    for part in re.split(r"\s+and\s+", head):
        token = part.strip()
        if not token:
            continue
        if any(mark in token for mark in ("*", "/", ".txt", ".webm", ".yml")):
            globs.append(token)
    return globs


def load_exclusions(root: Path) -> list[re.Pattern[str]]:
    rows = _read_tsv(root / EXCLUSIONS_TSV)
    compiled: list[re.Pattern[str]] = []
    for row in rows:
        for glob in exclusion_globs(row.get("pattern", "")):
            compiled.append(glob_to_regex(glob))
    return compiled


def is_excluded(path: str, exclusions: list[re.Pattern[str]]) -> bool:
    return any(pattern.match(path) for pattern in exclusions)


def is_documentation_candidate(path: str) -> bool:
    suffix = Path(path).suffix.lower()
    if suffix in DOC_SUFFIXES:
        return True
    if suffix in HTML_SUFFIXES and (path.startswith("website/") or path in {"website/index.html"}):
        return True
    if path.startswith(".github/ISSUE_TEMPLATE/") and suffix in {".yml", ".yaml"}:
        return True
    if path in {".github/pull_request_template.md", ".github/pull_request_review_template.md"}:
        return True
    return False


def _strip_fences(text: str) -> list[tuple[int, str]]:
    lines: list[tuple[int, str]] = []
    fence: str | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        match = FENCE.match(line)
        if match:
            mark = match.group(1)[0]
            if fence is None:
                fence = mark
            elif mark == fence:
                fence = None
            lines.append((number, ""))
            continue
        lines.append((number, "" if fence else line))
    return lines


def collect_anchors(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    text = path.read_text(encoding="utf-8", errors="replace")
    anchors: set[str] = set()
    counts: dict[str, int] = {}

    def add(slug: str) -> None:
        if not slug:
            return
        seen = counts.get(slug, 0)
        counts[slug] = seen + 1
        anchors.add(slug if seen == 0 else f"{slug}-{seen}")

    suffix = path.suffix.lower()
    source_lines = _strip_fences(text) if suffix in DOC_SUFFIXES else [
        (number, line) for number, line in enumerate(text.splitlines(), start=1)
    ]
    if suffix in DOC_SUFFIXES:
        for _, line in source_lines:
            match = ATX_HEADING.match(line)
            if match:
                add(github_slug(match.group(2)))
    for match in HTML_HEADING.finditer(text):
        add(github_slug(re.sub(r"<[^>]+>", "", match.group(2))))
    for match in HTML_ID.finditer(text):
        anchors.add(match.group(1))
    return anchors


def _clean_destination(raw: str) -> str:
    dest = raw.strip()
    if dest.startswith("<") and ">" in dest:
        dest = dest[1 : dest.find(">")]
    else:
        dest = dest.split()[0] if dest else dest
    return dest.strip()


def iter_links(text: str, markdown: bool) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    lines = _strip_fences(text) if markdown else [
        (number, line) for number, line in enumerate(text.splitlines(), start=1)
    ]
    refs: dict[str, str] = {}
    prepared: list[tuple[int, str]] = []
    for number, line in lines:
        visible = INLINE_CODE.sub("", line) if markdown else line
        prepared.append((number, visible))
        if markdown:
            ref = MD_REF_DEF.match(visible)
            if ref:
                refs[ref.group(1).strip().lower()] = _clean_destination(ref.group(2))
    for number, visible in prepared:
        if markdown:
            for match in MD_INLINE_LINK.finditer(visible):
                found.append((number, _clean_destination(match.group(2))))
            for match in MD_REF_USE.finditer(visible):
                label = (match.group(2) or match.group(1)).strip().lower()
                if label in refs:
                    found.append((number, refs[label]))
            if MD_REF_DEF.match(visible):
                found.append((number, _clean_destination(MD_REF_DEF.match(visible).group(2))))
        for match in HTML_ATTR.finditer(visible):
            found.append((number, match.group(1).strip()))
    return found


def _is_external(dest: str) -> bool:
    if dest.startswith("//"):
        return True
    return bool(urlparse(dest).scheme)


def resolve_target(root: Path, source: str, dest: str) -> tuple[str | None, str, str]:
    """Return (repo-relative path or None, fragment, error)."""
    parsed = urlparse(dest)
    fragment = unquote(parsed.fragment) if parsed.fragment else ""
    target = unquote(parsed.path)
    if dest.startswith("#"):
        return source, fragment or unquote(dest[1:]), ""
    if not target:
        return source, fragment, ""
    source_path = root / source
    resolved = (root / target.lstrip("/")).resolve() if target.startswith("/") else (source_path.parent / target).resolve()
    try:
        relative = resolved.relative_to(root.resolve()).as_posix()
    except ValueError:
        return None, fragment, "escapes the repository"
    return relative, fragment, ""


def target_exists(root: Path, relative: str, tracked: set[str]) -> bool:
    path = root / relative
    if path.exists() or relative in tracked:
        return True
    prefix = relative.rstrip("/") + "/"
    return any(item.startswith(prefix) for item in tracked)


def scan_links(root: Path, files: list[str], documents: set[str]) -> list[Finding]:
    findings: list[Finding] = []
    tracked = set(files)
    anchor_cache: dict[str, set[str]] = {}

    def anchors_for(relative: str) -> set[str]:
        if relative not in anchor_cache:
            anchor_cache[relative] = collect_anchors(root / relative)
        return anchor_cache[relative]

    scan_paths = []
    for path in files:
        if path.startswith(SKIP_SCAN_PREFIXES):
            continue
        suffix = Path(path).suffix.lower()
        if suffix in DOC_SUFFIXES or (suffix in HTML_SUFFIXES and path in documents):
            scan_paths.append(path)

    for source in scan_paths:
        source_path = root / source
        if not source_path.is_file():
            continue
        text = source_path.read_text(encoding="utf-8", errors="replace")
        markdown = source_path.suffix.lower() in DOC_SUFFIXES
        for line, dest in iter_links(text, markdown):
            if not dest or _is_external(dest) or dest.startswith("{"):
                continue
            relative, fragment, error = resolve_target(root, source, dest)
            if error or relative is None:
                findings.append(Finding(
                    "broken_link", source, dest, line,
                    f"relative link {dest!r} {error or 'could not be resolved'}",
                ))
                continue
            if not dest.startswith("#") and urlparse(dest).path:
                if not target_exists(root, relative, tracked):
                    findings.append(Finding(
                        "broken_link", source, dest, line,
                        f"relative link {dest!r} does not resolve to a tracked path",
                    ))
                    continue
            if fragment and Path(relative).suffix.lower() in DOC_SUFFIXES | HTML_SUFFIXES:
                if fragment not in anchors_for(relative) and f"user-content-{fragment}" not in anchors_for(relative):
                    findings.append(Finding(
                        "missing_anchor", source, dest, line,
                        f"heading anchor {fragment!r} is missing in {relative}",
                    ))
    return findings


def scan_inventory(root: Path, files: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    tracked = set(files)
    documents = _read_tsv(root / DOCUMENTS_TSV)
    runtime = _read_tsv(root / RUNTIME_TSV)
    coverage = _read_tsv(root / COVERAGE_TSV)
    exclusions = load_exclusions(root)
    documented = {row.get("path", "") for row in documents if row.get("path")}
    runtime_paths = {row.get("path", "") for row in runtime if row.get("path")}
    coverage_paths = {row.get("path", "") for row in coverage if row.get("path")}

    if not (root / DOCUMENTS_TSV).is_file():
        findings.append(Finding(
            "stale_inventory", DOCUMENTS_TSV, DOCUMENTS_TSV, 0,
            "documents.tsv is missing",
        ))
        return findings

    for row in documents:
        path = row.get("path", "")
        destination = row.get("current_destination", "") or path
        if path and path not in tracked:
            findings.append(Finding(
                "stale_inventory", DOCUMENTS_TSV, path, 0,
                f"documents.tsv path {path} is not a tracked file",
            ))
        if destination and destination not in tracked and not (root / destination).exists():
            findings.append(Finding(
                "stale_inventory", DOCUMENTS_TSV, destination, 0,
                f"documents.tsv current_destination {destination} is missing",
            ))
    for row in runtime:
        path = row.get("path", "")
        if path and path not in tracked:
            findings.append(Finding(
                "stale_inventory", RUNTIME_TSV, path, 0,
                f"runtime-generated-licenses.tsv path {path} is not a tracked file",
            ))
    for row in coverage:
        path = row.get("path", "")
        if path and path not in tracked:
            findings.append(Finding(
                "stale_inventory", COVERAGE_TSV, path, 0,
                f"coverage.tsv path {path} is not a tracked file",
            ))

    accounted = documented | runtime_paths
    for path in files:
        if not is_documentation_candidate(path):
            continue
        if path in accounted or is_excluded(path, exclusions):
            continue
        findings.append(Finding(
            "unindexed_document", path, path, 0,
            f"{path} is a tracked documentation file missing from the inventory",
        ))
    # Coverage rows that vanished are already reported. New non-doc files are
    # outside this documentation-candidate check.
    _ = coverage_paths
    return findings


def scan_archive_navigation(root: Path, files: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    tracked = set(files)
    for source in ACTIVE_NAVIGATION:
        path = root / source
        if source not in tracked or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        raw_lines = text.splitlines()
        markdown = path.suffix.lower() in DOC_SUFFIXES
        for line, dest in iter_links(text, markdown):
            if not dest or _is_external(dest) or dest.startswith("#"):
                continue
            relative, _, error = resolve_target(root, source, dest)
            if error or relative is None:
                continue
            if relative != "docs/archive" and not relative.startswith(ARCHIVE_PREFIX):
                continue
            start = max(0, line - 2)
            end = min(len(raw_lines), line + 1)
            window = "\n".join(raw_lines[start:end])
            prose = MD_INLINE_LINK.sub(r"\1", window)
            prose = HTML_ATTR.sub("", prose)
            prose = prose.replace(relative, "").replace(dest, "")
            if ARCHIVE_LABEL.search(prose):
                continue
            findings.append(Finding(
                "unlabeled_archive_nav", source, dest, line,
                f"active navigation links to {relative} without a historical or archive label",
            ))
    return findings


def collect_findings(root: Path) -> list[Finding]:
    files = tracked_files(root)
    documents = {row.get("path", "") for row in _read_tsv(root / DOCUMENTS_TSV) if row.get("path")}
    findings = []
    findings.extend(scan_links(root, files, documents))
    findings.extend(scan_inventory(root, files))
    findings.extend(scan_archive_navigation(root, files))
    unique: dict[str, Finding] = {}
    for finding in findings:
        unique.setdefault(finding.fingerprint, finding)
    return sorted(unique.values())


def load_baseline_payload(text: str) -> set[str]:
    data = json.loads(text)
    fingerprints: set[str] = set()
    for row in data.get("findings", []):
        fingerprints.add(f"{row['kind']}\t{row['file']}\t{row['detail']}")
    return fingerprints


def load_local_baseline(root: Path) -> set[str] | None:
    path = root / BASELINE_PATH
    if not path.is_file():
        return None
    return load_baseline_payload(path.read_text(encoding="utf-8"))


def load_trusted_baseline(root: Path, base_ref: str) -> tuple[set[str] | None, str]:
    proc = subprocess.run(
        ["git", "show", f"{base_ref}:{BASELINE_PATH}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None, f"trusted baseline {BASELINE_PATH} is absent on {base_ref}"
    return load_baseline_payload(proc.stdout), f"trusted baseline from {base_ref}"


def write_baseline(root: Path, findings: list[Finding], reviewed_commit: str = "") -> None:
    payload = {
        "_comment": (
            "Generated by scripts/check_docs.py --write-baseline. "
            "Each row is a pre-existing documentation-drift finding. "
            "After repairing a finding, run python scripts/check_docs.py --update-baseline "
            "so the baseline shrinks. Do not add new rows to hide fresh drift."
        ),
        "reviewed_commit": reviewed_commit,
        "findings": [
            {"kind": item.kind, "file": item.file, "detail": item.detail}
            for item in findings
        ],
    }
    path = root / BASELINE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def evaluate(
    findings: list[Finding],
    local: set[str] | None,
    trusted: set[str] | None,
) -> tuple[list[Finding], list[str], list[str]]:
    allowed = set(local or [])
    if trusted is not None:
        allowed &= trusted
    current = {item.fingerprint: item for item in findings}
    new = [current[key] for key in sorted(current) if key not in allowed]
    stale = sorted((local or set()) - set(current))
    extra_local = sorted((local or set()) - (trusted or local or set())) if trusted is not None else []
    return new, stale, extra_local


def _print_findings(title: str, findings: list[Finding]) -> None:
    if not findings:
        return
    print(title)
    for item in findings:
        location = f"{item.file}:{item.line}" if item.line else item.file
        print(f"  {item.kind}: {location}: {item.message or item.detail}")


def main(argv: list[str] | None = None, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-ref", help="git ref whose committed baseline is trusted")
    parser.add_argument("--write-baseline", action="store_true", help="record current findings")
    parser.add_argument("--update-baseline", action="store_true", help="shrink the baseline after repairs")
    parser.add_argument("--list", action="store_true", help="print every current finding")
    parser.add_argument("--reviewed-commit", default="", help="commit recorded in a written baseline")
    args = parser.parse_args(argv)

    findings = collect_findings(root)
    if args.list:
        _print_findings("Current documentation-drift findings:", findings)
        print(f"{len(findings)} finding(s)")

    if args.write_baseline or args.update_baseline:
        local = load_local_baseline(root) or set()
        current = {item.fingerprint for item in findings}
        if args.update_baseline and current - local:
            _print_findings("FAIL new findings must be fixed before the baseline can shrink:", [
                item for item in findings if item.fingerprint not in local
            ])
            return 1
        write_baseline(root, findings, args.reviewed_commit)
        print(f"wrote {BASELINE_PATH} ({len(findings)} finding(s))")
        return 0

    local = load_local_baseline(root)
    trusted = None
    if args.base_ref:
        trusted, source = load_trusted_baseline(root, args.base_ref)
        print(source if trusted is not None else f"note: {source}; using the working-tree baseline only")
    new, stale, extra_local = evaluate(findings, local, trusted)
    if new:
        _print_findings("FAIL new documentation drift:", new)
    if stale:
        print("FAIL baseline lists findings that no longer occur; shrink it with --update-baseline:")
        for item in stale:
            print(f"  {item}")
    if extra_local:
        print("FAIL working-tree baseline adds findings that are absent from the trusted base:")
        for item in extra_local:
            print(f"  {item}")
    if new or stale or extra_local:
        return 1
    baseline_count = len(local or [])
    print(f"OK ({len(findings)} baselined finding(s); baseline {baseline_count})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
