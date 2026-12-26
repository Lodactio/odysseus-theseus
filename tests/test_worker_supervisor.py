"""Worker processes: what a caller gets when one of them misbehaves.

Every test starts real processes. The operations are in
``tests/helpers/worker_operations.py``.
"""
import asyncio
import json
import logging
import os
import signal
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from core.platform_compat import pid_alive
from src import process_ownership, worker_supervisor
from src.execution import wire
from src.execution.errors import ErrorCode, ExecutionError
from tests.helpers import worker_operations

ROOT = Path(__file__).resolve().parents[1]
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX signals, groups or links")
linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a Linux kernel feature")
LIMIT = 30


@dataclass(frozen=True)
class Script(worker_supervisor.WorkerKind):
    """A worker started from other code than the app's own."""

    arguments: tuple = (str(ROOT / "tests" / "helpers" / "worker_operations.py"),)

    def command(self):
        return [super().command()[0], *self.arguments]


def misbehaving(*, ready=None, answer=b""):
    """A worker that sends ``ready``, waits for work and sends ``answer`` as it is."""
    ready = ready or {"type": "ready", "protocol": wire.PROTOCOL_VERSION, "kind": "test", "version": 1}
    code = (
        "import os, sys, threading\n"
        f"os.write(1, {wire.encode(ready)!r})\n"
        f"sys.stdin.buffer.raw.read(4) and os.write(1, {answer!r})\n"
        "threading.Event().wait(600)\n"
    )
    return Script("test", 1, "", ("-c", code))


def framed(value):
    body = json.dumps(value).encode()
    return struct.pack(">I", len(body)) + body


@pytest.fixture
def settings(monkeypatch, tmp_path):
    from src import constants
    from src.settings import DEFAULT_SETTINGS

    monkeypatch.setattr(constants, "WORKERS_DIR", str(tmp_path / "data" / "workers"))
    values = {key: DEFAULT_SETTINGS[key] for key in worker_supervisor.SETTING_RANGES}
    values["worker_stop_grace_seconds"] = 0.3
    monkeypatch.setattr(worker_supervisor, "setting", values.__getitem__)
    return values


@pytest.fixture
def make(settings):
    made = []

    def make(kind=None):
        made.append(worker_supervisor.Supervisor(kind or Script("test", worker_operations.VERSION, "")))
        return made[-1]

    yield make
    for supervisor in made:
        supervisor.shutdown()


@pytest.fixture
def workers(make):
    return make()


def reserve(supervisor, operation, params=None, input_bytes=0, *, changes=False, time_limit=0):
    return supervisor.reserve(operation, params=params or {}, input_bytes=input_bytes, changes=changes,
                              time_limit=time_limit)


def start(supervisor, operation, params=None, inputs=None, **options):
    inputs = inputs or {}
    work = reserve(supervisor, operation, params, sum(map(len, inputs.values())), **options)
    for name, data in inputs.items():
        with work.open_input(name) as file:
            file.write(data)
    work.submit()
    return work


def do(supervisor, operation, params=None, inputs=None, **options):
    """The result, with the content of its files."""
    work = start(supervisor, operation, params, inputs, **options)
    try:
        result = work.future.result(LIMIT)
        return worker_supervisor.WorkResult(result.values, {name: f.read() for name, f in result.files.items()})
    finally:
        work.close()


def error_of(work):
    error = work.future.exception(LIMIT)
    assert isinstance(error, ExecutionError)
    return error


def eventually(check):
    deadline = time.monotonic() + LIMIT
    pause = threading.Event()
    while not (value := check()):
        assert time.monotonic() < deadline, "it did not happen"
        pause.wait(0.01)
    return value


def started_pid(path):
    return int(eventually(lambda: path.exists() and path.read_text()))


def gone(pid):
    if os.name == "nt":
        # An ended process can still be looked up while anyone holds a handle to it.
        return not pid_alive(pid)
    try:
        return process_ownership.start_token(pid) is None or worker_supervisor.process_lifecycle.is_zombie(pid)
    except process_ownership.InspectionUnavailable:
        return False


def files_left(supervisor):
    home = supervisor._home
    return [p for p in home.iterdir() if p.is_dir()] if home else []


def last_end(supervisor):
    return eventually(lambda: supervisor.snapshot()["ended_workers"])[-1]


# Ordinary work

