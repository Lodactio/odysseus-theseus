"""Behaviour of scripts/check_docs.py on small fixture repositories."""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

import pytest

from scripts import check_docs as cd


DOCUMENTS_HEADER = (
    "path\ttopic\taudience\torigin\tpurpose\tstatus\tplan_adoption\tplan_delivery\t"
    "evidence\tproposed_action\tcurrent_destination\tinbound_count\tinbound_refs\t"
    "path_constraints\tmisleading_entry\tunresolved_claim\tpath_dependency\tnotes\n"
)
RUNTIME_HEADER = (
    "path\tcategory\torigin\tpurpose\tstatus\tevidence\tproposed_action\t"
    "current_destination\tpath_constraints\tnotes\n"
)
COVERAGE_HEADER = "path\tdisposition\treason\n"
EXCLUSIONS_HEADER = "pattern\treason\ttracked_count\texample_paths\n"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")


def _inventory_row(path: str) -> str:
    return (
        f"{path}\ttopic\taudience\tTheseus\toperating guidance\tcurrent\t\t\t"
        f"fixture\tkeep\t{path}\t0\t\t\tno\tno\tno\tfixture\n"
    )


def _seed_inventory(root: Path, documents: list[str], extra_coverage: list[str] | None = None) -> None:
    docs = "".join(_inventory_row(path) for path in documents)
    _write(root, cd.DOCUMENTS_TSV, DOCUMENTS_HEADER + docs)
    _write(root, cd.RUNTIME_TSV, RUNTIME_HEADER)
    coverage_paths = list(documents) + [
        cd.DOCUMENTS_TSV,
        cd.RUNTIME_TSV,
        cd.COVERAGE_TSV,
        cd.EXCLUSIONS_TSV,
    ]
    if extra_coverage:
        coverage_paths.extend(extra_coverage)
    coverage = "".join(f"{path}\tinventoried_document\tfixture\n" for path in coverage_paths)
    _write(root, cd.COVERAGE_TSV, COVERAGE_HEADER + coverage)
    _write(
        root,
        cd.EXCLUSIONS_TSV,
        EXCLUSIONS_HEADER
        + "tests/** except inventoried tests/*.md\tProduct test source\t1\ttests/test_example.py\n",
    )


def _base_repo(root: Path) -> None:
    _write(root, "README.md", """\
        # Home

        See [guide](docs/guide.md) and [section](docs/guide.md#install).
        """)
    _write(root, "docs/guide.md", """\
        # Guide

        ## Install

        Back to [home](../README.md#home).
        """)
    _write(root, "docs/README.md", """\
        # Docs

        Archived upstream plans live in the [archive](archive/upstream/plans/README.md).
        """)
    _write(root, "docs/theseus/README.md", """\
        # Theseus

        Inherited plans are [archived](../archive/upstream/plans/README.md).
        """)
    _write(root, "AGENTS.md", """\
        # Agents

        Inherited upstream plans live in [the archive](docs/archive/upstream/plans/README.md).
        """)
    _write(root, "CONTRIBUTING.md", """\
        # Contributing

        See [docs](docs/README.md).
        """)
    _write(root, "docs/archive/upstream/plans/README.md", """\
        # Archived upstream plans

        Historical records only.
        """)
    documents = [
        "README.md",
        "docs/guide.md",
        "docs/README.md",
        "docs/theseus/README.md",
        "AGENTS.md",
        "CONTRIBUTING.md",
        "docs/archive/upstream/plans/README.md",
    ]
    _seed_inventory(root, documents)


def _kinds(findings: list[cd.Finding]) -> set[str]:
    return {item.kind for item in findings}


