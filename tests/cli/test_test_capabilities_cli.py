"""scripts/test-capabilities: the preflight and inventory of #308 slice A.

Probe results are classified from real child processes. Profile judgments use a
stand-in host, so that a limited host can be described without changing any
sandbox. The real probes at the end need an unrestricted or isolated host.
"""
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers.cli_loader import load_script

cli = load_script("test-capabilities")

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "test-capabilities"
CATALOG, DIGEST = cli.load_catalog()


def _probe(body: str, timeout: float = 30, **options) -> dict:
    """Run ``probe()`` through the real report line, in a real child."""
    child = (
        f"import sys; sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
        "import capability_probe\n"
        f"def probe():\n    {body}\n"
        "raise SystemExit(capability_probe.report(probe))\n"
    )
    return cli.run_child([sys.executable, "-I", "-c", child], timeout, env={}, cwd=ROOT, **options)


def _raw(code: str, timeout: float = 30, **options) -> dict:
    return cli.run_child([sys.executable, "-I", "-c", code], timeout, env={}, cwd=ROOT, **options)


@pytest.mark.parametrize(
    "body, status, availability, raw_exit",
    [
        ("return {'answer': 42}", "available", "available", 0),
        ("raise PermissionError(1, 'Operation not permitted')", "permission_denied", "unavailable", 1),
        ("import no_such_module_308", "absent", "unavailable", 1),
        # A read-only host raises this for "no writable temporary directory".
        ("raise FileNotFoundError(2, 'No usable temporary directory')", "failed", "unavailable", 1),
        ("raise AssertionError()", "failed", "unavailable", 1),
    ],
)
def test_a_probe_report_is_classified_and_keeps_the_raw_exit(body, status, availability, raw_exit):
    check = _probe(body)

    assert (check["status"], check["availability"], check["raw_exit"]) == (status, availability, raw_exit)


def test_an_error_message_never_leaves_the_probe():
    check = _probe("raise RuntimeError('postgresql://admin:hunter2@db.example/prod')")

    assert check["error"] == {"type": "RuntimeError", "errno": None, "hint": None}
    assert "hunter2" not in json.dumps(check)


def test_a_probe_that_hangs_is_a_timeout_with_the_signal_that_ended_it():
    check = _raw("import signal; signal.pause()", timeout=0.5)

    assert (check["status"], check["availability"], check["raw_exit"]) == ("timeout", "unavailable", -9)


@pytest.mark.parametrize(
    "code, raw_exit",
    [("raise SystemExit(3)", 3), ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)", -9)],
)
def test_a_probe_without_a_report_is_unknown_not_unavailable(code, raw_exit):
    check = _raw(code)

    assert (check["status"], check["availability"], check["raw_exit"]) == ("unknown", "unknown", raw_exit)


def test_success_followed_by_a_failing_exit_is_not_available():
    check = _raw(
        f"print({cli.REPORT_MARKER!r} + '{{\"ok\": true, \"facts\": {{}}}}'); raise SystemExit(5)"
    )

    assert (check["availability"], check["raw_exit"]) == ("unavailable", 5)


def test_a_missing_executable_is_absent():
    check = cli.run_child(["/no/such/executable-308"], 5, env={}, cwd=ROOT)

    assert (check["status"], check["raw_exit"]) == ("absent", None)


@pytest.mark.parametrize(
    "message, status", [("Operation not permitted", "permission_denied"), ("broken", "failed")]
)
def test_an_exit_only_probe_is_judged_by_its_status(message, status):
    check = _raw(f"import sys; sys.exit({message!r})", exit_only=True)

    assert (check["status"], check["raw_exit"]) == (status, 1)