def test_a_worker_does_the_work_and_is_used_again(workers):
    first = do(workers, "echo", {"n": 1}).values
    second = do(workers, "echo", {"n": 2}).values
    assert (first["params"], second["params"]) == ({"n": 1}, {"n": 2})
    assert first["pid"] == second["pid"] != os.getpid()


def test_files_go_in_and_come_out_and_are_deleted(workers):
    data = os.urandom(3_000_000)
    assert do(workers, "copy", inputs={"input": data}).files == {"output": data}
    assert files_left(workers) == []


def test_run_serves_async_callers(workers):
    assert asyncio.run(reserve(workers, "echo", {"n": 3}).run()).values["params"] == {"n": 3}


def test_an_idle_worker_ends(workers, settings):
    settings["compute_worker_idle_seconds"] = 0
    pid = do(workers, "echo").values["pid"]
    assert last_end(workers) | {"ended_at": ""} == {
        "worker": last_end(workers)["worker"], "pid": pid, "ended_at": "", "reason": "idle", "exit_code": 0, "works": 1}
    assert gone(pid)


def test_a_worker_gets_no_secret_of_the_app(workers, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("DATABASE_URL", "secret")
    names = do(workers, "environment").values["names"]
    assert "PATH" in names
    assert not {"OPENAI_API_KEY", "DATABASE_URL"} & set(names)


def test_the_compute_worker_loads_no_app_code():
    script = ("import sys, src.compute_worker, PIL.ImageFilter\n"
              "print('\\n'.join(m for m in sys.modules if m.split('.')[0] in "
              "('src', 'core', 'routes', 'services', 'app', 'sqlalchemy', 'fastapi')))")
    loaded = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True,
                            cwd=ROOT).stdout.split()
    assert {m for m in loaded if not m.startswith("src.execution")} == {"src", "src.compute_worker"}


# Messages

def test_a_library_that_prints_does_not_damage_the_answer(workers, caplog):
    caplog.set_level(logging.INFO, "src.worker_supervisor")
    assert do(workers, "print_natively").values == {"input_is_empty": True}
    assert do(workers, "echo", {"n": 1}).values["params"] == {"n": 1}
    eventually(lambda: all(text in caplog.text for text in ("library output", "python output", "program output")))


def test_a_request_that_is_too_large_fails_alone(workers):
    pid = do(workers, "echo").values["pid"]
    with pytest.raises(ExecutionError) as refused:
        start(workers, "echo", {"text": "x" * wire.MAX_MESSAGE_BYTES})
    assert refused.value.code is ErrorCode.INVALID_REQUEST
    assert do(workers, "echo").values["pid"] == pid


def test_an_unknown_operation_and_a_too_large_answer_fail_alone(workers):
    pid = do(workers, "echo").values["pid"]
    assert error_of(start(workers, "no such thing")).code is ErrorCode.INVALID_REQUEST
    assert error_of(start(workers, "large_answer")).code is ErrorCode.UNAVAILABLE
    assert do(workers, "echo").values["pid"] == pid


@pytest.mark.parametrize("answer", [
    struct.pack(">I", wire.MAX_MESSAGE_BYTES + 1),
    struct.pack(">I", 5) + b"hello",
    framed(["a", "list"]),
    framed({"type": "surprise"}),
    framed({"type": "done", "id": "another", "result": {}, "files": []}),
    framed({"type": "done", "id": 5, "result": {}, "files": []}),
    framed({"type": "failed", "id": "x", "error": {"code": 1}}),
    framed({"type": "done", "id": "x", "result": {}, "files": [{"name": "../x", "size": 1, "sha256": "0" * 64}]}),
])
def test_an_answer_that_is_not_valid_ends_the_worker(make, answer):
    supervisor = make(misbehaving(answer=answer))
    error = error_of(start(supervisor, "echo"))
    assert (error.code, error.detail) == (ErrorCode.UNAVAILABLE, "bad_answer")
    assert last_end(supervisor)["reason"] == "bad_answer"
    assert gone(last_end(supervisor)["pid"])


@pytest.mark.parametrize("difference", [{"protocol": wire.PROTOCOL_VERSION + 1}, {"version": 2}, {"kind": "other"}])
def test_a_worker_of_another_version_is_refused(make, difference):
    ready = {"type": "ready", "protocol": wire.PROTOCOL_VERSION, "kind": "test", "version": 1}
    supervisor = make(misbehaving(ready=ready | difference))
    error = error_of(start(supervisor, "echo"))
    assert (error.code, error.detail) == (ErrorCode.UNAVAILABLE, "version")
    assert "Restart" in error.message


