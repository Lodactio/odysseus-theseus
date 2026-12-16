"""Behaviour of scripts/rules_for.py on small fixture repositories."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from scripts import rules_for as rf

RULE = """\
    ---
    title: Route rules
    when: Before changing a route.
    paths:
      - routes/**/*.py
      - "app.py"
    ---

    # Route rules
    """

TOPIC = """\
    ---
    title: Naming
    when: Before naming anything.
    paths: []
    ---
    """


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    _write(tmp_path, f"{rf.RULES_DIR}/routes.md", RULE)
    _write(tmp_path, f"{rf.RULES_DIR}/naming.md", TOPIC)
    _write(tmp_path, "routes/sub/x_routes.py", "")
    _write(tmp_path, "app.py", "")
    return tmp_path


@pytest.mark.parametrize(
    ("glob", "path", "expected"),
    [
        ("routes/**/*.py", "routes/x.py", True),
        ("routes/**/*.py", "routes/a/b/x.py", True),
        ("routes/*.py", "routes/a/x.py", False),
        ("docs/**", "docs/a/b.md", True),
        ("app.py", "app.py", True),
        ("app.py", "xapp.py", False),
        ("tests/test_?.py", "tests/test_a.py", True),
    ],
)
def test_glob_semantics(glob: str, path: str, expected: bool) -> None:
    assert bool(rf.glob_to_regex(glob).match(path)) is expected


def test_front_matter_parses_scalars_lists_and_topics(repo: Path) -> None:
    rules, errors = rf.load_rules(repo)
    assert errors == []
    by_title = {r.title: r for r in rules}
    assert by_title["Route rules"].globs == ("routes/**/*.py", "app.py")
    assert by_title["Naming"].topic


@pytest.mark.parametrize(
    "text",
    [
        "# no front matter\n",
        "---\ntitle: x\nwhen: y\n",  # not closed
        "---\ntitle: x\npaths: []\n---\n",  # no when
        "---\ntitle: x\nwhen: y\npaths: app.py\n---\n",  # paths not a list
        "---\ntitle: x\nwhen: y\npaths:\n  - /abs/path\n---\n",
    ],
)
def test_invalid_front_matter_is_reported(tmp_path: Path, text: str) -> None:
    _write(tmp_path, f"{rf.RULES_DIR}/bad.md", text)
    rules, errors = rf.load_rules(tmp_path)
    assert rules == []
    assert len(errors) == 1 and errors[0].startswith(f"{rf.RULES_DIR}/bad.md")


def test_lookup_lists_matching_rules_and_topics(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert rf.main(["./routes/sub/x_routes.py", "README.md"], root=repo) == 0
    out = capsys.readouterr().out
    assert f"{rf.RULES_DIR}/routes.md: Route rules" in out
    assert "matches: routes/sub/x_routes.py" in out
    assert f"topic rules (check 'when'): {rf.RULES_DIR}/naming.md" in out


def test_lookup_with_no_match(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert rf.main(["README.md"], root=repo) == 0
    assert "no path-scoped rules match" in capsys.readouterr().out


def test_check_requires_current_index(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert rf.main(["--check"], root=repo) == 1
    assert "INDEX.md is missing" in capsys.readouterr().out
    assert rf.main(["--write-index"], root=repo) == 0
    assert rf.main(["--check"], root=repo) == 0

    _write(repo, f"{rf.RULES_DIR}/routes.md", RULE.replace("Before changing a route.", "Before any route edit."))
    assert rf.main(["--check"], root=repo) == 1
    assert "INDEX.md is stale" in capsys.readouterr().out


def test_check_fails_on_dead_glob(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "app.py").unlink()
    rf.main(["--write-index"], root=repo)
    assert rf.main(["--check"], root=repo) == 1
    assert "glob 'app.py' matches no tracked file" in capsys.readouterr().out


def test_index_lists_rules_paths_and_topics(repo: Path) -> None:
    rules, _ = rf.load_rules(repo)
    index = rf.render_index(rules)
    assert "| [Route rules](routes.md) | Before changing a route. |" in index
    assert "| `routes/**/*.py` | [Route rules](routes.md) |" in index
    assert "- [Naming](naming.md)" in index
