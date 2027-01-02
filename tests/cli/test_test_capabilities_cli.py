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
import os, pathlib, runpy, signal, subprocess, sys, time
point, number, record = sys.argv[1], int(sys.argv[2]), pathlib.Path(sys.argv[3])
sys.argv = sys.argv[4:]
leaders, sent = set(), []

def stop(at):
    if at == point and not sent:
        # The sleeper must exist, or there is nothing that could be left behind.
        limit = time.monotonic() + 30
        while not record.exists():
            assert time.monotonic() < limit
            time.sleep(0.01)
        sent.append(at)
        pathlib.Path(str(record) + ".sent").touch()
        os.kill(os.getpid(), number)

execute, waitpid, killpg = subprocess.Popen._execute_child, os.waitpid, os.killpg

def spawned(process, *args, **kwargs):
    execute(process, *args, **kwargs)
    if os.getpgid(process.pid) == process.pid:
        leaders.add(process.pid)
        stop("spawn")

def signalled(group, sig):
    stop("before-kill")
    result = killpg(group, sig)
    stop("after-kill")
    return result

def reaped(pid, options):
    if pid in leaders:
        stop("before-reap")
    result = waitpid(pid, options)
    if pid in leaders and result[0] == pid:
        stop("after-reap")
    return result

run = subprocess.run

def listed(argv, *args, **kwargs):
    # Scanning the whole test tree takes seconds, and is not what is stopped here.
    if "ls-files" in argv:
        return subprocess.CompletedProcess(argv, 0, stdout=b"tests/conftest.py\\0")
    return run(argv, *args, **kwargs)

subprocess.run = listed
subprocess.Popen._execute_child, os.waitpid, os.killpg = spawned, reaped, signalled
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
import json, os, pathlib, signal, subprocess, sys, time
from tests.helpers.cli_loader import load_script
cli = load_script("test-capabilities")
script, number, fake, record, limit = (
    str(cli.ROOT / "scripts" / "test-capabilities"), int(sys.argv[1]), sys.argv[2],
    pathlib.Path(sys.argv[3]), float(sys.argv[4]),
)
if sys.argv[5] == "no-waitid" and hasattr(os, "waitid"):
    del os.waitid
children = []
execute = subprocess.Popen._execute_child

def spawned(process, *args, **kwargs):
    execute(process, *args, **kwargs)
    children.append(process.pid)

subprocess.Popen._execute_child = spawned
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
                time.sleep(0.005)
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


# Stop ordering, bounded cleanup, unknown exit statuses, and launch isolation (#308 slice A)


@pytest.mark.parametrize("number", cli.TERMINATION_SIGNALS, ids=lambda n: n.name)
def test_a_stop_pending_when_popen_returns_skips_wait_and_cleans_up(tmp_path, number):
    record = tmp_path / "pids"
    fake = _fake_python(tmp_path, record, _HANG)
    harness = (
        "import json, os, pathlib, signal, subprocess, sys, threading\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "real_popen = subprocess.Popen\n"
        f"record = pathlib.Path({str(record)!r})\n"
        "wait_called = []\n"
        "def record_wait(*args, **kwargs):\n"
        "    wait_called.append(True)\n"
        "    return ('timeout', None)\n"
        "cli._wait_unreaped = record_wait\n"
        "def popen_with_pending_stop(*args, **kwargs):\n"
        "    proc = real_popen(*args, **kwargs)\n"
        "    while not record.exists():\n"
        "        threading.Event().wait(0.01)\n"
        f"    os.kill(os.getpid(), {int(number)})\n"
        "    return proc\n"
        "subprocess.Popen = popen_with_pending_stop\n"
        "for sig in cli.TERMINATION_SIGNALS:\n"
        "    signal.signal(sig, cli._exit_on_signal)\n"
        "try:\n"
        f"    with open(os.devnull, 'w+b') as out:\n"
        f"        cli._run_bounded([{str(fake)!r}], 60, env=dict(os.environ), cwd=cli.ROOT, output=out)\n"
        "except SystemExit as exc:\n"
        "    assert not wait_called, 'expected wait to be skipped when stop was pending'\n"
        "    raise SystemExit(exc.code)\n"
        "raise SystemExit(0)\n"
    )
    try:
        done = subprocess.run(
            [sys.executable, "-c", harness],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )

        assert done.returncode == 128 + number, done.stderr
        assert record.exists()
        for pid in record.read_text().split():
            _assert_ends(int(pid))
    finally:
        _end_recorded(record)


@pytest.mark.parametrize(
    "first, second",
    [(signal.SIGTERM, signal.SIGINT), (signal.SIGINT, signal.SIGTERM)],
    ids=["term-then-int", "int-then-term"],
)
def test_first_observed_stop_is_not_overridden_by_a_later_handler_call(first, second):
    """If a second stop signal reaches the handler directly, the first still wins."""
    harness = (
        "import json, signal, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "for sig in cli.TERMINATION_SIGNALS:\n"
        "    signal.signal(sig, cli._exit_on_signal)\n"
        "stopped = None\n"
        "try:\n"
        "    with cli._stop_held():\n"
        f"        cli._exit_on_signal({int(first)}, None)\n"
        f"        cli._exit_on_signal({int(second)}, None)\n"
        "except SystemExit as exc:\n"
        "    stopped = exc.code\n"
        "print(json.dumps(stopped))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=15,
    )

    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == 128 + first