def test_a_worker_that_cannot_start(make, settings):
    error = error_of(start(make(Script("test", 1, "", ("-c", "raise SystemExit(1)"))), "echo"))
    assert (error.code, error.detail) == (ErrorCode.UNAVAILABLE, "start_failed")
    settings["worker_start_timeout_seconds"] = 0.5
    error = error_of(start(make(Script("test", 1, "", ("-c", "import time; time.sleep(600)"))), "echo"))
    assert (error.code, error.detail) == (ErrorCode.UNAVAILABLE, "start_failed")


# Failures

def test_a_crash_fails_one_piece_of_work_and_the_next_gets_a_new_worker(workers):
    pid = do(workers, "echo").values["pid"]
    error = error_of(start(workers, "crash"))
    assert (error.code, error.detail) == (ErrorCode.UNAVAILABLE, "crashed")
    assert do(workers, "echo").values["pid"] != pid
    ended = last_end(workers)
    assert (ended["reason"], ended["exit_code"], ended["pid"]) == ("crashed", 9, pid)
    assert workers.snapshot()["workers_ended_unexpectedly"] == 1


def test_a_crash_during_a_change_leaves_the_outcome_unknown(workers):
    error = error_of(start(workers, "crash", changes=True))
    assert (error.code, error.detail) == (ErrorCode.OUTCOME_UNKNOWN, "crashed")


def test_a_worker_that_ends_between_two_pieces_of_work_is_replaced(workers):
    pid = do(workers, "echo").values["pid"]
    (idle,) = workers._workers.values()
    os.kill(pid, signal.SIGTERM)
    eventually(idle.exited)
    assert do(workers, "echo").values["pid"] != pid


def test_memory_problems_are_told_apart(workers, monkeypatch, tmp_path):
    for operation, detail in (("memory_error", "out_of_memory"), ("gpu_memory_error", "gpu_out_of_memory")):
        error = error_of(start(workers, operation))
        assert (error.code, error.detail) == (ErrorCode.OVERLOADED, detail)
        assert last_end(workers)["reason"] == detail


@linux_only
def test_a_kill_counts_as_memory_only_when_the_system_counted_one(workers, monkeypatch, tmp_path):
    kills = [4]
    monkeypatch.setattr(worker_supervisor, "_oom_kills", lambda: kills[0])
    for counted, detail in ((0, "crashed"), (1, "probably_out_of_memory")):
        marker = tmp_path / detail
        work = start(workers, "hang", {"started": str(marker)})
        pid = started_pid(marker)
        kills[0] += counted
        os.kill(pid, signal.SIGKILL)
        error = error_of(work)
        assert (error.code, error.detail) == (ErrorCode.UNAVAILABLE, detail)
        assert last_end(workers)["reason"] == detail


def test_the_text_of_an_unexpected_error_is_not_shown_or_logged(workers, caplog):
    caplog.set_level(logging.INFO, "src.worker_supervisor")
    error = error_of(start(workers, "error_with_private_text", {"text": "private text"}))
    assert (error.code, error.detail) == (ErrorCode.UNAVAILABLE, "failed")
    eventually(lambda: "RuntimeError" in caplog.text)
    assert "private text" not in caplog.text + error.message


def test_an_error_inside_theseus_leaves_no_worker_behind(workers, monkeypatch):
    def broken(*_):
        raise RuntimeError("a mistake in this file")

    with monkeypatch.context() as patch:
        patch.setattr(workers, "_ask", broken)
        error = error_of(start(workers, "echo"))
    assert (error.code, error.detail) == (ErrorCode.UNAVAILABLE, "internal_error")
    assert gone(last_end(workers)["pid"]) and not workers.snapshot()["workers"]
    assert do(workers, "echo", {"n": 1}).values["params"] == {"n": 1}


def test_a_request_is_measured_with_its_real_folder(workers):
    """What was accepted must also fit when it is sent."""
    text = "x" * (wire.MAX_MESSAGE_BYTES - 200)
    while True:
        try:
            work = start(workers, "echo_length", {"text": text})
        except ExecutionError:
            text = text[:-1]
            continue
        assert work.future.result(LIMIT).values == {"length": len(text)}
        return


