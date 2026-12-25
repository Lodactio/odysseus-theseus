"""Starts, watches and ends worker processes, and queues the work for them.

A worker is a plain child process that talks over private pipes (see
``src/execution/wire.py``). It exists so that heavy work can crash, use up
memory or be stopped without taking Theseus with it. See
docs/theseus/decisions/0004-execution-contract.md.

Callers check permissions before they ask for work. Nothing here does, and a
worker receives no credential.

Threads read the pipes, because the asyncio event loop that uvicorn uses on
Windows cannot run subprocesses. ``run`` is for async callers, and ``start``
returns a :class:`Work` whose future any thread can wait for.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import queue
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from core.platform_compat import IS_WINDOWS, pid_alive, sanitized_subprocess_env
from src import compute_worker, process_lifecycle, process_ownership
from src.execution import wire, worker
from src.execution.errors import ErrorCode, ExecutionError
from src.runtime_paths import get_app_root

logger = logging.getLogger(__name__)

# Settings, each with its lowest and highest value. routes/auth_routes.py uses them.
SETTING_RANGES = {
    "compute_worker_processes": (1, 64),
    "compute_queue_max": (0, 10_000),
    "compute_queue_max_mb": (0, 1_048_576),            # 0 = no limit
    "compute_worker_idle_seconds": (0, 86_400),        # 0 = end it after each piece of work
    "worker_start_timeout_seconds": (1, 3600),
    "worker_stop_grace_seconds": (0, 600),
    "local_image_tool_timeout_seconds": (0, 86_400),   # 0 = no limit
}

# launcher.py starts the packaged app as a worker when this is its first argument.
WORKER_ARGUMENT = "--theseus-worker"

# Details of an error that say why the process ended.
CRASHED = "crashed"
PROBABLY_OUT_OF_MEMORY = "probably_out_of_memory"
START_FAILED = "start_failed"
VERSION_MISMATCH = "version"
BAD_ANSWER = "bad_answer"
QUEUE_FULL = "queue_full"
STOPPED = "stopped"
TIME_LIMIT = "time_limit"
IDLE = "idle"

_AREA = "worker"
_OWNER_FILE = "app.json"
_WORKER_FILE_SUFFIX = ".worker.json"
_KEPT_RECORDS = 200
# After a kill, the kernel needs a moment to end the process.
_KILL_WAIT_SECONDS = 5.0
_EXIT_POLL_SECONDS = 0.01
# Library output goes to the log; a library that never stops must not fill it.
_LOG_LINE_BYTES = 500
_LOG_LINES_PER_WORK = 200


def setting(key: str) -> int:
    from src.settings import DEFAULT_SETTINGS, get_setting

    default = int(DEFAULT_SETTINGS[key])
    try:
        value = int(get_setting(key, default))
    except (TypeError, ValueError, OverflowError):
        return default
    low, high = SETTING_RANGES[key]
    return max(low, min(value, high))


def _root() -> Path:
    from src import constants

    return Path(constants.WORKERS_DIR)


# Held while a folder is made, so that the cleanup below never sees half of one.
_home_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class WorkerKind:
    """A kind of worker process, and the version of it this app was started with."""

    name: str
    version: int
    module: str

    def command(self) -> list[str]:
        if getattr(sys, "frozen", False):
            return [sys.executable, WORKER_ARGUMENT, self.name]
        # On Windows, python.exe in a virtual environment starts the real one as
        # a second process, which would not be the one we watch. multiprocessing
        # avoids it the same way.
        python = sys._base_executable if IS_WINDOWS else sys.executable
        return [python, "-m", self.module]

    def environment(self) -> dict[str, str]:
        env = sanitized_subprocess_env()
        if self.command()[0] != sys.executable:
            env["__PYVENV_LAUNCHER__"] = sys.executable
        return env


@dataclass(frozen=True)
class WorkResult:
    values: Mapping[str, Any]
    files: Mapping[str, bytes]


class Work:
    """One piece of work: waiting, running or ended."""

    def __init__(self, supervisor: "Supervisor", operation: str, params: Mapping[str, Any],
                 inputs: Mapping[str, bytes], *, changes: bool, time_limit: float) -> None:
        self.id = secrets.token_hex(8)
        self.operation = operation
        self.changes = changes
        self.time_limit = time_limit
        self.params = params
        self.inputs: Optional[Mapping[str, bytes]] = inputs
        self.input_bytes = sum(len(data) for data in inputs.values())
        self.folder: Optional[Path] = None
        self.future: Future[WorkResult] = Future()
        # So that a caller that stops waiting cannot mark it as cancelled; only
        # the supervisor ends work.
        self.future.set_running_or_notify_cancel()
        self.cancelled = False
        self.created = time.monotonic()
        self.started: Optional[float] = None
        self.worker: Optional["_Worker"] = None
        self.late_answer: Optional[str] = None
        self._supervisor = supervisor

    def cancel(self) -> None:
        """Take it out of the queue, or end the worker that runs it."""
        self._supervisor._cancel(self)


def _stopped_error(work: Work) -> ExecutionError:
    return _ended_early(work, ErrorCode.CANCELLED, "This was stopped.", STOPPED)


def _ended_early(work: Work, code: ErrorCode, message: str, detail: str) -> ExecutionError:
    """The error for work whose worker ended before it answered."""
    if work.changes and work.started is not None:
        return ExecutionError(
            ErrorCode.OUTCOME_UNKNOWN,
            "This may or may not have been done. Check before you try again.",
            area=_AREA, detail=detail)
    return ExecutionError(code, message, area=_AREA, detail=detail)


def _crash_error(work: Work, reason: str) -> ExecutionError:
    if reason == PROBABLY_OUT_OF_MEMORY:
        message = "The computer probably ran out of memory while doing this. Theseus itself kept running."
    else:
        message = "The process doing this stopped unexpectedly. You can try again."
    return _ended_early(work, ErrorCode.UNAVAILABLE, message, reason)


# ── One process ─────────────────────────────────────────────────────────────
class _WindowsJob:
    """A Windows job object: closing it ends the process and all it started.

    Windows closes it when Theseus ends, for whatever reason.
    """

    def __init__(self, process_handle: int) -> None:
        import ctypes
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BasicLimits),
                        ("IoInfo", ctypes.c_uint64 * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kill_on_job_close, extended_limit_information = 0x2000, 9
        self._kernel32 = kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._handle = kernel32.CreateJobObjectW(None, None)
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = kill_on_job_close
        if not (self._handle
                and kernel32.SetInformationJobObject(
                    self._handle, extended_limit_information, ctypes.byref(limits), ctypes.sizeof(limits))
                and kernel32.AssignProcessToJobObject(self._handle, process_handle)):
            error = ctypes.get_last_error()
            self.close()
            raise OSError(error, "the worker could not join a job object")

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


def _oom_kills() -> int:
    """How many processes the system has ended for lack of memory, if it says."""
    total = 0
    for path in ("/proc/vmstat", "/sys/fs/cgroup/memory.events", "/sys/fs/cgroup/memory/memory.oom_control"):
        try:
            with open(path, encoding="ascii") as counters:
                total += sum(int(line.split()[1]) for line in counters if line.startswith("oom_kill "))
        except (OSError, ValueError, IndexError):
            continue
    return total


class _Worker:
    """A running worker process. Made on the thread that starts all of them."""

    def __init__(self, kind: WorkerKind, home: Path) -> None:
        self.id = secrets.token_hex(4)
        self.kind = kind
        self.oom_kills = _oom_kills()
        # What the slot waits for: ("message", dict), ("invalid", str), ("ended", None), ("wake", None).
        self.inbox: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self.log_lines = 0
        self.works = 0
        options: dict[str, Any] = {"start_new_session": True}
        if IS_WINDOWS:
            options = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
        self.process = subprocess.Popen(
            [*kind.command(), str(os.getpid())], cwd=get_app_root(), env=kind.environment(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, **options)
        self.pid = self.process.pid
        self._job: Optional[_WindowsJob] = None
        try:
            if IS_WINDOWS:
                # It has no work yet, so it cannot have started a process of its own.
                self._job = _WindowsJob(int(self.process._handle))
            self.record = home / f"{self.id}{_WORKER_FILE_SUFFIX}"
            self.record.write_text(json.dumps({**process_ownership.capture(self.pid), "pgid": self.pid}))
        except BaseException:
            self.process.kill()
            self.process.wait()
            raise
        threading.Thread(target=self._read_messages, name=f"worker-{self.id}-out", daemon=True).start()
        threading.Thread(target=self._read_log, name=f"worker-{self.id}-log", daemon=True).start()

    def _read_messages(self) -> None:
        try:
            while (message := wire.read_from_worker(self.process.stdout)) is not None:
                self.inbox.put(("message", message))
        except wire.WireError as exc:
            self.inbox.put(("invalid", str(exc)))
            return
        except (OSError, ValueError):
            pass  # the pipe broke or was closed while the process ended
        self.inbox.put(("ended", None))

    def _read_log(self) -> None:
        try:
            while line := self.process.stderr.readline(_LOG_LINE_BYTES):
                self.log_lines += 1
                if self.log_lines <= _LOG_LINES_PER_WORK:
                    logger.info("worker %s: %s", self.id, line.decode("utf-8", "replace").rstrip())
                elif self.log_lines == _LOG_LINES_PER_WORK + 1:
                    logger.info("worker %s: further output is left out", self.id)
        except (OSError, ValueError):
            pass

    def send(self, message: Mapping[str, Any], *, limit_seconds: float) -> None:
        """Send a message. A worker that does not read it in time is killed."""
        data = wire.encode(message)
        overdue = threading.Timer(max(limit_seconds, _EXIT_POLL_SECONDS), self.process.kill)
        overdue.daemon = True
        overdue.start()
        try:
            view = memoryview(data)
            while view:
                view = view[self.process.stdin.write(view):]
        finally:
            overdue.cancel()

    def exited(self) -> bool:
        """Whether it has ended. Its process ID stays reserved until :meth:`end`."""
        if self.process.returncode is not None:
            return True
        if not IS_WINDOWS and hasattr(os, "waitid"):
            try:
                return os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
            except ChildProcessError:
                pass
        return self.process.poll() is not None

    def _wait_for_exit(self, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        pause = threading.Event()
        while not self.exited():
            if time.monotonic() >= deadline:
                return False
            pause.wait(_EXIT_POLL_SECONDS)
        return True

    def _descendants(self) -> dict[int, process_lifecycle.ProcessIdentity]:
        """The processes it started, including those that left its group."""
        if IS_WINDOWS:
            return {}  # the job object holds them
        try:
            found = process_lifecycle.bind_descendants([self.pid], exclude=[self.pid])
        except process_ownership.InspectionUnavailable:
            return {}
        return {item.identity.pid: item.identity for item in found}

    def end(self, grace: float) -> Optional[int]:
        """Ask it to stop, wait, then end it and everything it started."""
        started = {} if self.exited() else self._descendants()
        if not self.exited():
            try:
                self.send({"type": "stop"}, limit_seconds=grace)
            except OSError:
                pass
            if not self._wait_for_exit(grace):
                started |= self._descendants()
        if self._job is not None:
            self._job.close()
        elif not IS_WINDOWS:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except OSError:
                pass  # nothing is left in the group
        if self.process.returncode is None:
            self.process.kill()
        try:
            self.process.wait(_KILL_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            logger.error("Worker %s (process %s) did not end after a kill", self.id, self.pid)
        for identity in started.values():
            if identity.owned():
                try:
                    os.kill(identity.pid, signal.SIGKILL)
                except OSError:
                    pass
        self.process.stdin.close()
        if self.process.returncode is not None:
            self.record.unlink(missing_ok=True)
        return self.process.returncode


# ── The queue ───────────────────────────────────────────────────────────────
class Supervisor:
    """Workers of one kind, the queue in front of them, and what they did."""

    def __init__(self, kind: WorkerKind) -> None:
        self.kind = kind
        self._changed = threading.Condition()
        self._queue: deque[Work] = deque()
        self._open_work: set[Work] = set()      # accepted and not ended yet
        self._slots: set[threading.Thread] = set()
        self._idle_slots = 0
        self._workers: dict[str, _Worker] = {}
        self._closing = False
        self._home: Optional[Path] = None
        self._starter: Optional[ThreadPoolExecutor] = None
        self._recent_work: deque[dict[str, Any]] = deque(maxlen=_KEPT_RECORDS)
        self._ended_workers: deque[dict[str, Any]] = deque(maxlen=_KEPT_RECORDS)
        self._started_workers = 0
        self._unexpected_ends = 0

    # Asking for work

    async def run(self, operation: str, *, params: Mapping[str, Any], inputs: Mapping[str, bytes],
                  changes: bool, time_limit: float) -> WorkResult:
        """Do ``operation`` in a worker and return its result.

        ``changes`` says whether the work can change anything outside its own
        folder. If it can, and the worker ends before it answers, the error is
        ``outcome_unknown`` and the caller must not repeat it. ``time_limit`` is
        in seconds from when the work starts; 0 is no limit. Cancelling the
        caller stops the work.
        """
        work = self._accept(operation, params, inputs, changes=changes, time_limit=time_limit)
        del inputs
        try:
            await asyncio.to_thread(self._enqueue, work)
            return await asyncio.wrap_future(work.future)
        except asyncio.CancelledError:
            work.cancel()
            raise

    def start(self, operation: str, *, params: Mapping[str, Any], inputs: Mapping[str, bytes],
              changes: bool, time_limit: float) -> Work:
        """:meth:`run` for a thread, which waits for ``work.future`` itself."""
        work = self._accept(operation, params, inputs, changes=changes, time_limit=time_limit)
        self._enqueue(work)
        return work

    def _accept(self, operation: str, params: Mapping[str, Any], inputs: Mapping[str, bytes],
                *, changes: bool, time_limit: float) -> Work:
        """Reserve a place. Quick, so that a full queue refuses at once."""
        if not all(wire.is_file_name(name) for name in inputs):
            raise ValueError("an input needs a plain file name")
        work = Work(self, operation, params, inputs, changes=changes, time_limit=time_limit)
        try:
            wire.encode(self._request(work, ""))
        except wire.WireError as exc:
            raise ExecutionError(ErrorCode.INVALID_REQUEST, "This request is too large or not valid.",
                                 area=_AREA) from exc
        places = setting("compute_worker_processes") + setting("compute_queue_max")
        max_bytes = setting("compute_queue_max_mb") * 1024 * 1024
        with self._changed:
            if self._closing:
                raise _closing_error()
            held = sum(other.input_bytes for other in self._open_work)
            # One piece of work is always accepted, however large it is.
            too_much = max_bytes and self._open_work and held + work.input_bytes > max_bytes
            if len(self._open_work) >= places or too_much:
                raise ExecutionError(ErrorCode.OVERLOADED,
                                     "Too much work of this kind is waiting. Try again in a moment.",
                                     area=_AREA, detail=QUEUE_FULL)
            self._open_work.add(work)
        return work

    @staticmethod
    def _request(work: Work, folder: str) -> dict[str, Any]:
        return {"type": "run", "id": work.id, "operation": work.operation, "params": work.params,
                "folder": folder, "changes": work.changes}

    def _enqueue(self, work: Work) -> None:
        """Write the input files, so that waiting work takes disk and not memory."""
        try:
            folder = self._make_home() / work.id
            folder.mkdir(mode=0o700)
            work.folder = folder
            for name, data in work.inputs.items():
                (folder / name).write_bytes(data)
        except OSError as exc:
            logger.warning("Files for a worker could not be written: %s", type(exc).__name__)
            self._finish(work, error=ExecutionError(
                ErrorCode.UNAVAILABLE, "Theseus could not write the files for this. The disk may be full.",
                area=_AREA, detail=START_FAILED))
            return
        finally:
            work.inputs = None
        with self._changed:
            refused = _closing_error() if self._closing else _stopped_error(work) if work.cancelled else None
            if refused is None:
                self._queue.append(work)
                if (len(self._queue) > self._idle_slots
                        and len(self._slots) < setting("compute_worker_processes")):
                    slot = threading.Thread(target=self._slot, name=f"worker-slot-{self.kind.name}", daemon=True)
                    self._slots.add(slot)
                    slot.start()
                self._changed.notify_all()
        if refused is not None:
            self._finish(work, error=refused)

    def _cancel(self, work: Work) -> None:
        with self._changed:
            if work.cancelled or work.future.done():
                return
            work.cancelled = True
            waiting = work in self._queue
            if waiting:
                self._queue.remove(work)
            elif work.worker is not None:
                work.worker.inbox.put(("wake", None))
        if waiting:
            self._finish(work, error=_stopped_error(work))

    def _finish(self, work: Work, *, result: Optional[WorkResult] = None,
                error: Optional[ExecutionError] = None) -> None:
        if work.folder is not None:
            _delete(work.folder)
        now = time.monotonic()
        record = {
            "work": work.id,
            "operation": work.operation,
            "worker": work.worker.id if work.worker else None,
            "pid": work.worker.pid if work.worker else None,
            "ended_at": _now(),
            "waiting_seconds": round((work.started or now) - work.created, 3),
            "running_seconds": round(now - work.started, 3) if work.started else None,
            "outcome": error.code.value if error else "done",
            "detail": error.detail if error else None,
            # An answer that came after the caller was told that the outcome is
            # unknown. It is not used, but it says what really happened.
            "late_answer": work.late_answer,
        }
        with self._changed:
            self._open_work.discard(work)
            self._recent_work.append(record)
        logger.info("worker work %s", json.dumps(record))
        if error is not None:
            work.future.set_exception(error)
        else:
            work.future.set_result(result)

    # Doing work

    def _next(self) -> Optional[Work]:
        """The next work for this slot, or None when the slot should end."""
        with self._changed:
            idle_until = time.monotonic() + setting("compute_worker_idle_seconds")
            self._idle_slots += 1
            try:
                while True:
                    left = idle_until - time.monotonic()
                    if self._closing or len(self._slots) > setting("compute_worker_processes"):
                        break
                    if self._queue:
                        return self._queue.popleft()
                    if left <= 0:
                        break
                    self._changed.wait(left)
            finally:
                self._idle_slots -= 1
            # In the same step as finding no work, so that none is left behind.
            self._slots.discard(threading.current_thread())
            return None

    def _slot(self) -> None:
        running: Optional[_Worker] = None
        while (work := self._next()) is not None:
            try:
                running = self._do(work, running)
            except Exception:
                logger.exception("A worker slot failed")
                if running is not None:
                    self._end(running, CRASHED)
                    running = None
                if not work.future.done():
                    self._finish(work, error=_ended_early(
                        work, ErrorCode.UNAVAILABLE, "This failed because of an error in Theseus.", CRASHED))
        if running is not None:
            self._end(running, STOPPED if self._closing else IDLE)

    def _do(self, work: Work, running: Optional[_Worker]) -> Optional[_Worker]:
        """Run ``work``. Returns the worker if it can be used again."""
        result: Optional[WorkResult] = None
        reason: Optional[str] = None
        try:
            if running is not None and running.exited():
                self._end(running, CRASHED)
                running = None
            if running is None:
                running = self._launch()
                self._assign(work, running)
                self._await_ready(work, running)
            else:
                self._assign(work, running)
            result = self._ask(work, running)
            error = None
        except _WorkerLost as lost:
            error, reason = lost.error, lost.reason
        except ExecutionError as exc:
            error = exc
            if exc.detail in (worker.OUT_OF_MEMORY, worker.GPU_OUT_OF_MEMORY):
                reason = exc.detail  # a new process starts with clean memory
        if reason is not None and running is not None:
            ended_by = self._end(running, reason)
            if reason == CRASHED:
                error = _crash_error(work, ended_by)
            self._note_late_answer(work, running)
            running = None
        self._finish(work, result=result, error=error)
        return running

    def _assign(self, work: Work, running: _Worker) -> None:
        with self._changed:
            work.worker = running
            if work.cancelled:
                running.inbox.put(("wake", None))

    def _launch(self) -> _Worker:
        """Start a process, always from the same thread.

        Linux ends a worker when the *thread* that started it ends, so that
        thread has to live as long as Theseus.
        """
        home = self._make_home()
        with self._changed:
            if self._starter is None:
                self._starter = ThreadPoolExecutor(1, thread_name_prefix="worker-starter")
            starter = self._starter
        try:
            running = starter.submit(_Worker, self.kind, home).result()
        except (OSError, RuntimeError) as exc:
            logger.error("A %s worker could not start: %s", self.kind.name, exc)
            raise ExecutionError(ErrorCode.UNAVAILABLE, "The process for this work could not start.",
                                 area=_AREA, detail=START_FAILED) from exc
        with self._changed:
            self._workers[running.id] = running
            self._started_workers += 1
        logger.info("worker %s: started a %s worker as process %s", running.id, self.kind.name, running.pid)
        return running

    def _await_ready(self, work: Work, running: _Worker) -> None:
        def failed(message: str, detail: str) -> _WorkerLost:
            return _WorkerLost(detail, ExecutionError(ErrorCode.UNAVAILABLE, message, area=_AREA, detail=detail))

        deadline = time.monotonic() + setting("worker_start_timeout_seconds")
        while True:
            event, value = self._wait(work, running, deadline)
            if event == "wake":
                continue
            if event == "message" and value["type"] == "ready":
                if (value["protocol"], value["kind"], value["version"]) != (
                        wire.PROTOCOL_VERSION, self.kind.name, self.kind.version):
                    raise failed("Theseus was updated while it was running. Restart it to use this.",
                                 VERSION_MISMATCH)
                return
            raise failed("The process for this work did not start in time." if event == "late"
                         else "The process for this work could not start.", START_FAILED)

    def _ask(self, work: Work, running: _Worker) -> WorkResult:
        running.log_lines = 0
        running.oom_kills = _oom_kills()
        running.works += 1
        work.started = time.monotonic()
        try:
            running.send(self._request(work, str(work.folder)), limit_seconds=setting("worker_start_timeout_seconds"))
        except OSError as exc:
            raise _WorkerLost(CRASHED) from exc
        deadline = work.started + work.time_limit if work.time_limit else None
        while True:
            event, value = self._wait(work, running, deadline)
            if event == "wake":
                continue
            if event == "ended":
                raise _WorkerLost(CRASHED)
            if event == "late":
                raise _WorkerLost(TIME_LIMIT, _ended_early(
                    work, ErrorCode.TIMED_OUT, "This took longer than the time limit in Settings and was stopped.",
                    TIME_LIMIT))
            bad_answer = _WorkerLost(BAD_ANSWER, _ended_early(
                work, ErrorCode.UNAVAILABLE, "The process for this work gave an answer that is not valid.", BAD_ANSWER))
            if event == "invalid" or value.get("id") != work.id:
                logger.error("worker %s: %s", running.id, value if event == "invalid" else "an unexpected message")
                raise bad_answer
            if value["type"] == "failed":
                raise ExecutionError.from_dict(value["error"])
            try:
                files = {entry["name"]: _read_file(work.folder, entry) for entry in value["files"]}
            except (OSError, ValueError) as exc:
                logger.error("worker %s: a file was refused: %s", running.id, type(exc).__name__)
                raise bad_answer from exc
            return WorkResult(value["result"], files)

    @staticmethod
    def _wait(work: Work, running: _Worker, deadline: Optional[float]) -> tuple[str, Any]:
        """The next event, or ``("late", None)``. Raises when the work is cancelled."""
        try:
            left = None if deadline is None else max(deadline - time.monotonic(), 0)
            event = running.inbox.get(timeout=left)
        except queue.Empty:
            event = ("late", None)
        if work.cancelled and event[0] in ("wake", "late"):
            raise _WorkerLost(STOPPED, _stopped_error(work))
        return event

    @staticmethod
    def _note_late_answer(work: Work, ended: _Worker) -> None:
        while True:
            try:
                event, value = ended.inbox.get_nowait()
            except queue.Empty:
                return
            if event == "message" and value.get("id") == work.id:
                work.late_answer = value["type"]

    def _end(self, running: _Worker, reason: str) -> str:
        """End a worker. Returns why it ended, which for a crash can say more."""
        code = running.end(setting("worker_stop_grace_seconds"))
        # Linux only says that a process was killed, so this is a guess.
        if (reason == CRASHED and not IS_WINDOWS and code == -signal.SIGKILL
                and _oom_kills() > running.oom_kills):
            reason = PROBABLY_OUT_OF_MEMORY
        record = {"worker": running.id, "pid": running.pid, "ended_at": _now(),
                  "reason": reason, "exit_code": code, "works": running.works}
        with self._changed:
            self._workers.pop(running.id, None)
            self._ended_workers.append(record)
            if reason not in (IDLE, STOPPED):
                self._unexpected_ends += 1
        logger.info("worker ended %s", json.dumps(record))
        return reason

    # Life of the app

    def _make_home(self) -> Path:
        """The folder of this run of the app, with who it belongs to."""
        with self._changed:
            if self._home is None or not self._home.is_dir():
                root = _root()
                home = root / secrets.token_hex(8)
                with _home_lock:
                    root.mkdir(mode=0o700, parents=True, exist_ok=True)
                    home.mkdir(mode=0o700)
                    (home / _OWNER_FILE).write_text(json.dumps(process_ownership.capture(os.getpid())))
                self._home = home
            return self._home

    def shutdown(self) -> None:
        """End all work and workers. Waits until they are gone."""
        with self._changed:
            self._closing = True
            waiting, running = list(self._queue), [w for w in self._open_work if w not in self._queue]
            self._queue.clear()
            slots = list(self._slots)
            self._changed.notify_all()
        for work in waiting:
            self._finish(work, error=_closing_error())
        for work in running:
            work.cancel()
        wait_until = time.monotonic() + setting("worker_stop_grace_seconds") + 2 * _KILL_WAIT_SECONDS
        for slot in slots:
            slot.join(max(wait_until - time.monotonic(), 0))
        with self._changed:
            home, self._home = self._home, None
            starter, self._starter = self._starter, None
        if starter is not None:
            starter.shutdown(wait=False)
        if home is not None:
            _delete(home)

    def open(self) -> None:
        """Accept work again, for an app that starts twice in one process."""
        with self._changed:
            self._closing = False

    def snapshot(self) -> dict[str, Any]:
        """For the diagnostics page. Holds no file name and no content."""
        with self._changed:
            return {
                "kind": self.kind.name,
                "waiting": len(self._queue),
                "accepted": len(self._open_work),
                "accepted_bytes": sum(work.input_bytes for work in self._open_work),
                "workers": [{"worker": w.id, "pid": w.pid, "works": w.works} for w in self._workers.values()],
                "workers_started": self._started_workers,
                "workers_ended_unexpectedly": self._unexpected_ends,
                "ended_workers": list(self._ended_workers),
                "recent_work": list(self._recent_work),
            }


class _WorkerLost(Exception):
    """The worker ended or must end. ``error`` is what the caller gets."""

    def __init__(self, reason: str, error: Optional[ExecutionError] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.error = error


def _closing_error() -> ExecutionError:
    return ExecutionError(ErrorCode.UNAVAILABLE, "Theseus is shutting down.", area=_AREA, detail=STOPPED)


# ── Files ───────────────────────────────────────────────────────────────────
def _read_file(folder: Path, entry: Mapping[str, Any]) -> bytes:
    """Read a file the worker names. What was checked is what is returned."""
    # O_NONBLOCK so that a pipe under that name cannot hold this thread.
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_NONBLOCK", 0))
    path = folder / entry["name"]
    if path.is_symlink():
        raise ValueError("a link")
    with open(os.open(path, flags), "rb") as opened:
        found = os.fstat(opened.fileno())
        if not stat.S_ISREG(found.st_mode) or found.st_size != entry["size"]:
            raise ValueError("not the file that was named")
        data = opened.read(entry["size"] + 1)
    if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("not the file that was named")
    return data


def _delete(folder: Path) -> None:
    try:
        shutil.rmtree(folder)
    except FileNotFoundError:
        pass
    except OSError as exc:
        # The next start of Theseus deletes it.
        logger.warning("The files of finished work could not be deleted: %s", type(exc).__name__)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _verdict(record: Path) -> str:
    """Whether the process that a file names is still running."""
    verdict = process_ownership.verify_record(_read_json(record))
    # Windows can still look up an ended process while anyone holds a handle to it.
    if verdict == process_ownership.OWNED and not pid_alive(_read_json(record)["pid"]):
        return process_ownership.GONE
    return verdict


def reap_left_workers() -> dict[str, int]:
    """End workers and delete files that an earlier run of Theseus left.

    A folder says which process it belongs to. It is only touched when that
    process has certainly ended, and a worker is only ended when it is
    certainly the one that was recorded.
    """
    report = {"folders": 0, "ended": 0, "left": 0}
    try:
        with _home_lock:
            homes = {entry: _verdict(entry / _OWNER_FILE)
                     for entry in _root().iterdir() if entry.is_dir() and not entry.is_symlink()}
    except OSError:
        return report
    for home, owner in homes.items():
        if owner == process_ownership.OWNED:
            continue  # this run of Theseus, or another that is running
        if owner == process_ownership.UNVERIFIABLE:
            report["left"] += 1
            continue
        safe = True
        for record_file in home.glob(f"*{_WORKER_FILE_SUFFIX}"):
            identity = process_lifecycle.ProcessIdentity.from_record(_read_json(record_file))
            if identity is None or identity.exited() or _verdict(record_file) == process_ownership.GONE:
                continue
            outcome = process_lifecycle.terminate_tree(
                identity.pid, pgid=identity.pgid, start_token=identity.start_token, require_identity=True)
            if outcome.dead:
                report["ended"] += 1
            else:
                safe = False
        if safe:
            _delete(home)
            report["folders"] += 1
        else:
            report["left"] += 1
    return report


compute = Supervisor(WorkerKind(compute_worker.KIND, compute_worker.VERSION, "src.compute_worker"))
