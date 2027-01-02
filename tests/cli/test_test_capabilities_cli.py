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


PROC = Path("/proc")


def _still_running(pids: list[int], limit: float) -> list[int]:
    """Observe from outside, with a limit, which processes are neither gone nor a zombie.

    A state that cannot be read, as on a host without procfs and without
    ``ps``, does not count as ended.
    """
    observer = (
        "import json, os, pathlib, subprocess, sys, time\n"
        "proc, pids, deadline = pathlib.Path(sys.argv[1]), json.loads(sys.argv[2]), "
        "time.monotonic() + float(sys.argv[3])\n"
        "def ended(pid):\n"
        "    try: os.kill(pid, 0)\n"
        "    except ProcessLookupError: return True\n"
        "    try: return 'State:\\tZ' in (proc / str(pid) / 'status').read_text()\n"
        "    except (FileNotFoundError, ProcessLookupError):\n"
        "        return subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)],\n"
        "                              capture_output=True, text=True).stdout.startswith('Z')\n"
        "while True:\n"
        "    pids = [pid for pid in pids if not ended(pid)]\n"
        "    if not pids or time.monotonic() > deadline: break\n"
        "    time.sleep(0.05)\n"
        "print(json.dumps(pids))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", observer, str(PROC), json.dumps(pids), str(limit)],
        capture_output=True, text=True, timeout=limit + 60, check=True,
    )
    return json.loads(done.stdout)


def _assert_ends(*pids: int, limit: float = 30) -> None:
    left = _still_running(list(pids), limit)
    assert not left, f"still running: {left}"


def _end_recorded(record: Path) -> None:
    """Only if an assertion failed is the recorded process still there."""
    if record.exists():
        for pid in record.read_text().split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.parametrize("procfs", [True, False], ids=["procfs", "no-procfs"])
def test_the_observer_does_not_report_a_live_process_as_ended(monkeypatch, tmp_path, procfs):
    if not procfs:
        monkeypatch.setattr(sys.modules[__name__], "PROC", tmp_path / "no-procfs")
    sleeper = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    try:
        with pytest.raises(AssertionError, match="still running"):
            _assert_ends(sleeper.pid, limit=2)
        sleeper.kill()
        # Still unreaped here, so this is the zombie case.
        _assert_ends(sleeper.pid)
    finally:
        sleeper.kill()
        sleeper.wait()
    _assert_ends(sleeper.pid)


def test_a_child_that_leaves_the_process_group_is_not_ended(tmp_path):
    """The documented limit: the group is what gets signalled, not every descendant."""
    record = tmp_path / "grandchild"
    code = (
        "import pathlib, subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import signal; signal.pause()'], start_new_session=True)\n"
        f"pathlib.Path({str(record)!r}).write_text(str(child.pid))\n"
    )
    try:
        _raw(code)
        with pytest.raises(AssertionError, match="still running"):
            _assert_ends(int(record.read_text()), limit=2)
    finally:
        _end_recorded(record)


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
        _assert_ends(int(record.read_text()))
    finally:
        _end_recorded(record)


def test_a_host_without_waitid_still_ends_and_times_out_its_probes(monkeypatch):
    monkeypatch.delattr(cli.os, "waitid", raising=False)

    ended = _raw("raise SystemExit(3)")
    hung = _raw("import signal; signal.pause()", timeout=0.5)

    assert (ended["status"], ended["raw_exit"]) == ("unknown", 3)
    assert (hung["status"], hung["raw_exit"]) == ("timeout", -9)


@pytest.mark.skipif(not hasattr(os, "waitid"), reason="waiting without reaping needs os.waitid")
@pytest.mark.parametrize("code, timeout", [("pass", 30), ("import signal; signal.pause()", 0.5)])
def test_the_group_is_signalled_before_its_leader_is_reaped(monkeypatch, code, timeout):
    """A reaped leader's number, which is the group's, can pass to a new process."""
    reaped = []
    kill_group = cli._kill_group

    def observe(process):
        reaped.append(process.returncode)
        kill_group(process)

    monkeypatch.setattr(cli, "_kill_group", observe)
    _raw(code, timeout=timeout)

    assert reaped == [None]


