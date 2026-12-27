"""The committed lists of Node tests and of pytest skips catch what they should."""
import json
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import quoteattr

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXECUTION = ROOT / ".github" / "scripts" / "check_test_execution.py"
SKIPS = ROOT / ".github" / "scripts" / "check_test_skips.py"


def run(script, *args, cwd):
    result = subprocess.run([sys.executable, script, *map(str, args)], cwd=cwd, capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr


def node_report(path, *names, suite=None):
    cases = "".join(f'<testcase name={quoteattr(name)} classname="test"/>' for name in names)
    inner = f"<testsuite name={quoteattr(suite)}>{cases}</testsuite>" if suite else cases
    path.write_text(f"<testsuites>{inner}</testsuites>", encoding="utf-8")
    return path


def inventory(path, tests, removed=None):
    path.write_text(json.dumps({"tests": tests, "removed": removed or {}}), encoding="utf-8")
    return path


# --- Node tests ---------------------------------------------------------------

def test_every_listed_node_test_ran(tmp_path):
    report = node_report(tmp_path / "r.xml", "a", "b", "b", suite="s")
    code, output = run(EXECUTION, report, "--inventory", inventory(tmp_path / "i.json", ["s > a", "s > b", "s > b"]), cwd=tmp_path)
    assert code == 0, output


@pytest.mark.parametrize("ran, listed, message", [
    (["a"], ["a", "gone"], "but not run:\n  - gone"),
    (["a", "new"], ["a"], "not listed"),
    (["a"], ["a", "a"], "but not run:\n  - a"),
], ids=["lost", "unlisted", "one of two with the same name lost"])
def test_a_difference_from_the_list_fails(tmp_path, ran, listed, message):
    code, output = run(EXECUTION, node_report(tmp_path / "r.xml", *ran), "--inventory",
                       inventory(tmp_path / "i.json", listed), cwd=tmp_path)
    assert code != 0
    assert message in output


@pytest.mark.parametrize("text", ["", "[]", '{"tests": [], "removed": {}}', '{"tests": ["a"]}',
                                  '{"tests": ["a"], "removed": {"b": " "}}'])
def test_an_unusable_list_fails(tmp_path, text):
    (tmp_path / "i.json").write_text(text, encoding="utf-8")
    code, _ = run(EXECUTION, node_report(tmp_path / "r.xml", "a"), "--inventory", "i.json", cwd=tmp_path)
    assert code != 0


def test_update_writes_what_ran_and_keeps_the_reasons(tmp_path):
    path = inventory(tmp_path / "i.json", ["old"], {"old": "merged into new"})
    code, output = run(EXECUTION, node_report(tmp_path / "r.xml", "new"), "--inventory", path, "--update", cwd=tmp_path)
    assert code == 0, output
    assert json.loads(path.read_text(encoding="utf-8")) == {"tests": ["new"], "removed": {"old": "merged into new"}}


@pytest.fixture
def repository(tmp_path):
    """A repository whose base commit lists the tests a, b and b."""
    def git(*command):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *command],
                       cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "before the list")
    git("tag", "without-list")
    inventory(tmp_path / "i.json", ["a", "b", "b"])
    git("add", "i.json")
    git("commit", "-q", "-m", "base")
    git("tag", "base")
    return tmp_path


@pytest.mark.parametrize("tests, removed, passes", [
    (["a", "b", "b", "new"], {}, True),
    (["a", "b"], {}, False),
    (["b", "b"], {}, False),
    (["b", "b"], {"b": "about another test"}, False),
    (["b", "b"], {"a": "the feature is gone"}, True),
], ids=["added", "duplicate removed", "removed", "reason for another", "reason given"])
def test_a_removal_needs_a_reason(repository, tests, removed, passes):
    inventory(repository / "i.json", tests, removed)
    code, output = run(EXECUTION, "--inventory", "i.json", "--base-ref", "base", cwd=repository)
    assert (code == 0) is passes, output