def test_clean_fixture_has_no_findings(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    assert cd.collect_findings(tmp_path) == []
    cd.write_baseline(tmp_path, [])
    assert cd.main([], root=tmp_path) == 0


def test_broken_relative_link_is_reported(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    _write(tmp_path, "docs/guide.md", """\
        # Guide

        ## Install

        See [missing](no-such-file.md).
        """)
    findings = cd.collect_findings(tmp_path)
    assert any(item.kind == "broken_link" and item.detail == "no-such-file.md" for item in findings)


def test_missing_heading_anchor_is_reported(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    _write(tmp_path, "README.md", """\
        # Home

        See [missing](docs/guide.md#does-not-exist).
        """)
    findings = cd.collect_findings(tmp_path)
    assert any(item.kind == "missing_anchor" and "does-not-exist" in item.detail for item in findings)


def test_github_slug_keeps_double_hyphen_from_removed_punctuation(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    _write(tmp_path, "docs/guide.md", """\
        # Guide

        ## Native Linux / macOS

        Ready.
        """)
    _write(tmp_path, "README.md", """\
        # Home

        See [linux](docs/guide.md#native-linux--macos).
        """)
    assert cd.collect_findings(tmp_path) == []


def test_unindexed_document_is_reported(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    _write(tmp_path, "docs/new-guide.md", "# New guide\n")
    findings = cd.collect_findings(tmp_path)
    assert any(item.kind == "unindexed_document" and item.file == "docs/new-guide.md" for item in findings)


def test_excluded_fixture_markdown_is_not_unindexed(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    _write(tmp_path, "tests/fixture-note.md", "# Fixture\n\nExcluded test markdown.\n")
    findings = cd.collect_findings(tmp_path)
    assert not any(item.kind == "unindexed_document" for item in findings)


def test_stale_inventory_entry_after_moved_file(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    (tmp_path / "docs/guide.md").rename(tmp_path / "docs/moved-guide.md")
    findings = cd.collect_findings(tmp_path)
    kinds = _kinds(findings)
    assert "stale_inventory" in kinds
    assert "unindexed_document" in kinds
    assert "broken_link" in kinds
    assert any(item.kind == "stale_inventory" and item.detail == "docs/guide.md" for item in findings)
    assert any(item.kind == "unindexed_document" and item.file == "docs/moved-guide.md" for item in findings)


def test_unlabeled_archive_navigation_is_reported(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    _write(tmp_path, "docs/README.md", """\
        # Docs

        See [plans](archive/upstream/plans/README.md).
        """)
    findings = cd.collect_findings(tmp_path)
    assert any(item.kind == "unlabeled_archive_nav" and item.file == "docs/README.md" for item in findings)


def test_legitimate_historical_archive_link_passes(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    findings = cd.collect_findings(tmp_path)
    assert not any(item.kind == "unlabeled_archive_nav" for item in findings)


def test_embedded_html_link_is_checked(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    _write(tmp_path, "README.md", """\
        # Home

        <a href="docs/missing.md">missing</a>
        """)
    findings = cd.collect_findings(tmp_path)
    assert any(item.kind == "broken_link" and item.detail == "docs/missing.md" for item in findings)


def test_baseline_allows_recorded_findings_and_blocks_new_ones(tmp_path: Path) -> None:
    _base_repo(tmp_path)
    _write(tmp_path, "docs/guide.md", """\
        # Guide

        ## Install

        See [missing](no-such-file.md).
        """)
    findings = cd.collect_findings(tmp_path)
    cd.write_baseline(tmp_path, findings)
    assert cd.main([], root=tmp_path) == 0

    _write(tmp_path, "README.md", """\
        # Home

        See [guide](docs/guide.md) and [also missing](docs/absent.md).
        """)
    assert cd.main([], root=tmp_path) == 1


def test_stale_baseline_fails_until_shrunk(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _base_repo(tmp_path)
    _write(tmp_path, "docs/guide.md", """\
        # Guide

        ## Install

        See [missing](no-such-file.md).
        """)
    cd.write_baseline(tmp_path, cd.collect_findings(tmp_path))
    _write(tmp_path, "docs/guide.md", """\
        # Guide

        ## Install

        Repaired.
        """)
    assert cd.main([], root=tmp_path) == 1
    assert "no longer occur" in capsys.readouterr().out
    assert cd.main(["--update-baseline"], root=tmp_path) == 0
    assert cd.main([], root=tmp_path) == 0


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root, check=True, capture_output=True,
    )


def test_base_ref_rejects_a_raised_local_baseline(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _base_repo(tmp_path)
    cd.write_baseline(tmp_path, [])
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    _write(tmp_path, "docs/guide.md", """\
        # Guide

        ## Install

        See [missing](no-such-file.md).
        """)
    cd.write_baseline(tmp_path, cd.collect_findings(tmp_path))
    assert cd.main(["--base-ref", "HEAD"], root=tmp_path) == 1
    out = capsys.readouterr().out
    assert "trusted baseline from HEAD" in out
    assert "FAIL" in out


def test_repository_check_passes_with_committed_baseline() -> None:
    assert cd.main(["--list"], root=cd.REPO_ROOT) == 0