@pytest.mark.parametrize(
    "first, second",
    [(signal.SIGTERM, signal.SIGTERM), (signal.SIGTERM, signal.SIGINT), (signal.SIGINT, signal.SIGINT)],
    ids=["term-term", "term-int", "int-int"],
)
def test_a_second_stop_signal_does_not_break_off_the_cleanup(tmp_path, first, second):
    """The real command, with the second signal sent at the moment it ends the probe's group."""
    record = tmp_path / "grandchild"
    hanging = tmp_path / "python"
    hanging.write_text(
        f"#!/bin/sh\nsleep 600 &\necho $! > '{record}.part' && mv '{record}.part' '{record}'\nwait\n"
    )
    hanging.chmod(0o755)
    harness = (
        "import os, runpy, signal, sys\n"
        "kill_group = os.killpg\n"
        "def interrupted(group, number):\n"
        f"    os.kill(os.getpid(), {int(second)})\n"
        "    kill_group(group, number)\n"
        "os.killpg = interrupted\n"
        f"sys.argv = [{str(SCRIPT)!r}, 'preflight', '--python', {str(hanging)!r}, '--timeout', '300']\n"
        f"runpy.run_path({str(SCRIPT)!r}, run_name='__main__')\n"
    )
    command = subprocess.Popen(
        [sys.executable, "-c", harness], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=ROOT
    )
    try:
        started = subprocess.run(
            [sys.executable, "-c",
             "import pathlib, threading\n"
             f"while not pathlib.Path({str(record)!r}).exists(): threading.Event().wait(0.05)\n"],
            timeout=60,
        )
        assert started.returncode == 0

        command.send_signal(first)

        code = command.wait(timeout=60)
        _assert_ends(int(record.read_text()))
        assert code == 128 + first
    finally:
        command.kill()
        command.wait()
        _end_recorded(record)


# Starts a sleeper in its group and records both numbers, for a probe or for pytest.
_HANG = "wait"
_LEAVE = "exit 0"


def _fake_python(tmp_path: Path, record: Path, ending: str) -> Path:
    fake = tmp_path / "python"
    fake.write_text(
        f"#!/bin/sh\nsleep 600 &\necho $$ $! > '{record}.part' && mv '{record}.part' '{record}'\n{ending}\n"
    )
    fake.chmod(0o755)
    return fake


def _command_line(entry: str, fake: Path, ending: str) -> list[str]:
    limit = "0.5" if ending == _HANG else "60"
    if entry == "preflight":
        return [str(SCRIPT), "preflight", "--python", str(fake), "--timeout", limit]
    return [str(SCRIPT), "inventory", "--collect", "--python", str(fake), "--timeout", limit]


# Sends the signal to the command itself as it reaches ``point`` for the first
# child that leads a group of its own: a probe, or the collection.
_STOP_AT = """
import os, pathlib, runpy, signal, subprocess, sys, threading, time
point, number, record = sys.argv[1], int(sys.argv[2]), pathlib.Path(sys.argv[3])
sys.argv = sys.argv[4:]
leaders, sent = set(), []

def stop(at):
    if at == point and not sent:
        # The sleeper must exist, or there is nothing that could be left behind.
        limit = time.monotonic() + 30
        while not record.exists():
            assert time.monotonic() < limit
            threading.Event().wait(0.01)
        sent.append(at)
        pathlib.Path(str(record) + ".sent").touch()
        os.kill(os.getpid(), number)

real_fork, real_waitpid, real_killpg = os.fork, os.waitpid, os.killpg

def forked():
    pid = real_fork()
    if pid > 0:
        leaders.add(pid)
        stop("spawn")
    return pid

def signalled(group, sig):
    stop("before-kill")
    result = real_killpg(group, sig)
    stop("after-kill")
    return result

def reaped(pid, options):
    if pid in leaders:
        stop("before-reap")
    result = real_waitpid(pid, options)
    if pid in leaders:
        stop("after-reap")
    return result

run = subprocess.run

def listed(argv, *args, **kwargs):
    # Scanning the whole test tree takes seconds, and is not what is stopped here.
    if "ls-files" in argv:
        return subprocess.CompletedProcess(argv, 0, stdout=b"tests/conftest.py\\0")
    return run(argv, *args, **kwargs)

subprocess.run = listed
os.fork, os.waitpid, os.killpg = forked, reaped, signalled
runpy.run_path(sys.argv[0], run_name="__main__")
"""