@pytest.mark.parametrize("name, warm", [
    ("worker-slot", False), ("worker-starter", False), ("-out", False), ("-log", False),
    ("Timer", False), ("Timer", True)])
def test_a_thread_that_cannot_start_fails_one_piece_of_work(workers, monkeypatch, name, warm):
    begin, processes = threading.Thread.start, []
    popen = subprocess.Popen

    def start_thread(thread):
        if name in thread.name or name == type(thread).__name__:
            raise RuntimeError("can't start new thread")
        begin(thread)

    def start_process(*args, **options):
        process = popen(*args, **options)
        if "worker_operations.py" in str(args[0]):  # macOS also runs ps, to identify a process
            processes.append(process)
        return process

    monkeypatch.setattr(worker_supervisor.subprocess, "Popen", start_process)
    if warm:
        do(workers, "echo")
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", start_thread)
        error = error_of(start(workers, "echo"))
        assert error.code is ErrorCode.UNAVAILABLE
        assert error.detail == ("internal_error" if name == "Timer" else "start_failed")
        assert all(process.poll() is not None for process in processes)
    count = len(processes)
    assert count == (name in ("-out", "-log", "Timer"))
    assert do(workers, "echo", {"n": 1}).values["params"] == {"n": 1}
    assert len(processes) == count + 1


def test_a_slot_that_fails_ends_its_worker_and_does_not_block_later_work(workers, monkeypatch):
    def broken(*_):
        raise RuntimeError("a mistake in this file")

    pid = do(workers, "echo").values["pid"]
    with monkeypatch.context() as patch:
        patch.setattr(workers, "_do", broken)
        assert error_of(start(workers, "echo")).detail == "internal_error"
    assert gone(pid)
    assert do(workers, "echo", {"n": 1}).values["params"] == {"n": 1}
    assert len(workers.snapshot()["workers"]) == 1


def test_waiting_work_fails_when_no_slot_is_left_to_do_it(workers, monkeypatch):
    begin, failing = threading.Thread.start, threading.Event()

    def broken(*_):
        failing.wait(LIMIT)
        raise RuntimeError("a mistake in this file")

    def start_thread(thread):
        if failing.is_set() and "worker-slot" in thread.name:
            raise RuntimeError("can't start new thread")
        begin(thread)

    monkeypatch.setattr(workers, "_do", broken)
    monkeypatch.setattr(threading.Thread, "start", start_thread)
    first, waiting = start(workers, "echo"), start(workers, "echo")
    failing.set()
    assert error_of(first).detail == "internal_error"
    assert error_of(waiting).detail == "start_failed"
    assert workers.snapshot()["accepted"] == 0