@pytest.mark.parametrize("held", [True, False], ids=["held", "unheld"])
@pytest.mark.parametrize(
    "first, second",
    [(signal.SIGTERM, signal.SIGINT), (signal.SIGINT, signal.SIGTERM)],
    ids=["term-then-int", "int-then-term"],
)
def test_nested_stop_while_first_handler_runs_preserves_first_exit_code(
    tmp_path, held, first, second
):
    """A real second stop arriving inside the first handler must not take its exit code."""
    trace = tmp_path / "trace.json"
    harness = (
        "import json, os, pathlib, signal, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "events = []\n"
        f"trace = pathlib.Path({str(trace)!r})\n"
        "real_signal = signal.signal\n"
        "real_handler = cli._exit_on_signal\n"
        "sent = []\n"
        "def record_events():\n"
        "    trace.write_text(json.dumps({'events': events, 'sent': sent}))\n"
        "def wrapped_handler(number, frame):\n"
        "    events.append(('enter', int(number)))\n"
        "    record_events()\n"
        "    return real_handler(number, frame)\n"
        "def wrapped_signal(sig, handler):\n"
        "    if not sent:\n"
        f"        sent.append({int(second)})\n"
        "        events.append(('send-nested', int(sent[0])))\n"
        "        record_events()\n"
        "        os.kill(os.getpid(), sent[0])\n"
        "    return real_signal(sig, handler)\n"
        "for sig in cli.TERMINATION_SIGNALS:\n"
        "    real_signal(sig, wrapped_handler)\n"
        "signal.signal = wrapped_signal\n"
        f"if {held!r}:\n"
        "    with cli._stop_held():\n"
        f"        os.kill(os.getpid(), {int(first)})\n"
        "else:\n"
        f"    os.kill(os.getpid(), {int(first)})\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=15,
    )

    data = json.loads(trace.read_text())
    assert data["sent"] == [int(second)]
    assert data["events"] == [
        ["enter", int(first)],
        ["send-nested", int(second)],
        ["enter", int(second)],
    ]
    assert done.returncode == 128 + first, done.stderr


@pytest.mark.skipif(not hasattr(signal, "SIGTERM"), reason="requires POSIX SIGTERM")
def test_inherited_ignored_and_blocked_signals_are_preserved(tmp_path):
    output = tmp_path / "preflight.json"
    record = tmp_path / "ready"
    fake = tmp_path / "python"
    fake.write_text(
        f"#!/bin/sh\necho ready > '{record}'\n"
        f"echo '{cli.REPORT_MARKER}{{\"ok\": true, \"facts\": {{}}}}'\nexit 0\n"
    )
    fake.chmod(0o755)
    # Run the real CLI __main__ with SIGTERM ignored and SIGINT blocked; send both
    # once the probe starts and verify the CLI completes with exit 20 (missing node).
    harness = (
        "import os, signal, sys\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "if hasattr(signal, 'pthread_sigmask'):\n"
        "    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})\n"
        "os.execv(sys.executable, [sys.executable, sys.argv[1], 'preflight', "
        "'--python', sys.argv[2], '--node', '/no/node-308', '--require', 'process.node_child', "
        "'--output', sys.argv[3]])\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", harness, str(SCRIPT), str(fake), str(output)],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        import time

        deadline = time.monotonic() + 30
        while not record.exists():
            assert time.monotonic() < deadline, "probe never started"
            __import__("threading").Event().wait(0.01)
        proc.send_signal(signal.SIGTERM)
        if hasattr(signal, "pthread_sigmask"):
            proc.send_signal(signal.SIGINT)
        code = proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    assert code == cli.EXIT_UNAVAILABLE == 20
    report = json.loads(output.read_text())
    assert report["checks"]["runtime.pytest"]["availability"] == "available"


@pytest.mark.parametrize("number", cli.TERMINATION_SIGNALS, ids=lambda n: n.name)
def test_stop_with_unsignallable_group_kills_owned_leader_warns_and_exits(tmp_path, number):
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
            cwd=ROOT, capture_output=True, text=True, timeout=20,
        )

        leader_pid = int(record.read_text().split()[0])
        _assert_ends(leader_pid, limit=5)
        assert done.returncode == 128 + number
        assert "EPERM" in done.stderr and "descendants may still be running" in done.stderr
    finally:
        _end_recorded(record)


@pytest.mark.parametrize("number", cli.TERMINATION_SIGNALS, ids=lambda n: n.name)
def test_stop_with_unsignallable_group_and_leader_is_bounded_and_warns(tmp_path, number):
    record = tmp_path / "pids"
    fake = _fake_python(tmp_path, record, _HANG)
    harness = (
        "import errno, os, pathlib, signal, sys, threading\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "cli.CLEANUP_TIMEOUT_SECONDS = 0.2\n"
        "real_kill = os.kill\n"
        "def deny_pg(pgid, sig):\n"
        "    raise PermissionError(errno.EPERM, 'Operation not permitted')\n"
        "def deny_leader(pid, sig):\n"
        "    if pid == os.getpid():\n"
        "        return real_kill(pid, sig)\n"
        "    raise PermissionError(errno.EPERM, 'Operation not permitted')\n"
        "os.killpg = deny_pg\n"
        "os.kill = deny_leader\n"
        "for sig in cli.TERMINATION_SIGNALS:\n"
        "    signal.signal(sig, cli._exit_on_signal)\n"
        f"record = pathlib.Path({str(record)!r})\n"
        "def send():\n"
        "    while not record.exists():\n"
        "        threading.Event().wait(0.01)\n"
        f"    real_kill(os.getpid(), {int(number)})\n"
        "threading.Thread(target=send, daemon=True).start()\n"
        f"raise SystemExit(cli.main(['preflight', '--python', {str(fake)!r}, '--timeout', '60']))\n"
    )
    try:
        done = subprocess.run(
            [sys.executable, "-c", harness],
            cwd=ROOT, capture_output=True, text=True, timeout=15,
        )

        assert done.returncode == 128 + number
        assert "EPERM" in done.stderr and "child may still be running" in done.stderr
    finally:
        _end_recorded(record)