@pytest.mark.parametrize("number", cli.TERMINATION_SIGNALS, ids=lambda n: n.name)
@pytest.mark.parametrize("ending", [_LEAVE, _HANG], ids=["completed", "timed-out"])
@pytest.mark.parametrize("point", ["spawn", "before-kill", "after-kill", "before-reap", "after-reap"])
@pytest.mark.parametrize("entry", ["preflight", "collection"])
def test_a_first_stop_signal_at_any_boundary_leaves_no_process(tmp_path, entry, point, ending, number):
    record = tmp_path / "pids"
    fake = _fake_python(tmp_path, record, ending)
    try:
        done = subprocess.run(
            [sys.executable, "-c", _STOP_AT, point, str(int(number)), str(record),
             *_command_line(entry, fake, ending)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=ROOT, timeout=120,
        )

        assert Path(f"{record}.sent").exists(), "the command never reached the point"
        for pid in record.read_text().split():
            _assert_ends(int(pid))
        assert done.returncode == 128 + number
    finally:
        _end_recorded(record)


# Interrupts ``_run_bounded`` before one bytecode instruction after another, from
# the start of its child on. The named boundaries above cannot promise that.
_SWEEP = """
import json, os, pathlib, signal, sys, threading, time
from tests.helpers.cli_loader import load_script
cli = load_script("test-capabilities")
script, number, fake, record, limit = (
    str(cli.ROOT / "scripts" / "test-capabilities"), int(sys.argv[1]), sys.argv[2],
    pathlib.Path(sys.argv[3]), float(sys.argv[4]),
)
if sys.argv[5] == "no-waitid" and hasattr(os, "waitid"):
    del os.waitid
children = []
real_fork = os.fork

def forked():
    pid = real_fork()
    if pid > 0:
        children.append(pid)
    return pid

os.fork = forked
interrupted = []
while True:
    point = len(interrupted) + 1
    assert point < 5000
    seen = []
    children.clear()
    record.unlink(missing_ok=True)

    def trace(frame, event, argument):
        if frame.f_code.co_filename != script:
            return None
        frame.f_trace_opcodes = True
        if event == "opcode" and children:
            deadline = time.monotonic() + 30
            while not record.exists():
                assert time.monotonic() < deadline
                threading.Event().wait(0.005)
            seen.append(None)
            if len(seen) == point:
                os.kill(os.getpid(), number)
        return trace

    signal.signal(number, cli._exit_on_signal)
    stopped = None
    with open(os.devnull, "w+b") as output:
        sys.settrace(trace)
        try:
            cli._run_bounded([fake], limit, env=dict(os.environ), cwd=cli.ROOT, output=output)
        except SystemExit as exit:
            stopped = exit.code
        finally:
            sys.settrace(None)
    if len(seen) < point:
        break
    interrupted.append([stopped, record.read_text().split()])
print(json.dumps(interrupted))
"""


@pytest.mark.parametrize("number", cli.TERMINATION_SIGNALS, ids=lambda n: n.name)
@pytest.mark.parametrize("ending, limit", [(_LEAVE, 60), (_HANG, 0.01)], ids=["completed", "timed-out"])
@pytest.mark.parametrize("waiting", ["host", "no-waitid"])
def test_a_first_stop_signal_before_any_instruction_leaves_no_process(tmp_path, waiting, ending, limit, number):
    record = tmp_path / "pids"
    fake = _fake_python(tmp_path, record, ending)
    done = subprocess.run(
        [sys.executable, "-c", _SWEEP, str(int(number)), str(fake), str(record), str(limit), waiting],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )
    assert done.returncode == 0, done.stderr
    interrupted = json.loads(done.stdout)

    left = _still_running([int(pid) for _, pids in interrupted for pid in pids], limit=10)
    try:
        # Fewer would mean that the trace did not reach the cleanup.
        assert len(interrupted) >= 20
        broken = [i for i, (_, pids) in enumerate(interrupted, 1) if {int(p) for p in pids} & set(left)]
        assert not left, f"a process was left when stopped before instruction {broken}"
        assert {code for code, _ in interrupted} == {128 + number}
    finally:
        for pid in left:
            os.kill(pid, signal.SIGKILL)


@pytest.mark.parametrize("value", ["inf", "nan", "0", "-1"])
def test_a_time_limit_must_be_finite_and_positive(value, capsys):
    with pytest.raises(SystemExit) as refused:
        cli.main(["preflight", "--timeout", value])

    assert refused.value.code == 2
    assert "finite number above zero" in capsys.readouterr().err


# Runner marks


_MARKED = "Name:\tprobe\nNoNewPrivs:\t1\n"
_UNMARKED = "Name:\tprobe\nNoNewPrivs:\t0\n"


@pytest.mark.parametrize(
    "status_text, interfaces, dotenv, observed",
    [
        # Unreadable kernel signals are not evidence of the outer host.
        (None, None, None, "unknown"),
        (None, None, "1", "unknown"),
        (None, ["lo"], None, "unknown"),
        (_MARKED, None, None, "unknown"),
        ("Name:\tprobe\n", ["lo"], "1", "unknown"),
        # One measured contradiction is.
        (None, ["lo", "eth0"], None, "outer"),
        (_UNMARKED, None, "1", "outer"),
        (_MARKED, ["lo"], None, "outer"),
        (_MARKED, ["lo"], "1", "isolated"),
    ],
)
def test_missing_runner_signals_are_unknown(monkeypatch, status_text, interfaces, dotenv, observed):
    class _Status:
        def __init__(self, path):
            assert path == "/proc/self/status"

        def read_text(self):
            if status_text is None:
                raise PermissionError(13, "Permission denied")
            return status_text

    def if_nameindex():
        if interfaces is None:
            raise PermissionError(1, "Operation not permitted")
        return list(enumerate(interfaces, 1))

    monkeypatch.setattr(cli, "Path", _Status)
    monkeypatch.setattr(cli.socket, "if_nameindex", if_nameindex)
    if dotenv is None:
        monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    else:
        monkeypatch.setenv("PYTHON_DOTENV_DISABLED", dotenv)

    assert cli.observe_runner()["observed"] == observed


@pytest.mark.parametrize("observed, intended", [("isolated", "isolated"), ("outer", "isolated")])
def test_runner_marks_are_advisory_in_the_report_and_the_summary(monkeypatch, observed, intended):
    for name in cli.PROVENANCE_ENVIRONMENT:
        monkeypatch.setenv(name, "claimed-by-the-caller")

    report = _preflight(_Host(observed=observed), profile="local-integration", intended_runner=intended)
    lines = cli.summarize(report).splitlines()

    assert (report["runner"]["advisory"], report["runner"]["proves_origin"]) == (True, False)
    assert report["provenance"]["establishes_origin"] is False
    marked = [name for name in report["checks"] if name.startswith("runner.")]
    assert marked == (["runner.isolated"] if observed == intended else ["runner.isolated", "runner.intended"])
    for name in marked:
        assert report["checks"][name]["advisory"] is True
        assert "advisory" in next(line for line in lines if f" {name} " in line)
    assert "advisory" in next(line for line in lines if "; runner " in line)


# Profile judgments, on a stand-in host


class _Host:
    """Every tool installed; each probe succeeds unless a test says otherwise."""

    python, node, bwrap = "/usr/bin/python3", "/usr/bin/node", "/usr/bin/bwrap"

    def __init__(self, observed="outer", **statuses):
        self.runner = {"observed": observed, "signals": {"stand_in": observed}}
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
    assert inside["runner"] == {
        "intended": "isolated", "observed": "isolated", "signals": {"stand_in": "isolated"},
        "advisory": True, "proves_origin": False,
    }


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


def _hosted_wrappers() -> bool:
    """The CI pytest job: scripts/test-isolated around scripts/with-test-postgres."""
    return bool(os.environ.get("CI")) and cli.disposable_postgres_socket() is not None


# CI lists every test that it may skip, and this one is not listed: a CI job
# that runs it outside these wrappers fails.
@pytest.mark.skipif(
    not _hosted_wrappers(),
    reason="hosted evidence: needs CI, inside scripts/test-isolated scripts/with-test-postgres",
)
def test_the_real_command_measures_every_capability_in_the_hosted_runner(tmp_path, record_property, capsys):
    output = tmp_path / "preflight.json"
    limit = sum(c["timeout_seconds"] for c in CATALOG["capabilities"].values())

    done = subprocess.run(
        [sys.executable, str(SCRIPT), "preflight", "--profile", "local-integration",
         "--runner", "isolated", "--output", str(output)],
        capture_output=True, text=True, timeout=limit + 60,
    )

    report = json.loads(output.read_text())
    # The job's log and JUnit artifact carry this. A pull request job checks out
    # a merge commit, whose parents name the candidate.
    head = subprocess.run(
        ["git", "-C", str(ROOT), "cat-file", "-p", "HEAD"], capture_output=True, text=True, timeout=30
    )
    parents = [line.split()[1] for line in head.stdout.splitlines() if line.startswith("parent ")]
    changes = subprocess.run(
        ["git", "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True, timeout=30
    ).stdout.splitlines()
    record_property("source_changes", "\n".join(changes))
    record_property("preflight", json.dumps(report, sort_keys=True))
    record_property("source_parents", " ".join(parents))
    with capsys.disabled():
        print(f"\n{done.stderr}  parents {' '.join(parents)}; uncommitted {changes}")
        for name, check in report["checks"].items():
            print(f"  probe {name} raw_exit={check['raw_exit']} {json.dumps(check.get('facts', {}), sort_keys=True)}")

    assert done.returncode == 0, done.stderr
    assert set(report["checks"]) == set(CATALOG["capabilities"])
    assert {c["availability"] for c in report["checks"].values()} == {"available"}
    # Every capability but the runner marks is a child process that has exited.
    assert {n for n, c in report["checks"].items() if c["raw_exit"] != 0} == {"runner.isolated"}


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

    code, observed, timed_out = cli.collect_fixtures(sys.executable, [], project)

    assert (code, timed_out, observed["items"], observed["files"]) == (0, False, 2, 1)
    # Totals only: no item's own closure is written.
    assert set(observed) == {"items", "files", "nodeid_sha256", "items_by_file", "fixtures"}
    by_name = {f["name"]: f for f in observed["fixtures"].values()}
    assert (by_name["everywhere"]["items"], by_name["everywhere"]["autouse"]) == (2, True)
    assert (by_name["tmp_path"]["items"], by_name["tmp_path"]["autouse"]) == (1, False)
    assert not marker.exists()


def test_a_failed_collection_keeps_pytests_exit_status(tmp_path):
    code, _, _ = cli.collect_fixtures(sys.executable, [], _project(tmp_path, "import no_such_module_308\n"))

    assert code == pytest.ExitCode.INTERRUPTED
    assert not os.path.exists(tmp_path / "ran")


def _collect_apart(project: Path, record: Path, timeout: float | None = None) -> subprocess.CompletedProcess:
    """collect_fixtures in its own process, so that a hang is observed from outside."""
    options = "" if timeout is None else f", timeout={timeout}"
    harness = (
        "import json, pathlib, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        f"result = cli.collect_fixtures(sys.executable, [], pathlib.Path({str(project)!r}){options})\n"
        "print(json.dumps([result[0], result[1] and result[1]['items'], list(result[2:])]))\n"
    )
    return subprocess.run([sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=120)


def _starts_a_child(record: Path) -> str:
    return (
        "import pathlib, signal, subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import signal; signal.pause()'])\n"
        f"pathlib.Path({str(record)!r}).write_text(str(child.pid))\n"
    )


def test_a_hanging_collection_is_bounded_and_leaves_no_process(tmp_path):
    record = tmp_path / "grandchild"
    project = _project(tmp_path, _starts_a_child(record) + "signal.pause()\n")
    try:
        done = _collect_apart(project, record, timeout=20)

        assert done.returncode == 0, done.stderr
        assert json.loads(done.stdout) == [-signal.SIGKILL, None, [True]]
        _assert_ends(int(record.read_text()))
    finally:
        _end_recorded(record)


def test_a_child_left_by_a_finished_collection_does_not_survive_it(tmp_path):
    record = tmp_path / "grandchild"
    project = _project(tmp_path, _starts_a_child(record) + "def test_one():\n    pass\n")
    try:
        done = _collect_apart(project, record)

        assert done.returncode == 0, done.stderr
        _assert_ends(int(record.read_text()))
        assert json.loads(done.stdout) == [0, 1, [False]]
    finally:
        _end_recorded(record)


# Launch stalls, unsignallable/unreaped children, and ignored SIGCHLD (#308 slice A)


@pytest.mark.parametrize("number", cli.TERMINATION_SIGNALS, ids=lambda n: n.name)
@pytest.mark.parametrize("entry", ["preflight", "collection"])
def test_a_stop_signal_during_stalled_prefork_exits_promptly(tmp_path, entry, number):
    """Before fork there is no child to protect, so a stop signal exits right away."""
    args = (
        [str(SCRIPT), "preflight", "--python", sys.executable, "--timeout", "60"]
        if entry == "preflight"
        else [str(SCRIPT), "inventory", "--collect", "--python", sys.executable, "--timeout", "60"]
    )
    harness = (
        "import os, runpy, subprocess, sys, threading\n"
        "from tests.helpers.cli_loader import load_script\n"
        "real_run = subprocess.run\n"
        "def listed(argv, *a, **kw):\n"
        "    if 'ls-files' in argv:\n"
        "        return subprocess.CompletedProcess(argv, 0, stdout=b'tests/conftest.py\\0')\n"
        "    return real_run(argv, *a, **kw)\n"
        "subprocess.run = listed\n"
        "cli = load_script('test-capabilities')\n"
        "def stalled_prepare(*a, **kw):\n"
        f"    threading.Timer(0.05, lambda: os.kill(os.getpid(), {int(number)})).start()\n"
        "    threading.Event().wait(60)\n"
        "cli._prepare_exec = stalled_prepare\n"
        f"sys.argv = {args!r}\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    # Run directly against the module's __main__ setup so the hook stays active.
    harness = harness.replace(
        "runpy.run_path(sys.argv[0], run_name='__main__')",
        "import signal\n"
        "for sig in cli.TERMINATION_SIGNALS:\n"
        "    if signal.getsignal(sig) != signal.SIG_IGN:\n"
        "        signal.signal(sig, cli._exit_on_signal)\n"
        "raise SystemExit(cli.main(sys.argv[1:]))",
    )
    done = subprocess.run(
        [sys.executable, "-c", harness],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
    )

    assert done.returncode == 128 + number


@pytest.mark.parametrize("mode", ["timeout", "SIGINT", "SIGTERM"])
def test_a_child_suspended_before_exec_is_bounded_and_ended(tmp_path, mode):
    """A child stopped between fork and exec leaves the handshake pipe open."""
    record = tmp_path / "child_pid"
    harness = (
        "import json, os, pathlib, signal, sys, threading\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "real_exec = cli._child_exec\n"
        f"record = pathlib.Path({str(record)!r})\n"
        "def paused_exec(*args, **kwargs):\n"
        "    record.write_text(str(os.getpid()))\n"
        "    os.kill(os.getpid(), signal.SIGSTOP)\n"
        "    return real_exec(*args, **kwargs)\n"
        "cli._child_exec = paused_exec\n"
        "for sig in cli.TERMINATION_SIGNALS:\n"
        "    signal.signal(sig, cli._exit_on_signal)\n"
        f"mode = {mode!r}\n"
        "limit = 0.2 if mode == 'timeout' else 60\n"
        "if mode != 'timeout':\n"
        "    sig = getattr(signal, mode)\n"
        "    def send():\n"
        "        while not record.exists():\n"
        "            threading.Event().wait(0.01)\n"
        "        os.kill(os.getpid(), sig)\n"
        "    threading.Thread(target=send, daemon=True).start()\n"
        f"result = cli.run_child([sys.executable, '-I', '-c', 'pass'], limit, env={{}}, cwd=pathlib.Path({str(ROOT)!r}))\n"
        "print(json.dumps(result))\n"
    )
    try:
        done = subprocess.run(
            [sys.executable, "-c", harness],
            cwd=ROOT, capture_output=True, text=True, timeout=15,
        )

        assert record.exists(), f"child never reached pre-exec pause: {done.stderr}"
        _assert_ends(int(record.read_text()))
        if mode == "timeout":
            assert done.returncode == 0, done.stderr
            result = json.loads(done.stdout)
            assert (result["status"], result["availability"], result["raw_exit"]) == (
                "timeout", "unavailable", -signal.SIGKILL
            )
        else:
            assert done.returncode == 128 + getattr(signal, mode), done.stderr
    finally:
        _end_recorded(record)


@pytest.mark.parametrize("number", cli.TERMINATION_SIGNALS, ids=lambda n: n.name)
def test_stop_with_unsignallable_group_warns_and_exits_instead_of_hanging(tmp_path, number):
    record = tmp_path / "pids"
    fake = _fake_python(tmp_path, record, _HANG)
    harness = (
        "import errno, os, pathlib, signal, sys, threading\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "def deny(pgid, sig):\n"
        "    raise PermissionError(errno.EPERM, 'Operation not permitted')\n"
        "os.killpg = deny\n"
        "for sig in cli.TERMINATION_SIGNALS:\n"
        "    signal.signal(sig, cli._exit_on_signal)\n"
        f"record = pathlib.Path({str(record)!r})\n"
        "def send():\n"
        "    while not record.exists():\n"
        "        threading.Event().wait(0.01)\n"
        f"    os.kill(os.getpid(), {int(number)})\n"
        "threading.Thread(target=send, daemon=True).start()\n"
        f"raise SystemExit(cli.main(['preflight', '--python', {str(fake)!r}, '--timeout', '60']))\n"
    )
    try:
        done = subprocess.run(
            [sys.executable, "-c", harness],
            cwd=ROOT, capture_output=True, text=True, timeout=15,
        )

        assert done.returncode == 128 + number
        assert "EPERM" in done.stderr and "may still be running" in done.stderr
    finally:
        _end_recorded(record)


def test_normal_exit_with_unsignallable_group_keeps_real_status_and_warns(monkeypatch, capsys):
    def deny(pgid, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(cli.os, "killpg", deny)
    check = _raw(
        f"print({cli.REPORT_MARKER!r} + '{{\"ok\": true, \"facts\": {{}}}}'); raise SystemExit(7)"
    )

    err = capsys.readouterr().err
    assert (check["availability"], check["status"], check["raw_exit"]) == ("unavailable", "failed", 7)
    assert "EPERM" in err and "descendants may still be running" in err


def test_timeout_with_unsignallable_group_reports_timeout_with_unknown_exit(tmp_path, monkeypatch, capsys):
    record = tmp_path / "pids"
    fake = _fake_python(tmp_path, record, _HANG)

    def deny(pgid, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(cli.os, "killpg", deny)
    try:
        check = cli.run_child([str(fake)], 0.2, env={}, cwd=ROOT)

        err = capsys.readouterr().err
        assert (check["availability"], check["status"], check["raw_exit"]) == ("unavailable", "timeout", None)
        assert "EPERM" in err and "child may still be running" in err
    finally:
        _end_recorded(record)


def test_stuck_reap_is_bounded_and_warns_instead_of_hanging(monkeypatch, capsys):
    monkeypatch.setattr(cli, "REAP_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(cli.os, "waitpid", lambda pid, opts: (0, 0))
    child = cli._Child(123456)

    cli._reap_bounded(child, None, leader_exited=False)

    err = capsys.readouterr().err
    assert not child.reaped
    assert child.returncode is None
    assert "could not be reaped" in err


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="requires POSIX SIGCHLD")
def test_inherited_sigchld_ignored_preserves_probe_failure_in_cli(tmp_path):
    fake = tmp_path / "python"
    fake.write_text(
        f"#!/bin/sh\necho '{cli.REPORT_MARKER}{{\"ok\": true, \"facts\": {{}}}}'\nexit 7\n"
    )
    fake.chmod(0o755)
    output = tmp_path / "preflight.json"
    launcher = (
        "import os, signal, sys\n"
        "signal.signal(signal.SIGCHLD, signal.SIG_IGN)\n"
        f"os.execv(sys.executable, [sys.executable, {str(SCRIPT)!r}, 'preflight', "
        f"'--python', {str(fake)!r}, '--output', {str(output)!r}])\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", launcher], cwd=ROOT, capture_output=True, text=True, timeout=60
    )

    report = json.loads(output.read_text())
    check = report["checks"]["runtime.pytest"]
    assert done.returncode == cli.EXIT_UNAVAILABLE == 20
    assert (check["availability"], check["status"], check["raw_exit"]) == ("unavailable", "failed", 7)


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="requires POSIX SIGCHLD")
def test_inherited_sigchld_ignored_preserves_collection_failure_in_cli(tmp_path):
    project = _project(tmp_path, "import no_such_module_308\n")
    output = tmp_path / "inventory.json"
    launcher = (
        "import os, signal, sys\n"
        "signal.signal(signal.SIGCHLD, signal.SIG_IGN)\n"
        f"os.execv(sys.executable, [sys.executable, {str(SCRIPT)!r}, 'inventory', '--collect', "
        f"'--python', sys.executable, '--output', {str(output)!r}, {str(project)!r}])\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", launcher], cwd=ROOT, capture_output=True, text=True, timeout=60
    )

    report = json.loads(output.read_text())
    assert done.returncode == pytest.ExitCode.INTERRUPTED
    assert report["collection"]["pytest_exit"] == pytest.ExitCode.INTERRUPTED
    assert "no_such_module_308" in done.stderr


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="requires POSIX SIGCHLD")
def test_direct_call_under_sigchld_ignored_never_reports_success(tmp_path):
    """Bypassing __main__ with SIGCHLD ignored still never fabricates exit 0."""
    project = _project(tmp_path, "import no_such_module_308\n")
    output = tmp_path / "inventory.json"
    harness = (
        "import json, pathlib, signal, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "signal.signal(signal.SIGCHLD, signal.SIG_IGN)\n"
        f"probe = cli.run_child([sys.executable, '-I', '-c', "
        f"\"print({cli.REPORT_MARKER!r} + '{{\\\"ok\\\": true, \\\"facts\\\": {{}}}}'); raise SystemExit(7)\"], "
        f"10, env={{}}, cwd=pathlib.Path({str(ROOT)!r}))\n"
        f"exit_only = cli.run_child([sys.executable, '-I', '-c', 'raise SystemExit(0)'], "
        f"10, env={{}}, cwd=pathlib.Path({str(ROOT)!r}), exit_only=True)\n"
        f"coll_exit = cli.main(['inventory', '--collect', '--python', sys.executable, "
        f"'--output', {str(output)!r}, {str(project)!r}])\n"
        "print(json.dumps({'probe': probe, 'exit_only': exit_only, 'coll_exit': coll_exit}))\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=60
    )

    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    assert (result["probe"]["availability"], result["probe"]["status"], result["probe"]["raw_exit"]) == (
        "unknown", "unknown", None
    )
    assert (result["exit_only"]["availability"], result["exit_only"]["status"], result["exit_only"]["raw_exit"]) == (
        "unknown", "unknown", None
    )
    report = json.loads(output.read_text())
    assert result["coll_exit"] == cli.EXIT_UNKNOWN == 21
    assert report["collection"]["pytest_exit"] is None
    assert "exit status could not be read" in done.stderr


def test_exec_errors_and_path_lookup(tmp_path):
    not_exec = tmp_path / "not_exec"
    not_exec.write_text("#!/bin/sh\nexit 0\n")
    not_exec.chmod(0o644)
    tool = tmp_path / "mytool"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)

    assert cli.run_child([str(tmp_path / "missing")], 5, env={}, cwd=ROOT)["status"] == "absent"
    assert cli.run_child([str(not_exec)], 5, env={}, cwd=ROOT)["status"] == "permission_denied"
    assert cli.run_child([str(tool)], 5, env={}, cwd=tmp_path / "no_such_dir")["status"] == "absent"
    assert cli.run_child(["mytool"], 5, env={"PATH": str(tmp_path)}, cwd=ROOT, exit_only=True)["status"] == "available"