def test_a_stop_lets_a_second_change_finish_too(tmp_path):
    """Theseus sends the next request as soon as it has the answer to the last."""
    code = f"""
import sys, threading
sys.path.insert(0, {str(ROOT)!r})
from src.execution import wire, worker
read, send, taken, calls = wire.read_from_app, worker._send, threading.Event(), []
def counted_read(stream):
    calls.append(1)
    if len(calls) == 3:
        taken.set()  # both requests are taken in
    return read(stream)
def slow_send(outbox, message):
    send(outbox, message)
    if b'"done"' in message:
        taken.wait({LIMIT})
wire.read_from_app, worker._send = counted_read, slow_send
def second(work):
    print("busy", file=sys.stderr, flush=True)
    work.stopping.wait({LIMIT})
    return {{}}
worker.main("test", 1, {{"first": lambda work: {{}}, "second": second}}, sys.argv[1:])
"""
    process = subprocess.Popen([sys._base_executable if os.name == "nt" else sys.executable, "-c", code, str(os.getpid())],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    with process:
        for name in ("first", "second"):
            process.stdin.write(wire.encode({
                "type": "run", "id": name, "operation": name, "params": {}, "folder": str(tmp_path),
                "changes": True, "max_output_bytes": 0}))
        assert wire.read_from_worker(process.stdout)["type"] == "ready"
        assert wire.read_from_worker(process.stdout)["id"] == "first"
        assert process.stderr.readline().strip() == b"busy"
        process.stdin.write(wire.encode({"type": "stop"}))
        answer = wire.read_from_worker(process.stdout)
        assert answer and (answer["type"], answer["id"]) == ("done", "second")


# Files

def test_a_half_written_file_never_gets_its_name(workers, monkeypatch):
    seen = []
    delete = worker_supervisor._delete
    monkeypatch.setattr(worker_supervisor, "_delete",
                        lambda folder: (seen.extend(p.name for p in folder.iterdir()), delete(folder)))
    assert error_of(start(workers, "half_a_file")).detail == "crashed"
    assert seen == [".output.partial"]
    assert files_left(workers) == []


@pytest.mark.parametrize("operation", ["wrong_hash", pytest.param("link_outside", marks=posix_only)])
def test_a_file_that_is_not_what_was_named_is_refused(workers, operation):
    assert error_of(start(workers, operation)).detail == "bad_answer"


@posix_only
def test_only_this_account_can_read_the_files(workers, tmp_path):
    marker = tmp_path / "started"
    work = start(workers, "hang", {"started": str(marker)}, {"input": b"x"})
    started_pid(marker)
    for folder in (worker_supervisor._root(), workers._home, work.folder):
        assert folder.stat().st_mode & 0o077 == 0


# Stopping

@pytest.mark.parametrize("operation", ["hang", "hang_without_releasing_python"])
def test_cancel_ends_the_process(workers, tmp_path, operation):
    marker = tmp_path / "started"
    work = start(workers, operation, {"started": str(marker)})
    pid = started_pid(marker)
    work.cancel()
    assert error_of(work).code is ErrorCode.CANCELLED
    assert gone(pid)
    assert last_end(workers)["reason"] == "stopped"
    assert do(workers, "echo").values["pid"] != pid


def test_a_cancelled_async_caller_stops_the_work(workers, tmp_path):
    marker = tmp_path / "started"

    async def scenario():
        task = asyncio.create_task(reserve(workers, "hang", {"started": str(marker)}).run())
        pid = await asyncio.to_thread(started_pid, marker)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.to_thread(eventually, lambda: gone(pid))

    asyncio.run(scenario())


def test_the_time_limit_ends_the_process(workers, tmp_path):
    marker = tmp_path / "started"
    error = error_of(start(workers, "hang", {"started": str(marker)}, time_limit=0.5))
    assert (error.code, error.detail) == (ErrorCode.TIMED_OUT, "time_limit")
    assert gone(started_pid(marker))


def test_a_change_that_finishes_late_stays_unknown_but_is_recorded(workers, tmp_path):
    marker = tmp_path / "started"
    error = error_of(start(workers, "finish_after_stop", {"started": str(marker)}, changes=True, time_limit=0.5))
    assert (error.code, error.detail) == (ErrorCode.OUTCOME_UNKNOWN, "time_limit")
    assert workers.snapshot()["recent_work"][-1]["late_answer"] == "done"


def test_stopping_also_ends_a_program_the_work_started(workers, tmp_path):
    marker = tmp_path / "started"
    work = start(workers, "start_program", {"started": str(marker)})
    program = started_pid(marker)
    work.cancel()
    error_of(work)
    eventually(lambda: gone(program))


# The queue

def test_a_full_queue_refuses_at_once_and_a_cancelled_place_is_free_again(workers, settings, tmp_path):
    settings["compute_queue_max"] = 1
    marker = tmp_path / "started"
    running = start(workers, "hang", {"started": str(marker)})
    waiting = start(workers, "echo", inputs={"input": b"x"})
    with pytest.raises(ExecutionError) as refused:
        start(workers, "echo")
    assert (refused.value.code, refused.value.detail) == (ErrorCode.OVERLOADED, "queue_full")
    started_pid(marker)
    folder = waiting.folder
    waiting.cancel()
    assert waiting.future.exception(0).code is ErrorCode.CANCELLED
    assert not folder.exists()
    waiting = start(workers, "echo", {"n": 1})
    running.cancel()
    assert waiting.future.result(LIMIT).values["params"] == {"n": 1}


def test_disk_is_reserved_before_anything_is_written(workers, settings):
    settings["compute_queue_max_mb"] = 1
    first = reserve(workers, "copy", input_bytes=700_000)
    assert files_left(workers) == []
    with pytest.raises(ExecutionError) as refused:
        reserve(workers, "copy", input_bytes=700_000)
    assert (refused.value.code, refused.value.detail) == (ErrorCode.OVERLOADED, "queue_full")
    first.close()
    reserve(workers, "copy", input_bytes=700_000).close()


def test_a_single_input_has_a_limit_too(workers, settings):
    settings["compute_input_max_mb"] = 2
    for queue_limit, allowed in ((1, 1), (0, 2), (5, 2)):
        settings["compute_queue_max_mb"] = queue_limit
        with pytest.raises(ExecutionError) as refused:
            reserve(workers, "copy", input_bytes=allowed * 1024 * 1024 + 1)
        assert (refused.value.code, refused.value.detail) == (ErrorCode.INVALID_REQUEST, "too_large")
        assert f"{allowed} MB" in refused.value.message
        unknown = reserve(workers, "copy", input_bytes=None)
        assert unknown.input_bytes == allowed * 1024 * 1024
        unknown.close()


def test_input_cannot_grow_past_what_was_reserved(workers):
    work = reserve(workers, "copy", input_bytes=10)
    with work.open_input("a") as first:
        first.write(b"12345678")
    with work.open_input("b") as second, pytest.raises(ExecutionError) as refused:
        second.write(b"123")
    assert refused.value.detail == "too_large"
    work.close()
    assert workers.snapshot()["accepted"] == 0


def test_a_result_that_is_too_large_is_stopped_while_it_is_written(workers, settings):
    settings["compute_output_max_mb"] = 1
    error = error_of(start(workers, "copy", inputs={"input": b"x" * 1_100_000}))
    assert (error.code, error.detail) == (ErrorCode.INVALID_REQUEST, "too_large")
    assert files_left(workers) == []
    assert len(do(workers, "copy", inputs={"input": b"x" * 1_000_000}).files["output"]) == 1_000_000


def test_a_result_keeps_its_place_until_it_was_sent(workers, settings):
    settings["compute_queue_max"] = 0
    work = start(workers, "copy", inputs={"input": b"picture"})
    result = work.future.result(LIMIT)
    assert workers.snapshot()["accepted_bytes"] == 2 * len(b"picture")
    with pytest.raises(ExecutionError):
        reserve(workers, "echo")
    assert result.files["output"].read() == b"picture"
    work.close()
    assert files_left(workers) == [] and workers.snapshot()["accepted"] == 0
    work.close()


def test_results_nobody_reads_hold_back_the_next_work(workers, settings):
    settings["compute_queue_max_mb"] = settings["compute_output_max_mb"] = 1
    data = b"x" * 300_000
    unread = [start(workers, "copy", {"times": 3}, {"input": data}) for _ in range(3)]
    unread[0].future.result(LIMIT)
    # 900 KB of input and 900 KB of results are over the limit of 1 MB.
    with pytest.raises(TimeoutError):
        unread[1].future.result(1)
    assert workers.snapshot()["accepted_bytes"] == 1_800_000
    for work in unread:
        work.future.result(LIMIT)
        work.close()
    assert workers.snapshot()["accepted"] == 0


def test_raising_the_disk_limit_starts_work_that_waits_for_it(workers, settings):
    settings["compute_queue_max_mb"] = settings["compute_output_max_mb"] = 1
    first, second = (start(workers, "copy", {"times": 3}, {"input": b"x" * 300_000}) for _ in range(2))
    first.future.result(LIMIT)
    with pytest.raises(TimeoutError):
        second.future.result(0.5)
    settings["compute_queue_max_mb"] = 2
    second.future.result(LIMIT)
    for work in (first, second):
        work.close()


def test_closing_work_at_any_moment_frees_its_place(workers, tmp_path):
    nothing_sent = reserve(workers, "copy", input_bytes=5)
    half_sent = reserve(workers, "copy", input_bytes=5)
    file = half_sent.open_input("input")
    marker = tmp_path / "started"
    running = start(workers, "hang", {"started": str(marker)})
    started_pid(marker)
    waiting = start(workers, "echo")
    for work in (nothing_sent, half_sent, waiting, running):
        work.close()
        assert error_of(work).code is ErrorCode.CANCELLED
    assert workers.snapshot()["accepted"] == 0 and files_left(workers) == []
    with pytest.raises(ValueError):
        file.write(b"late")
    with pytest.raises(ExecutionError):
        nothing_sent.open_input("input")


@linux_only
def test_a_full_disk_is_named(workers):
    """/dev/full accepts no byte, as a full disk does."""
    work = reserve(workers, "copy", input_bytes=2_000_000)
    (work.open_input("other")).close()
    (work.folder / "input").symlink_to("/dev/full")
    with pytest.raises(ExecutionError) as refused, work.open_input("input") as file:
        file.write(b"x" * 1_000_000)
    assert (refused.value.code, refused.value.detail) == (ErrorCode.UNAVAILABLE, "disk_full")
    work.close()
    error = error_of(start(workers, "full_disk"))
    assert (error.code, error.detail) == (ErrorCode.UNAVAILABLE, "disk_full")


def test_more_processes_work_at_the_same_time(workers, settings, tmp_path):
    settings["compute_worker_processes"] = 2
    markers = [tmp_path / "a", tmp_path / "b"]
    work = [start(workers, "hang", {"started": str(marker)}) for marker in markers]
    assert len({started_pid(marker) for marker in markers}) == 2
    for one in work:
        one.cancel()


def test_raising_the_number_of_processes_helps_work_that_already_waits(workers, settings, tmp_path):
    markers = [tmp_path / name for name in "abc"]
    first = start(workers, "echo")
    work = [start(workers, "hang", {"started": str(marker)}) for marker in markers]
    started_pid(markers[0])
    settings["compute_worker_processes"] = 3
    first.future.result(LIMIT)
    work[0].cancel()
    assert len({started_pid(marker) for marker in markers[1:]}) == 2
    for one in work:
        one.close()


def test_records_hold_no_content(workers):
    do(workers, "copy", {"note": "private"}, {"input": b"private"})
    snapshot = workers.snapshot()
    assert "private" not in json.dumps(snapshot)
    record = snapshot["recent_work"][-1]
    assert (record["operation"], record["outcome"], record["detail"]) == ("copy", "done", None)


# The life of the app

def test_shutdown_ends_everything_and_refuses_more(workers, tmp_path):
    marker = tmp_path / "started"
    running = start(workers, "hang", {"started": str(marker)})
    waiting = start(workers, "echo")
    pid, home = started_pid(marker), workers._home
    workers.shutdown()
    assert gone(pid) and not home.exists()
    assert error_of(running).code is ErrorCode.CANCELLED
    assert error_of(waiting).code is ErrorCode.UNAVAILABLE
    with pytest.raises(ExecutionError):
        start(workers, "echo")
    workers.open()
    assert do(workers, "echo", {"n": 1}).values["params"] == {"n": 1}


@linux_only
def test_a_worker_outlives_the_thread_that_asked_for_it(workers):
    pids = []
    asked = threading.Thread(target=lambda: pids.append(do(workers, "echo").values["pid"]))
    asked.start()
    asked.join()
    assert do(workers, "echo").values["pid"] == pids[0]


APP = """
import sys, time
sys.path.insert(0, {root!r})
from src import constants, worker_supervisor
constants.WORKERS_DIR = {data!r}
from tests.test_worker_supervisor import Script
supervisor = worker_supervisor.Supervisor(Script("test", 1, ""))
supervisor.reserve({operation!r}, params={{"started": {marker!r}}}, input_bytes=0, changes=False,
                   time_limit=0).submit()
time.sleep(600)
"""


def killed_app(tmp_path, operation):
    """Kill another Theseus while its worker is busy. Returns the process in the marker."""
    marker, data = tmp_path / "started", tmp_path / "data" / "workers"
    app = subprocess.Popen([sys.executable, "-c", APP.format(
        root=str(ROOT), data=str(data), operation=operation, marker=str(marker))], cwd=ROOT)
    try:
        return started_pid(marker)
    finally:
        app.kill()
        app.wait()


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS relies on the cleanup at the next start")
def test_a_stuck_worker_ends_with_the_app(settings, tmp_path):
    pid = killed_app(tmp_path, "hang_without_releasing_python")
    eventually(lambda: gone(pid))
    assert worker_supervisor.reap_left_workers()["folders"] == 1
    assert list(worker_supervisor._root().iterdir()) == []


def test_a_worker_whose_app_is_already_gone_does_not_start():
    code = "import src.compute_worker as w; w.main()"
    dead = subprocess.Popen([sys.executable, "-c", ""])
    dead.wait()
    if os.name != "nt":
        done = subprocess.run([sys.executable, "-c", code, str(dead.pid)], cwd=ROOT, stdin=subprocess.PIPE,
                              capture_output=True, timeout=LIMIT)
        assert (done.returncode, done.stdout) == (3, b"")


def test_the_next_start_ends_a_worker_that_was_left(settings, tmp_path):
    home = worker_supervisor._root() / "earlier"
    (home / "work").mkdir(parents=True)
    dead = subprocess.Popen([sys.executable, "-c", ""])
    dead.wait()
    (home / "app.json").write_text(json.dumps({"pid": dead.pid, "start_token": "earlier"}))
    left = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"],
                            start_new_session=os.name != "nt")
    try:
        (home / "a.worker.json").write_text(json.dumps({**process_ownership.capture(left.pid), "pgid": left.pid}))
        assert worker_supervisor.reap_left_workers() == {"folders": 1, "ended": 1, "left": 0}
        left.wait(LIMIT)
        assert not home.exists()
    finally:
        left.kill()
        left.wait()