def test_normal_exit_with_unsignallable_group_keeps_real_status_and_warns(monkeypatch, capsys):
    direct_kills = []
    real_kill = cli.os.kill

    def deny(pgid, sig):
        raise PermissionError(1, "Operation not permitted")

    def track_kill(pid, sig):
        direct_kills.append((pid, sig))
        return real_kill(pid, sig)

    monkeypatch.setattr(cli.os, "killpg", deny)
    monkeypatch.setattr(cli.os, "kill", track_kill)
    check = _raw(
        f"print({cli.REPORT_MARKER!r} + '{{\"ok\": true, \"facts\": {{}}}}'); raise SystemExit(7)"
    )

    err = capsys.readouterr().err
    assert (check["availability"], check["status"], check["raw_exit"]) == ("unavailable", "failed", 7)
    assert check["cleanup_confirmed"] is False
    assert "EPERM" in check["cleanup_error"]
    assert "EPERM" in err and "descendants may still be running" in err
    if hasattr(os, "waitid"):
        assert direct_kills == []


@pytest.mark.parametrize("exit_only", [False, True], ids=["report", "exit-only"])
def test_green_probe_with_unconfirmed_cleanup_becomes_unknown_and_keeps_raw_exit(
    monkeypatch, capsys, exit_only
):
    def deny(pgid, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(cli.os, "killpg", deny)
    code = (
        "raise SystemExit(0)"
        if exit_only
        else f"print({cli.REPORT_MARKER!r} + '{{\"ok\": true, \"facts\": {{}}}}'); raise SystemExit(0)"
    )
    check = _raw(code, exit_only=exit_only)
    err = capsys.readouterr().err

    assert (check["availability"], check["status"], check["raw_exit"]) == ("unknown", "unknown", 0)
    assert check["cleanup_confirmed"] is False
    assert "EPERM" in check["cleanup_error"]
    assert "EPERM" in err


def test_preflight_with_unconfirmed_cleanup_exits_unknown_and_reports_it(tmp_path):
    fake = tmp_path / "python"
    fake.write_text(
        f"#!/bin/sh\necho '{cli.REPORT_MARKER}{{\"ok\": true, \"facts\": {{}}}}'\nexit 0\n"
    )
    fake.chmod(0o755)
    output = tmp_path / "preflight.json"
    harness = (
        "import errno, os, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "def deny(pgid, sig):\n"
        "    raise PermissionError(errno.EPERM, 'Operation not permitted')\n"
        "os.killpg = deny\n"
        f"raise SystemExit(cli.main(['preflight', '--python', {str(fake)!r}, "
        f"'--node', '/no/node-308', '--output', {str(output)!r}]))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=60,
    )

    report = json.loads(output.read_text())
    check = report["checks"]["runtime.pytest"]
    assert (check["availability"], check["status"], check["raw_exit"]) == ("unknown", "unknown", 0)
    assert check["cleanup_confirmed"] is False
    assert "runtime.pytest" in report["result"]["unknown"]
    assert done.returncode == cli.EXIT_UNKNOWN == 21
    assert "cleanup_unconfirmed=(group signal failed (EPERM))" in done.stderr


def test_optional_check_unconfirmed_cleanup_with_live_descendant_is_not_ready(tmp_path):
    record = tmp_path / "pids"
    fake_node = tmp_path / "node"
    fake_node.write_text(
        f"#!/bin/sh\nsleep 600 &\necho $$ $! > '{record}.part' && mv '{record}.part' '{record}'\n"
        f"echo '{cli.REPORT_MARKER}{{\"ok\": true, \"facts\": {{\"node\": \"fake\"}}}}'\nexit 0\n"
    )
    fake_node.chmod(0o755)
    output = tmp_path / "preflight.json"
    harness = (
        "import errno, json, os, pathlib, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "real_check = cli.Host.check\n"
        "real_killpg = os.killpg\n"
        "node_pgids = set()\n"
        "record = pathlib.Path(sys.argv[1])\n"
        "def fake_check(self, probe, timeout):\n"
        "    if probe == 'node_child':\n"
        "        return real_check(self, probe, timeout)\n"
        "    return cli.outcome('available', raw_exit=0)\n"
        "def deny_node_pg(pgid, sig):\n"
        "    if record.exists():\n"
        "        leader_pid = int(record.read_text().split()[0])\n"
        "        if pgid == leader_pid:\n"
        "            node_pgids.add(pgid)\n"
        "            raise PermissionError(errno.EPERM, 'Operation not permitted')\n"
        "    return real_killpg(pgid, sig)\n"
        "cli.Host.check = fake_check\n"
        "os.killpg = deny_node_pg\n"
        f"code = cli.main(['preflight', '--profile', 'restricted', '--node', {str(fake_node)!r}, "
        f"'--output', {str(output)!r}])\n"
        "sleeper_alive = False\n"
        "if record.exists():\n"
        "    sleeper_pid = int(record.read_text().split()[1])\n"
        "    try:\n"
        "        os.kill(sleeper_pid, 0)\n"
        "        sleeper_alive = True\n"
        "    except ProcessLookupError:\n"
        "        sleeper_alive = False\n"
        "print(json.dumps({'code': code, 'sleeper_alive': sleeper_alive, 'denied': bool(node_pgids)}))\n"
    )
    try:
        done = subprocess.run(
            [sys.executable, "-c", harness, str(record)],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )

        assert done.returncode == 0, done.stderr
        meta = json.loads(done.stdout)
        assert meta["denied"] is True
        assert meta["sleeper_alive"] is True
        report = json.loads(output.read_text())
        check = report["checks"]["process.node_child"]
        assert check["required"] is False
        assert (check["availability"], check["status"], check["raw_exit"]) == ("unknown", "unknown", 0)
        assert check["cleanup_confirmed"] is False
        assert "EPERM" in check["cleanup_error"]
        assert "process.node_child" in report["result"]["unknown"]
        assert report["result"]["status"] == "unknown"
        assert meta["code"] == report["result"]["exit_code"] == cli.EXIT_UNKNOWN == 21
        assert "cleanup_unconfirmed=(group signal failed (EPERM))" in done.stderr
    finally:
        _end_recorded(record)


@pytest.mark.parametrize(
    "optional_status, cleanup_confirmed, require_failure, expected_status, expected_exit",
    [
        ("failed", False, False, "unknown", 21),
        ("timeout", False, False, "unknown", 21),
        ("unknown", False, False, "unknown", 21),
        ("failed", False, True, "unavailable", 20),
        ("failed", True, False, "ready", 0),
        ("timeout", True, False, "ready", 0),
        ("unknown", True, False, "ready", 0),
    ],
)
def test_optional_check_cleanup_confirmation_controls_preflight_readiness(
    optional_status, cleanup_confirmed, require_failure, expected_status, expected_exit
):
    class _CleanupHost(_Host):
        def check(self, probe, timeout):
            if probe == "node_child":
                details = {"raw_exit": 7 if optional_status == "failed" else 0}
                if not cleanup_confirmed:
                    details["cleanup_confirmed"] = False
                    details["cleanup_error"] = "group signal failed (EPERM)"
                return cli.outcome(optional_status, **details)
            return super().check(probe, timeout)

    statuses = {"loopback_http": "permission_denied"} if require_failure else {}
    report = _preflight(_CleanupHost(**statuses))

    assert report["checks"]["process.node_child"]["required"] is False
    assert report["result"]["status"] == expected_status
    assert report["result"]["exit_code"] == expected_exit
    if not cleanup_confirmed:
        assert "process.node_child" in report["result"]["unknown"]
    else:
        assert "process.node_child" not in report["result"]["unknown"]
        assert "process.node_child" not in report["result"]["unavailable"]


def test_timeout_with_unsignallable_group_kills_owned_leader_and_keeps_timeout(tmp_path):
    record = tmp_path / "pids"
    fake = _fake_python(tmp_path, record, _HANG)
    harness = (
        "import errno, json, os, pathlib, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "def deny(pgid, sig):\n"
        "    raise PermissionError(errno.EPERM, 'Operation not permitted')\n"
        "os.killpg = deny\n"
        f"check = cli.run_child([{str(fake)!r}], 0.2, env={{}}, cwd=pathlib.Path({str(ROOT)!r}))\n"
        "print(json.dumps(check))\n"
    )
    try:
        done = subprocess.run(
            [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=15,
        )

        assert done.returncode == 0, done.stderr
        leader_pid = int(record.read_text().split()[0])
        _assert_ends(leader_pid, limit=5)
        check = json.loads(done.stdout)
        assert (check["availability"], check["status"], check["raw_exit"]) == (
            "unavailable", "timeout", -signal.SIGKILL
        )
        assert check["cleanup_confirmed"] is False
        assert "EPERM" in check["cleanup_error"]
        assert "EPERM" in done.stderr and "descendants may still be running" in done.stderr
    finally:
        _end_recorded(record)


def test_timeout_with_unsignallable_group_and_leader_is_bounded_with_unknown_exit(tmp_path):
    record = tmp_path / "pids"
    fake = _fake_python(tmp_path, record, _HANG)
    harness = (
        "import errno, json, os, pathlib, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "cli.CLEANUP_TIMEOUT_SECONDS = 0.2\n"
        "def deny(target, sig):\n"
        "    raise PermissionError(errno.EPERM, 'Operation not permitted')\n"
        "os.killpg = deny\n"
        "os.kill = deny\n"
        f"check = cli.run_child([{str(fake)!r}], 0.2, env={{}}, cwd=pathlib.Path({str(ROOT)!r}))\n"
        "print(json.dumps(check))\n"
    )
    try:
        done = subprocess.run(
            [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=15,
        )

        assert done.returncode == 0, done.stderr
        check = json.loads(done.stdout)
        assert (check["availability"], check["status"], check["raw_exit"]) == (
            "unavailable", "timeout", None
        )
        assert check["cleanup_confirmed"] is False
        assert "EPERM" in check["cleanup_error"]
        assert "EPERM" in done.stderr and "child may still be running" in done.stderr
    finally:
        _end_recorded(record)


def test_empty_group_esrch_does_not_warn_or_send_direct_kill(monkeypatch, capsys):
    direct_kills = []
    real_killpg = cli.os.killpg
    real_kill = cli.os.kill

    def empty_group(pgid, sig):
        real_killpg(pgid, sig)
        raise ProcessLookupError(3, "No such process")

    def track_kill(pid, sig):
        direct_kills.append((pid, sig))
        return real_kill(pid, sig)

    monkeypatch.setattr(cli.os, "killpg", empty_group)
    monkeypatch.setattr(cli.os, "kill", track_kill)

    check = _raw(f"print({cli.REPORT_MARKER!r} + '{{\"ok\": true, \"facts\": {{}}}}'); raise SystemExit(0)")

    assert (check["availability"], check["status"], check["raw_exit"]) == ("available", "available", 0)
    assert "cleanup_confirmed" not in check
    assert direct_kills == []
    assert capsys.readouterr().err == ""


def test_lost_ownership_never_signals_the_process_or_group(tmp_path):
    record = tmp_path / "pids"
    fake = _fake_python(tmp_path, record, _LEAVE)
    harness = (
        "import json, os, pathlib, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "signals_sent = []\n"
        "def record_killpg(pgid, sig):\n"
        "    signals_sent.append(('killpg', pgid, sig))\n"
        "def record_kill(pid, sig):\n"
        "    signals_sent.append(('kill', pid, sig))\n"
        "def lose_ownership(*args, **kwargs):\n"
        "    raise ChildProcessError(10, 'No child processes')\n"
        "os.killpg = record_killpg\n"
        "os.kill = record_kill\n"
        "if hasattr(os, 'waitid'):\n"
        "    os.waitid = lose_ownership\n"
        "else:\n"
        "    os.waitpid = lose_ownership\n"
        f"check = cli.run_child([{str(fake)!r}], 5, env={{}}, cwd=pathlib.Path({str(ROOT)!r}), exit_only=True)\n"
        "print(json.dumps({'check': check, 'signals_sent': signals_sent}))\n"
    )
    try:
        done = subprocess.run(
            [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=15,
        )

        assert done.returncode == 0, done.stderr
        data = json.loads(done.stdout)
        check = data["check"]
        assert (check["availability"], check["status"], check["raw_exit"]) == ("unknown", "unknown", None)
        assert check["cleanup_confirmed"] is False
        assert data["signals_sent"] == []
    finally:
        _end_recorded(record)


def test_stuck_reap_after_successful_group_signal_is_bounded_and_unconfirmed():
    harness = (
        "import json, os, pathlib, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "cli.CLEANUP_TIMEOUT_SECONDS = 0.2\n"
        "real_waitpid = os.waitpid\n"
        "seen_pids = []\n"
        "def fake_waitpid(pid, opts):\n"
        "    seen_pids.append(pid)\n"
        "    return (0, 0)\n"
        "os.waitpid = fake_waitpid\n"
        "try:\n"
        f"    check = cli.run_child([sys.executable, '-I', '-c', "
        f"\"print({cli.REPORT_MARKER!r} + '{{\\\"ok\\\": true, \\\"facts\\\": {{}}}}'); raise SystemExit(0)\"], "
        f"5, env={{}}, cwd=pathlib.Path({str(ROOT)!r}))\n"
        "    print(json.dumps({'check': check, 'seen': bool(seen_pids)}))\n"
        "finally:\n"
        "    os.waitpid = real_waitpid\n"
        "    for pid in set(seen_pids):\n"
        "        try:\n"
        "            real_waitpid(pid, 0)\n"
        "        except ChildProcessError:\n"
        "            pass\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=15,
    )

    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout)
    check = data["check"]
    assert data["seen"] is True
    assert (check["availability"], check["status"], check["raw_exit"]) == ("unknown", "unknown", None)
    assert check["cleanup_confirmed"] is False
    assert "could not be reaped" in check["cleanup_error"]
    assert "could not be reaped" in done.stderr


def test_direct_reap_bounded_times_out_under_outside_watchdog():
    harness = (
        "import json, os, subprocess, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "cli.CLEANUP_TIMEOUT_SECONDS = 0.2\n"
        "os.waitpid = lambda pid, opts: (0, 0)\n"
        "class _FakeProcess:\n"
        "    pid = 123456\n"
        "    returncode = None\n"
        "result = cli._reap_bounded(_FakeProcess())\n"
        "print(json.dumps(list(result)))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=15,
    )

    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == ["timeout", None]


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
        f"timeout_probe = cli.run_child([sys.executable, '-I', '-c', 'import signal; signal.pause()'], "
        f"0.2, env={{}}, cwd=pathlib.Path({str(ROOT)!r}))\n"
        f"coll_exit = cli.main(['inventory', '--collect', '--python', sys.executable, "
        f"'--output', {str(output)!r}, {str(project)!r}])\n"
        "print(json.dumps({'probe': probe, 'exit_only': exit_only, "
        "'timeout_probe': timeout_probe, 'coll_exit': coll_exit}))\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=60
    )

    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    assert (result["probe"]["availability"], result["probe"]["status"], result["probe"]["raw_exit"]) == (
        "unknown", "unknown", None
    )
    assert result["probe"]["cleanup_confirmed"] is False
    assert (result["exit_only"]["availability"], result["exit_only"]["status"], result["exit_only"]["raw_exit"]) == (
        "unknown", "unknown", None
    )
    assert result["exit_only"]["cleanup_confirmed"] is False
    assert (
        result["timeout_probe"]["availability"],
        result["timeout_probe"]["status"],
        result["timeout_probe"]["raw_exit"],
    ) == ("unavailable", "timeout", None)
    assert result["timeout_probe"]["cleanup_confirmed"] is False
    report = json.loads(output.read_text())
    assert result["coll_exit"] == cli.EXIT_UNKNOWN == 21
    assert report["collection"]["pytest_exit"] is None
    assert report["collection"]["status"] == "unknown"
    assert report["collection"]["cleanup_confirmed"] is False
    assert "exit status could not be read" in done.stderr


def test_unknown_collection_exit_is_nonzero_even_with_observation_file(tmp_path):
    project = _project(tmp_path, "def test_one():\n    pass\n")
    output = tmp_path / "inventory.json"
    harness = (
        "import json, os, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "real_collect = cli._collect_fixtures\n"
        "def lose_status(*args, **kwargs):\n"
        "    code, observed, timed_out, _ = real_collect(*args, **kwargs)\n"
        "    assert code == 0 and observed is not None\n"
        "    return None, observed, False, 'child ownership was lost (ECHILD)'\n"
        "cli._collect_fixtures = lose_status\n"
        f"exit_code = cli.main(['inventory', '--collect', '--python', sys.executable, "
        f"'--output', {str(output)!r}, {str(project)!r}])\n"
        "print(json.dumps(exit_code))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=60,
    )

    assert done.returncode == 0, done.stderr
    report = json.loads(output.read_text())
    assert json.loads(done.stdout) == cli.EXIT_UNKNOWN == 21
    assert report["collection"]["pytest_exit"] is None
    assert report["collection"]["observed"]["items"] == 1
    assert report["collection"]["status"] == "unknown"
    assert report["collection"]["cleanup_confirmed"] is False
    assert "exit status could not be read" in done.stderr


def test_green_collection_with_unconfirmed_cleanup_exits_unknown_and_keeps_raw_exit(tmp_path):
    project = _project(tmp_path, "def test_one():\n    pass\n")
    output = tmp_path / "inventory.json"
    harness = (
        "import errno, json, os, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "def deny(pgid, sig):\n"
        "    raise PermissionError(errno.EPERM, 'Operation not permitted')\n"
        "os.killpg = deny\n"
        f"exit_code = cli.main(['inventory', '--collect', '--python', sys.executable, "
        f"'--output', {str(output)!r}, {str(project)!r}])\n"
        "print(json.dumps(exit_code))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=60,
    )

    assert done.returncode == 0, done.stderr
    report = json.loads(output.read_text())
    assert json.loads(done.stdout) == cli.EXIT_UNKNOWN == 21
    assert report["collection"]["pytest_exit"] == 0
    assert report["collection"]["observed"]["items"] == 1
    assert report["collection"]["status"] == "unknown"
    assert report["collection"]["cleanup_confirmed"] is False
    assert "EPERM" in report["collection"]["cleanup_error"]
    assert "cleanup could not be confirmed" in done.stderr


def test_failed_collection_with_unconfirmed_cleanup_keeps_pytest_exit(tmp_path):
    project = _project(tmp_path, "import no_such_module_308\n")
    output = tmp_path / "inventory.json"
    harness = (
        "import errno, json, os, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "def deny(pgid, sig):\n"
        "    raise PermissionError(errno.EPERM, 'Operation not permitted')\n"
        "os.killpg = deny\n"
        f"exit_code = cli.main(['inventory', '--collect', '--python', sys.executable, "
        f"'--output', {str(output)!r}, {str(project)!r}])\n"
        "print(json.dumps(exit_code))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=60,
    )

    assert done.returncode == 0, done.stderr
    report = json.loads(output.read_text())
    assert json.loads(done.stdout) == pytest.ExitCode.INTERRUPTED
    assert report["collection"]["pytest_exit"] == pytest.ExitCode.INTERRUPTED
    assert report["collection"]["cleanup_confirmed"] is False
    assert "EPERM" in report["collection"]["cleanup_error"]


def _fake_inventory_python(tmp_path: Path, raw_bytes: bytes, exit_code: int) -> Path:
    fake = tmp_path / "fake_pytest_python"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        "for arg in sys.argv[1:]:\n"
        "    if arg.startswith('--fixture-inventory='):\n"
        f"        pathlib.Path(arg.split('=', 1)[1]).write_bytes({raw_bytes!r})\n"
        f"raise SystemExit({exit_code})\n"
    )
    fake.chmod(0o755)
    return fake


@pytest.mark.parametrize(
    "raw_bytes, child_exit, expected_exit",
    [
        (b"{", 7, 7),
        (b"{", 0, 1),
        (b"[]", 0, 1),
        (b"\xff\xfe", 0, 1),
    ],
    ids=["partial-exit-7", "partial-exit-0", "non-object-exit-0", "invalid-utf8-exit-0"],
)
def test_partial_or_invalid_collection_observation_keeps_raw_exit_and_emits_receipt(
    tmp_path, raw_bytes, child_exit, expected_exit
):
    fake = _fake_inventory_python(tmp_path, raw_bytes, child_exit)
    output = tmp_path / "inventory.json"
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "inventory", "--collect", "--python", str(fake),
         "--output", str(output)],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )

    assert done.returncode == expected_exit, done.stderr
    assert output.exists(), "inventory receipt was not emitted"
    report = json.loads(output.read_text())
    assert report["collection"]["pytest_exit"] == child_exit
    assert report["collection"]["observed"] is None