def test_a_timed_out_probe_leaves_no_process_behind(tmp_path):
    record = tmp_path / "grandchild"
    code = (
        "import pathlib, signal, subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import signal; signal.pause()'])\n"
        f"pathlib.Path({str(record)!r}).write_text(str(child.pid))\n"
        "signal.pause()\n"
    )
    try:
        # Long enough for the interpreter to start its own child on a busy runner.
        assert _raw(code, timeout=5)["status"] == "timeout"

        state = Path("/proc") / record.read_text() / "status"
        waited = subprocess.run(
            [sys.executable, "-c",
             "import pathlib, threading\n"
             f"path = pathlib.Path({str(state)!r})\n"
             "while True:\n"
             "    try:\n"
             "        if 'State:\\tZ' in path.read_text(): break\n"
             "    except (FileNotFoundError, ProcessLookupError): break\n"
             "    threading.Event().wait(0.05)\n"],
            timeout=30,
        )
        assert waited.returncode == 0
    finally:
        # Only if the assertion above failed is it still there.
        if record.exists():
            try:
                os.kill(int(record.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


# Profile judgments, on a stand-in host


class _Host:
    """Every tool installed; each probe succeeds unless a test says otherwise."""

    python, node, bwrap = "/usr/bin/python3", "/usr/bin/node", "/usr/bin/bwrap"

    def __init__(self, observed="outer", **statuses):
        self.runner = {"observed": observed, "signals": {}}
        self.statuses = statuses
        if observed != "isolated":
            self.statuses.setdefault("runner_isolated", "failed")

    def check(self, probe, timeout):
        return cli.outcome(self.statuses.get(probe, "available"), raw_exit=0)


def _preflight(host, profile="restricted", require=(), intended_runner=None):
    return cli.preflight(CATALOG, DIGEST, host, profile=profile, require=list(require),
                         intended_runner=intended_runner, timeout=None)


def test_installed_tools_with_blocked_loopback_are_unavailable_infrastructure():
    report = _preflight(_Host(loopback_http="permission_denied"))

    assert report["result"]["exit_code"] == cli.EXIT_UNAVAILABLE == 20
    assert report["result"]["unavailable"] == ["net.loopback_http"]
    assert report["checks"]["process.node_child"]["availability"] == "available"
    assert "_serve_test_static" in cli.summarize(report)


def test_blocked_unix_and_thread_routes_matter_only_to_the_work_that_needs_them():
    host = _Host(unix_socketpair="permission_denied", asgi_thread="timeout")

    assert _preflight(host)["result"]["exit_code"] == cli.EXIT_READY
    report = _preflight(host, require=["asgi.thread_route", "ipc.unix_socketpair"])
    assert report["result"]["exit_code"] == cli.EXIT_UNAVAILABLE
    assert report["result"]["unavailable"] == ["asgi.thread_route", "ipc.unix_socketpair"]


def test_a_required_browser_that_cannot_launch_is_not_ready():
    report = _preflight(_Host(browser_node="absent"), require=["browser.chromium.node"])

    assert report["result"]["exit_code"] == cli.EXIT_UNAVAILABLE


@pytest.mark.parametrize(
    "host, require",
    [(_Host(), ["gpu.unheard_of"]), (_Host(sqlite_file="unknown"), [])],
)
def test_unknown_is_neither_ready_nor_unavailable(host, require):
    report = _preflight(host, require=require)

    assert report["result"]["exit_code"] == cli.EXIT_UNKNOWN == 21
    assert report["result"]["status"] == "unknown"
    assert report["result"]["unavailable"] == []


def test_the_hosted_profile_cannot_be_passed_by_a_preflight():
    report = _preflight(_Host(observed="isolated"), profile="hosted-full")

    assert report["result"]["exit_code"] == cli.EXIT_UNKNOWN
    assert report["result"]["unknown"] == ["profile.execution"]


def test_local_integration_does_not_fall_back_to_the_outer_host():
    outer = _preflight(_Host(), profile="local-integration")
    inside = _preflight(_Host(observed="isolated"), profile="local-integration", intended_runner="isolated")

    assert outer["result"]["unavailable"] == ["runner.isolated"]
    assert "scripts/test-isolated" in outer["result"]["next_step"]
    assert inside["result"]["exit_code"] == cli.EXIT_READY
    assert inside["runner"] == {"intended": "isolated", "observed": "isolated", "signals": {}}


def test_a_runner_other_than_the_intended_one_is_not_ready():
    report = _preflight(_Host(), intended_runner="isolated")

    assert report["result"]["unavailable"] == ["runner.intended"]


def test_the_same_host_gives_the_same_report():
    first, second = (_preflight(_Host(browser_python="failed")) for _ in range(2))

    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert first["schema_version"] == 1
    assert first["catalog"] == {"version": CATALOG["catalog_version"], "sha256": DIGEST}


def test_reports_carry_no_credentials_or_home_directory(monkeypatch, tmp_path):
    secret = "postgresql+psycopg2://admin:hunter2@db.example/prod"
    monkeypatch.setenv("ODYSSEUS_TEST_PG_URL", secret)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-hunter2")
    monkeypatch.setenv("HOME", str(tmp_path))
    real = cli.Host(python=sys.executable, node=None)

    # A server that scripts/with-test-postgres did not start is never contacted.
    assert real.check("postgres", 5)["status"] == "not_tested"
    inherited = cli.run_child(
        [sys.executable, "-I", "-c",
         "import os, sys; sys.exit(any(k in os.environ for k in ('ODYSSEUS_TEST_PG_URL', 'OPENAI_API_KEY')))"],
        30, env=real.environment, cwd=ROOT, exit_only=True,
    )
    assert inherited["raw_exit"] == 0

    host = _Host()
    host.python = str(tmp_path / "venv" / "bin" / "python")
    text = json.dumps(_preflight(host))
    assert "hunter2" not in text
    assert str(tmp_path) not in text
    assert "~/venv/bin/python" in text


# The catalog and the real host


def test_the_catalog_names_only_probes_and_capabilities_that_exist():
    probes = load_script("capability_probe.py").PROBES
    parent_probes = {"node_child", "browser_node", "bwrap_pid", "runner_isolated"}
    names = set(CATALOG["capabilities"])

    assert {c["probe"] for c in CATALOG["capabilities"].values()} == set(probes) | parent_probes
    assert all(c["timeout_seconds"] > 0 for c in CATALOG["capabilities"].values())
    for profile in CATALOG["profiles"].values():
        assert set(profile["required"]) <= names
    assert {s["capability"] for s in CATALOG["inventory_signals"].values()} <= names


def test_the_catalog_states_the_fixtures_every_item_still_depends_on(request):
    """When slice B stops activating a server for every test, this entry goes."""
    for requirement in CATALOG["suite_requirements"]:
        assert requirement["fixture"] in request.fixturenames


# Hosted CI runs these inside scripts/test-isolated. A host that cannot pass one
# lacks that capability, which the suite's in-process and server tests also need.
@pytest.mark.parametrize("probe", [
    "pytest_import", "sqlite_file", "python_child", "async_loop", "async_thread",
    "asgi_async", "asgi_thread", "asgi_testclient",
    "unix_socketpair", "unix_listener", "loopback_http",
])
def test_real_python_probes_succeed_on_a_capable_host(probe):
    check = cli.Host(python=sys.executable, node=None).check(probe, 30)

    assert check["status"] == "available", check


def test_a_real_missing_browser_is_reported_absent(monkeypatch, tmp_path):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))

    check = cli.Host(python=sys.executable, node=None).check("browser_python", 60)

    assert check["status"] == "absent", check