def test_an_ended_app_that_can_still_be_looked_up_counts_as_ended(settings):
    home = worker_supervisor._root() / "earlier"
    home.mkdir(parents=True)
    app = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    record = json.dumps(process_ownership.capture(app.pid))
    (home / "app.json").write_text(record)
    (home / "a.worker.json").write_text(record)
    assert worker_supervisor.reap_left_workers() == {"folders": 0, "ended": 0, "left": 0}
    app.communicate(b"\n")
    # ``app`` still holds a handle to the process, which matters on Windows.
    assert worker_supervisor.reap_left_workers() == {"folders": 1, "ended": 0, "left": 0}


def test_the_next_start_leaves_what_is_not_certainly_old(settings, workers):
    do(workers, "echo")
    unknown = worker_supervisor._root() / "unknown"
    unknown.mkdir()
    (unknown / "app.json").write_text(json.dumps({"pid": os.getpid(), "start_token": None}))
    # Another process now has the number of a recorded worker.
    reused = worker_supervisor._root() / "reused"
    reused.mkdir()
    (reused / "app.json").write_text(json.dumps({"pid": os.getpid(), "start_token": "earlier"}))
    (reused / "a.worker.json").write_text(json.dumps({"pid": os.getpid(), "start_token": "earlier"}))
    assert worker_supervisor.reap_left_workers() == {"folders": 1, "ended": 0, "left": 1}
    assert workers._home.exists() and unknown.exists() and not reused.exists()
    assert do(workers, "echo").values["pid"]