def test_partial_collection_observation_with_lost_status_exits_unknown_and_emits_receipt(tmp_path):
    ready = tmp_path / "wrote_partial"
    fake = tmp_path / "fake_pytest_python"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        "for arg in sys.argv[1:]:\n"
        "    if arg.startswith('--fixture-inventory='):\n"
        "        pathlib.Path(arg.split('=', 1)[1]).write_bytes(b'{')\n"
        f"pathlib.Path({str(ready)!r}).touch()\n"
        "raise SystemExit(0)\n"
    )
    fake.chmod(0o755)
    output = tmp_path / "inventory.json"
    harness = (
        "import json, os, pathlib, sys, threading\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        f"ready = pathlib.Path({str(ready)!r})\n"
        "def lose_ownership(*args, **kwargs):\n"
        "    import time\n"
        "    deadline = time.monotonic() + 30\n"
        "    while not ready.exists():\n"
        "        assert time.monotonic() < deadline, 'fake child never wrote partial file'\n"
        "        threading.Event().wait(0.01)\n"
        "    raise ChildProcessError(10, 'No child processes')\n"
        "if hasattr(os, 'waitid'):\n"
        "    os.waitid = lose_ownership\n"
        "else:\n"
        "    os.waitpid = lose_ownership\n"
        f"exit_code = cli.main(['inventory', '--collect', '--python', {str(fake)!r}, "
        f"'--output', {str(output)!r}])\n"
        "print(json.dumps(exit_code))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=60,
    )

    assert done.returncode == 0, done.stderr
    assert output.exists(), "inventory receipt was not emitted"
    report = json.loads(output.read_text())
    assert json.loads(done.stdout) == cli.EXIT_UNKNOWN == 21
    assert report["collection"]["pytest_exit"] is None
    assert report["collection"]["observed"] is None
    assert report["collection"]["status"] == "unknown"
    assert report["collection"]["cleanup_confirmed"] is False
    assert "exit status could not be read" in done.stderr


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="requires POSIX SIGCHLD")
def test_no_waitid_under_sigchld_ignored_never_reports_success(tmp_path):
    harness = (
        "import json, os, pathlib, signal, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "if hasattr(os, 'waitid'):\n"
        "    del os.waitid\n"
        "signal.signal(signal.SIGCHLD, signal.SIG_IGN)\n"
        "signals_sent = []\n"
        "os.killpg = lambda pgid, sig: signals_sent.append(('killpg', pgid, sig))\n"
        "os.kill = lambda pid, sig: signals_sent.append(('kill', pid, sig))\n"
        f"check = cli.run_child([sys.executable, '-I', '-c', 'raise SystemExit(0)'], "
        f"5, env={{}}, cwd=pathlib.Path({str(ROOT)!r}), exit_only=True)\n"
        "print(json.dumps({'check': check, 'signals_sent': signals_sent}))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=15,
    )

    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout)
    check = data["check"]
    assert (check["availability"], check["status"], check["raw_exit"]) == ("unknown", "unknown", None)
    assert check["cleanup_confirmed"] is False
    assert data["signals_sent"] == []