def test_the_reason_for_an_earlier_removal_does_not_count_again(repository):
    old = {"a": "removed last year, added again since"}
    inventory(repository / "i.json", ["a", "b"], old)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "x"],
                   cwd=repository, check=True)
    inventory(repository / "i.json", ["b"], old)
    assert run(EXECUTION, "--inventory", "i.json", "--base-ref", "HEAD", cwd=repository)[0] != 0
    inventory(repository / "i.json", ["b"], {"a": "removed for good"})
    assert run(EXECUTION, "--inventory", "i.json", "--base-ref", "HEAD", cwd=repository)[0] == 0


def test_the_base_must_be_readable(repository):
    assert run(EXECUTION, "--inventory", "i.json", "--base-ref", "without-list", cwd=repository)[0] == 0
    code, output = run(EXECUTION, "--inventory", "i.json", "--base-ref", "0" * 40, cwd=repository)
    assert code != 0
    assert "not available" in output


# --- pytest skips -------------------------------------------------------------

@pytest.fixture(scope="module")
def pytest_report(tmp_path_factory):
    """A report that pytest itself wrote, with every kind of skip."""
    folder = tmp_path_factory.mktemp("suite")
    (folder / "test_module.py").write_text("import pytest\npytest.importorskip('no_such_package')\n", encoding="utf-8")
    (folder / "test_classes.py").write_text("class TestA:\n    def test_a(self): pass\n", encoding="utf-8")
    (folder / "test_cases.py").write_text(
        "import pytest\n"
        "def test_runs(): pass\n"
        "@pytest.mark.parametrize('n', [1, 2])\n"
        "def test_skips(n):\n    if n == 2: pytest.skip('no tool')\n"
        "@pytest.mark.xfail\ndef test_expected_failure(): assert False\n", encoding="utf-8")
    report = folder / "report.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", folder,
                    f"--junitxml={report}", folder], cwd=folder, capture_output=True, check=True)
    return report


ALL_SKIPS = ["test_module", "test_cases::test_skips[2]", "test_cases::test_expected_failure"]


def check_skips(report, listed, tmp_path):
    path = tmp_path / "skips.json"
    path.write_text(json.dumps({"linux": {"a reason": listed}}), encoding="utf-8")
    return run(SKIPS, report, "--skips", path, "--platform", "linux", cwd=tmp_path)


def test_listed_skips_pass(pytest_report, tmp_path):
    code, output = check_skips(pytest_report, [*ALL_SKIPS, "test_in_another_shard::test_x"], tmp_path)
    assert code == 0, output


@pytest.mark.parametrize("missing", ALL_SKIPS)
def test_an_unlisted_skip_fails(pytest_report, tmp_path, missing):
    code, output = check_skips(pytest_report, [test for test in ALL_SKIPS if test != missing], tmp_path)
    assert code != 0
    assert f"skipped but not listed: {missing} (" in output


def test_a_listed_test_that_runs_fails(pytest_report, tmp_path):
    code, output = check_skips(pytest_report, [*ALL_SKIPS, "test_cases::test_runs"], tmp_path)
    assert code != 0
    assert "listed but it ran: test_cases::test_runs" in output


@pytest.mark.parametrize("module", ["test_cases", "test_classes"])
def test_a_module_listed_as_a_whole_that_runs_fails(pytest_report, tmp_path, module):
    code, output = check_skips(pytest_report, [*ALL_SKIPS, module], tmp_path)
    assert code != 0
    assert f"listed but it ran: {module}\n" in output


def test_a_report_without_tests_fails(tmp_path):
    (tmp_path / "r.xml").write_text("<testsuites/>", encoding="utf-8")
    code, output = check_skips(tmp_path / "r.xml", [], tmp_path)
    assert code != 0
    assert "No test ran" in output


def test_the_committed_skips_name_existing_files():
    """A list for a deleted file would never be noticed by a run."""
    for platform, groups in json.loads((ROOT / "tests" / "ci-skips.json").read_text(encoding="utf-8")).items():
        for tests in groups.values():
            for test in tests:
                module = test.split("::")[0]
                assert (ROOT / (module.replace(".", "/") + ".py")).is_file(), f"{platform}: {test}"