def test_the_agent_cannot_write_worker_records(workers):
    """A forged record could make the next start end some other process."""
    from src.agent_runtime.resources import _control_plane_path

    do(workers, "echo")
    assert _control_plane_path(str(workers._home / "app.json"))


def test_the_packaged_app_starts_its_worker_and_not_itself(make, monkeypatch):
    """The packaged program passes its arguments to launcher.py."""
    launcher = Script("compute", worker_supervisor.compute.kind.version, "", (
        str(ROOT / "launcher.py"), worker_supervisor.WORKER_ARGUMENT, "compute"))
    error = error_of(start(make(launcher), "image.sharpen", {}, {"request": b'{"image": "bm90IGEgcGljdHVyZQ=="}'}))
    assert (error.code, error.message) == (ErrorCode.INVALID_REQUEST, "Invalid image")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert worker_supervisor.compute.kind.command() == [
        sys.executable, *launcher.command()[2:]]


@pytest.mark.asyncio
async def test_only_admins_see_the_workers():
    from fastapi import HTTPException, Request

    from routes.diagnostics_routes import setup_diagnostics_routes

    routes = setup_diagnostics_routes(None, False, None).routes
    endpoint = next(r for r in routes if r.path == "/api/diagnostics/workers").endpoint

    class Auth:
        is_configured = True

        def is_admin(self, user):
            return user == "admin"

    from types import SimpleNamespace

    def request(user):
        app = SimpleNamespace(state=SimpleNamespace(auth_manager=Auth()))
        made = Request({"type": "http", "app": app, "headers": [], "client": ("10.0.0.1", 1)})
        made.state.current_user = user
        return made

    with pytest.raises(HTTPException) as refused:
        await endpoint(request("alice"))
    assert refused.value.status_code == 403
    assert (await endpoint(request("admin")))["workers"][0]["kind"] == "compute"