# Preservation controls: isolation, high fds, PATH/exec/cwd, bounded capture


def test_child_does_not_inherit_extra_open_descriptors():
    read_fd, write_fd = os.pipe()
    try:
        os.set_inheritable(write_fd, True)
        code = (
            "import json, os\n"
            f"try:\n    os.fstat({write_fd})\n    inherited = True\n"
            "except OSError:\n    inherited = False\n"
            f"print({cli.REPORT_MARKER!r} + json.dumps({{'ok': True, 'facts': {{'inherited': inherited}}}}))\n"
        )
        check = _raw(code)
    finally:
        os.close(read_fd)
        os.close(write_fd)

    assert (check["availability"], check["raw_exit"]) == ("available", 0)
    assert check["facts"] == {"inherited": False}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX controlling terminal test")
def test_child_runs_in_a_new_session_without_controlling_terminal():
    import pty

    harness = (
        "import fcntl, json, os, pathlib, sys, termios\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
        "with open('/dev/tty', 'r+b', buffering=0):\n"
        "    parent_has_ctty = True\n"
        "parent_sid = os.getsid(0)\n"
        "probe = (\n"
        "    'import json, os\\n'\n"
        "    'try:\\n'\n"
        "    '    with open(\"/dev/tty\", \"r+b\", buffering=0): has_ctty = True\\n'\n"
        "    'except OSError: has_ctty = False\\n'\n"
        f"    'print({json.dumps(cli.REPORT_MARKER)} + json.dumps({{\"ok\": True, "
        "\"facts\": {\"sid\": os.getsid(0), \"has_ctty\": has_ctty}}))\\n'\n"
        ")\n"
        f"check = cli.run_child([sys.executable, '-I', '-c', probe], 10, env={{}}, "
        f"cwd=pathlib.Path({str(ROOT)!r}))\n"
        "sys.stdout.write(json.dumps({'parent_sid': parent_sid, 'parent_has_ctty': parent_has_ctty, "
        "'check': check}) + '\\n')\n"
    )
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", harness],
            stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, cwd=ROOT, start_new_session=True,
        )
        os.close(slave)
        slave = -1
        out, err = proc.communicate(timeout=30)
    finally:
        if slave >= 0:
            os.close(slave)
        os.close(master)

    assert proc.returncode == 0, err
    data = json.loads(out)
    assert data["parent_has_ctty"] is True
    assert data["check"]["availability"] == "available"
    assert data["check"]["facts"]["has_ctty"] is False
    assert data["check"]["facts"]["sid"] != data["parent_sid"]