def test_the_command_writes_its_report_and_exit_status(tmp_path):
    output = tmp_path / "preflight.json"
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "preflight", "--python", "/no/python-308", "--node", "/no/node-308",
         "--output", str(output)],
        capture_output=True, text=True, timeout=120,
    )

    report = json.loads(output.read_text())
    assert done.returncode == report["result"]["exit_code"] == 20
    assert report["checks"]["runtime.pytest"]["status"] == "absent"
    assert "UNAVAILABLE" in done.stderr
    assert done.stdout == ""


# Inventory


def test_static_inventory_follows_helpers_to_their_wrappers(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "conftest.py").write_text(
        "import pytest\n@pytest.fixture(scope='session', autouse=True)\ndef served(tmp_path_factory):\n    pass\n"
    )
    (tests / "inner.mjs").write_text("process.env.ODYSSEUS_TEST_STATIC_ORIGIN\n")
    (tests / "outer.mjs").write_text("import './inner.mjs'\n")
    (tests / "test_wrapper.py").write_text("SCRIPT = 'outer.mjs'\n")
    (tests / "test_plain.py").write_text("def test_plain():\n    pass\n")

    inventory = cli.static_inventory(CATALOG, tmp_path)

    assert inventory["file_source"] == "filesystem"
    assert inventory["fixtures"] == [{
        "file": "tests/conftest.py", "name": "served", "scope": "session", "autouse": True,
        "requests": ["tmp_path_factory"],
    }]
    assert inventory["signals"]["static_origin"]["direct"] == ["tests/inner.mjs"]
    assert inventory["signals"]["static_origin"]["via_helper"] == {
        "tests/outer.mjs": "tests/inner.mjs",
        "tests/test_wrapper.py": "tests/outer.mjs",
    }


def _project(tmp_path: Path, test_source: str) -> Path:
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "conftest.py").write_text(
        "import pytest\n@pytest.fixture(autouse=True)\ndef everywhere():\n    pass\n"
    )
    (tmp_path / "test_sample.py").write_text(test_source)
    return tmp_path


def test_collection_inventory_reads_closures_and_runs_nothing(tmp_path):
    marker = tmp_path / "ran"
    project = _project(
        tmp_path,
        f"import pathlib\ndef test_one():\n    pathlib.Path({str(marker)!r}).touch()\n"
        "def test_two(tmp_path):\n    pass\n",
    )

    code, observed = cli.collect_fixtures(sys.executable, [], project)

    assert (code, observed["items"], observed["files"]) == (0, 2, 1)
    by_name = {f["name"]: f for f in observed["fixtures"].values()}
    assert (by_name["everywhere"]["items"], by_name["everywhere"]["autouse"]) == (2, True)
    assert (by_name["tmp_path"]["items"], by_name["tmp_path"]["autouse"]) == (1, False)
    assert not marker.exists()


def test_a_failed_collection_keeps_pytests_exit_status(tmp_path):
    code, _ = cli.collect_fixtures(sys.executable, [], _project(tmp_path, "import no_such_module_308\n"))

    assert code == pytest.ExitCode.INTERRUPTED
    assert not os.path.exists(tmp_path / "ran")