def test_child_launches_with_high_numbered_descriptors_open():
    # Run in a child process so raising a low soft RLIMIT_NOFILE (e.g. 1024 on
    # hosted Linux runners) never mutates the pytest worker's descriptor limit.
    harness = (
        "import json, os, pathlib, resource, sys\n"
        "from tests.helpers.cli_loader import load_script\n"
        "cli = load_script('test-capabilities')\n"
        "soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)\n"
        "target = 2048\n"
        "if soft < target:\n"
        "    new_soft = target if hard == resource.RLIM_INFINITY else min(target, hard)\n"
        "    assert new_soft > 1025, f'RLIMIT_NOFILE hard limit too low ({hard})'\n"
        "    resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))\n"
        "opened = []\n"
        "try:\n"
        "    while True:\n"
        "        fd = os.open(os.devnull, os.O_RDONLY)\n"
        "        opened.append(fd)\n"
        "        if fd > 1024:\n"
        "            break\n"
        f"    check = cli.run_child([sys.executable, '-I', '-c', 'raise SystemExit(0)'], "
        f"10, env={{}}, cwd=pathlib.Path({str(ROOT)!r}), exit_only=True)\n"
        "finally:\n"
        "    for fd in opened:\n"
        "        os.close(fd)\n"
        "print(json.dumps({'max_fd': opened[-1], 'check': check}))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=30,
    )

    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout)
    assert data["max_fd"] > 1024
    check = data["check"]
    assert (check["availability"], check["status"], check["raw_exit"]) == ("available", "available", 0)


def test_high_descriptor_test_passes_under_hard_limit_1040():
    harness = (
        "import resource, sys\n"
        "import importlib.util\n"
        f"spec = importlib.util.spec_from_file_location('cap_cli_test', {__file__!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "_, hard = resource.getrlimit(resource.RLIMIT_NOFILE)\n"
        "assert hard == resource.RLIM_INFINITY or hard >= 1040, f'hard limit {hard} < 1040'\n"
        "resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1040))\n"
        "mod.test_child_launches_with_high_numbered_descriptors_open()\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", harness], cwd=ROOT, capture_output=True, text=True, timeout=30,
    )

    assert done.returncode == 0, done.stderr


def test_exec_errors_path_precedence_and_cwd(tmp_path):
    not_exec = tmp_path / "not_exec"
    not_exec.write_text("#!/bin/sh\nexit 0\n")
    not_exec.chmod(0o644)
    first_dir = tmp_path / "bin1"
    second_dir = tmp_path / "bin2"
    first_dir.mkdir()
    second_dir.mkdir()
    # Invalid executable format (ENOEXEC) in first PATH directory must fall through.
    bad_exec = first_dir / "mytool"
    bad_exec.write_bytes(b"\x00\x01\x02\x03not-a-valid-binary")
    bad_exec.chmod(0o755)
    good_exec = second_dir / "mytool"
    good_exec.write_text("#!/bin/sh\nexit 0\n")
    good_exec.chmod(0o755)
    sub = tmp_path / "sub"
    sub.mkdir()
    env_tool = tmp_path / "check_env"
    env_tool.write_text(
        "#!/bin/sh\n"
        f"printf '%s{{\"ok\": true, \"facts\": {{\"cwd\": \"%s\", \"val\": \"%s\"}}}}\\n' "
        f"'{cli.REPORT_MARKER}' \"$(pwd)\" \"$PROBE_VAL\"\n"
    )
    env_tool.chmod(0o755)

    assert cli.run_child([str(tmp_path / "missing")], 5, env={}, cwd=ROOT)["status"] == "absent"
    assert cli.run_child([str(not_exec)], 5, env={}, cwd=ROOT)["status"] == "permission_denied"
    assert cli.run_child([str(good_exec)], 5, env={}, cwd=tmp_path / "no_such_dir")["status"] == "absent"
    rel_path = os.path.relpath(second_dir, ROOT)
    assert (
        cli.run_child(["mytool"], 5, env={"PATH": rel_path}, cwd=ROOT, exit_only=True)["status"] == "available"
    )
    path_value = os.pathsep.join([str(first_dir), str(second_dir)])
    assert (
        cli.run_child(["mytool"], 5, env={"PATH": path_value}, cwd=ROOT, exit_only=True)["status"] == "available"
    )
    env_check = cli.run_child([str(env_tool)], 5, env={"PROBE_VAL": "ok-308"}, cwd=sub)
    assert (env_check["availability"], env_check["raw_exit"]) == ("available", 0)
    assert env_check["facts"] == {"cwd": str(sub), "val": "ok-308"}


def test_noisy_child_output_read_is_bounded():
    limit = cli.OUTPUT_LIMIT_BYTES
    code = (
        f"import sys; sys.stdout.write('x' * {limit * 2}); "
        f"sys.stdout.write('\\n' + {cli.REPORT_MARKER!r} + '{{\"ok\": true, \"facts\": {{}}}}\\n')"
    )
    check = _raw(code)

    # Report line after OUTPUT_LIMIT_BYTES must not be read.
    assert (check["availability"], check["status"], check["raw_exit"]) == ("unknown", "unknown", 0)


def test_session_setup_failure_surfaces_without_running_command(tmp_path, monkeypatch):
    marker = tmp_path / "ran"

    def fail_session(*args, **kwargs):
        assert kwargs.get("start_new_session") is True
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(cli.subprocess, "Popen", fail_session)
    check = _raw(f"import pathlib; pathlib.Path({str(marker)!r}).touch()")

    assert (check["availability"], check["status"], check["raw_exit"]) == (
        "unavailable", "permission_denied", None
    )
    assert not marker.exists()
