"""Starts, watches and ends worker processes, and queues the work for them.

A worker is a plain child process that talks over private pipes (see
``src/execution/wire.py``). It exists so that heavy work can crash, use up
memory or be stopped without taking Theseus with it. See
docs/theseus/decisions/0004-execution-contract.md.

Callers check permissions before they ask for work. Nothing here does, and a
worker receives no credential.

The app itself must survive heavy work too, so large data never passes through
its memory. ``reserve`` gives a place in the queue, or refuses, before the
caller has read anything. The input then goes to a file in pieces, and the
result comes back as an open file. ``src/worker_request.py`` does all of this
for an HTTP request.

Threads read the pipes, because the asyncio event loop that uvicorn uses on
Windows cannot run subprocesses.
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
from typing import Any, BinaryIO, Mapping, Optional

from core.platform_compat import IS_WINDOWS, pid_alive, sanitized_subprocess_env
from src import compute_worker, process_lifecycle, process_ownership
from src.execution import wire, worker
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.files import CHUNK_BYTES, TOO_LARGE, LimitedFile, writing
from src.runtime_paths import get_app_root

logger = logging.getLogger(__name__)

# Settings, each with its lowest and highest value. routes/auth_routes.py uses them.
SETTING_RANGES = {
    "compute_worker_processes": (1, 64),
    "compute_queue_max": (0, 10_000),
    "compute_queue_max_mb": (0, 1_048_576),            # 0 = no limit
    "compute_input_max_mb": (1, 1_048_576),
    "compute_output_max_mb": (1, 1_048_576),
    "compute_transfer_stall_seconds": (1, 3600),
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
INTERNAL_ERROR = "internal_error"

_AREA = "worker"
_OWNER_FILE = "app.json"
_WORKER_FILE_SUFFIX = ".worker.json"
_KEPT_RECORDS = 200
# After a kill, the kernel needs a moment to end the process.
_KILL_WAIT_SECONDS = 5.0
_EXIT_POLL_SECONDS = 0.01
_SETTING_CHECK_SECONDS = 1.0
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


def _megabytes(key: str) -> int:
    return setting(key) * 1024 * 1024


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
    """What the worker answered. The files are open until the work is closed."""

    values: Mapping[str, Any]
    files: Mapping[str, BinaryIO]


class Work:
    """One piece of work. It holds a place in the queue, and disk, until it is closed.

    Write the input with :meth:`open_input`, then :meth:`submit` it and wait for
    ``future``, or await :meth:`run`. Always :meth:`close` it in the end.
    """

    def __init__(self, supervisor: "Supervisor", operation: str, params: Mapping[str, Any],
                 input_bytes: int, *, changes: bool, time_limit: float) -> None:
        self.id = secrets.token_hex(8)
        self.operation = operation
        self.changes = changes
        self.time_limit = time_limit
        self.params = params
        self.input_bytes = input_bytes      # reserved, then what was really written
        self.output_bytes = 0
        self.max_output_bytes = _megabytes("compute_output_max_mb")
        self.folder: Optional[Path] = None
        self.future: Future[WorkResult] = Future()
        # So that a caller that stops waiting cannot mark it as cancelled; only
        # the supervisor ends work.
        self.future.set_running_or_notify_cancel()
        self.cancelled = False
        self.closed = False
        self.ended = False
        self.created = time.monotonic()
        self.submitted: Optional[float] = None
        self.started: Optional[float] = None
        self.worker: Optional["_Worker"] = None
        self.late_answer: Optional[str] = None
        self._supervisor = supervisor
        self._files = threading.Lock()      # held to open the files below, or to delete them
        self._inputs: list[LimitedFile] = []
        self._results: list[BinaryIO] = []
        self._released = False

    def open_input(self, name: str) -> LimitedFile:
        """A new input file. All of them together may be as large as was reserved."""
        if not wire.is_file_name(name):
            raise ValueError("an input needs a plain file name")
        with self._files:
            self._make_folder()
            left = self.input_bytes - sum(written.size for written in self._inputs)
            opened = LimitedFile(self.folder / name, left, "This is larger than what was announced or allowed.")
            self._inputs.append(opened)
            return opened

    def _make_folder(self) -> None:
        if self._released:
            raise _stopped_error(self)
        if self.folder is None:
            with writing():
                folder = self._supervisor._make_home() / self.id
                folder.mkdir(mode=0o700)
            self.folder = folder

    def submit(self) -> None:
        """Put it in the queue. The input files must be closed."""
        self._supervisor._submit(self)

    async def run(self) -> WorkResult:
        """:meth:`submit` and wait. Cancelling the caller stops the work."""
        try:
            await asyncio.to_thread(self.submit)
            return await asyncio.wrap_future(self.future)
        except asyncio.CancelledError:
            self.cancel()
            raise

    def cancel(self) -> None:
        """Take it out of the queue, or end the worker that runs it."""
        self._supervisor._cancel(self)

    def close(self) -> None:
        """Stop it if it has not ended, delete its files and free its place."""
        self._supervisor._close(self)

    def _release_files(self) -> None:
        with self._files:
            self._released = True
            for opened in (*self._inputs, *self._results):
                try:
                    opened.close()
                except (ExecutionError, OSError):
                    pass  # a full disk; the file is about to go
            if self.folder is not None:
                _delete(self.folder)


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


def _no_start_error() -> ExecutionError:
    return ExecutionError(ErrorCode.UNAVAILABLE, "The process for this work could not start.",
                          area=_AREA, detail=START_FAILED)


def _internal_error(work: Work) -> ExecutionError:
    return _ended_early(work, ErrorCode.UNAVAILABLE, "This failed because of an error in Theseus.", INTERNAL_ERROR)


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
            threading.Thread(target=self._read_messages, name=f"worker-{self.id}-out", daemon=True).start()
            threading.Thread(target=self._read_log, name=f"worker-{self.id}-log", daemon=True).start()
        except BaseException:
            self.process.kill()
            self.process.wait()
            if self._job is not None:
                self._job.close()
            (home / f"{self.id}{_WORKER_FILE_SUFFIX}").unlink(missing_ok=True)
            raise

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
        started: dict[int, process_lifecycle.ProcessIdentity] = {}
        try:
            if not self.exited():
                started = self._descendants()
                try:
                    self.send({"type": "stop"}, limit_seconds=grace)
                except OSError:
                    pass
                if not self._wait_for_exit(grace):
                    started |= self._descendants()
        except Exception:
            # Asking is a courtesy. Whatever goes wrong with it, the kill follows.
            logger.exception("Worker %s could not be asked to stop", self.id)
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
            try:
                self.record.unlink(missing_ok=True)
            except OSError:
                pass  # goes with the folder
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
        self._busy_slots: set[threading.Thread] = set()
        self._workers: dict[str, _Worker] = {}
        self._closing = False
        self._home: Optional[Path] = None
        self._starter: Optional[ThreadPoolExecutor] = None
        self._recent_work: deque[dict[str, Any]] = deque(maxlen=_KEPT_RECORDS)
        self._ended_workers: deque[dict[str, Any]] = deque(maxlen=_KEPT_RECORDS)
        self._started_workers = 0
        self._unexpected_ends = 0

    # Asking for work

    def reserve(self, operation: str, *, params: Mapping[str, Any], input_bytes: Optional[int],
                changes: bool, time_limit: float) -> Work:
        """A place for ``operation``, before any of its input is read.

        Quick, so that a full queue refuses at once. ``input_bytes`` is the size
        of all input files together, or None if it is not known yet, which
        reserves as much as one piece of work may have.

        ``changes`` says whether the work can change anything outside its own
        folder. If it can, and the worker ends before it answers, the error is
        ``outcome_unknown`` and the caller must not repeat it. ``time_limit`` is
        in seconds from when the work starts; 0 is no limit.
        """
        places = setting("compute_worker_processes") + setting("compute_queue_max")
        max_bytes = _megabytes("compute_queue_max_mb")
        max_input = _megabytes("compute_input_max_mb")
        if max_bytes:
            max_input = min(max_input, max_bytes)
        if input_bytes is None:
            input_bytes = max_input
        work = Work(self, operation, params, input_bytes, changes=changes, time_limit=time_limit)
        try:
            wire.encode(self._request(work, str(_root() / work.id / work.id)))  # as long as the real folder
        except wire.WireError as exc:
            raise ExecutionError(ErrorCode.INVALID_REQUEST, "This request is too large or not valid.",
                                 area=_AREA) from exc
        if input_bytes > max_input:
            raise ExecutionError(ErrorCode.INVALID_REQUEST,
                                 f"This is larger than the limit of {max_input // (1024 * 1024)} MB in Settings.",
                                 area=_AREA, detail=TOO_LARGE)
        with self._changed:
            if self._closing:
                raise _closing_error()
            if len(self._open_work) >= places or (max_bytes and self._held_bytes() + input_bytes > max_bytes):
                raise ExecutionError(ErrorCode.OVERLOADED,
                                     "Too much work of this kind is waiting. Try again in a moment.",
                                     area=_AREA, detail=QUEUE_FULL)
            self._open_work.add(work)
        return work

    def _held_bytes(self) -> int:
        return sum(work.input_bytes + work.output_bytes for work in self._open_work)

    @staticmethod
    def _request(work: Work, folder: str) -> dict[str, Any]:
        return {"type": "run", "id": work.id, "operation": work.operation, "params": work.params,
                "folder": folder, "changes": work.changes, "max_output_bytes": work.max_output_bytes}

    def _submit(self, work: Work) -> None:
        try:
            with work._files:
                work._make_folder()
        except ExecutionError as exc:
            self._finish(work, error=exc)
            return
        with self._changed:
            if work.ended:
                return  # closed meanwhile, and ``future`` says so
            if work.submitted is not None:
                raise ValueError("this work was already submitted")
            work.input_bytes = sum(written.size for written in work._inputs)
            work.submitted = time.monotonic()
            refused = _closing_error() if self._closing else _stopped_error(work) if work.cancelled else None
            if refused is None:
                self._queue.append(work)
                self._add_slots()
                if self._slots:
                    self._changed.notify_all()
                else:
                    self._queue.remove(work)
                    refused = _no_start_error()
        if refused is not None:
            self._finish(work, error=refused)

    def _add_slots(self) -> None:
        """Enough threads for the waiting work, as far as the setting allows."""
        allowed = setting("compute_worker_processes")
        free = len(self._slots) - len(self._busy_slots)
        missing = min(len(self._queue) - free, allowed - len(self._slots))
        for _ in range(missing):
            slot = threading.Thread(target=self._slot, name=f"worker-slot-{self.kind.name}", daemon=True)
            try:
                slot.start()
            except RuntimeError:
                logger.error("A thread for a worker could not start")
                return
            self._slots.add(slot)  # it waits for the lock that is held here

    def _close(self, work: Work) -> None:
        with self._changed:
            work.closed = True
            ended, submitted = work.ended, work.submitted is not None
        if ended:
            self._release(work)
        elif submitted:
            self._cancel(work)  # and _finish releases it
        else:
            self._finish(work, error=_stopped_error(work))

    def _release(self, work: Work) -> None:
        work._release_files()
        with self._changed:
            self._open_work.discard(work)
            self._changed.notify_all()  # see _room_for_results

    def _room_for_results(self) -> bool:
        """Whether work may start, given the results that still wait to be delivered.

        The size of a result is only known afterwards. So the total can go over
        the limit, but by no more than one result for each process.
        """
        limit = _megabytes("compute_queue_max_mb")
        return (not limit or self._held_bytes() <= limit
                or not any(work.output_bytes for work in self._open_work))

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
        with self._changed:
            if work.ended:
                return
            work.ended = True
            keep = error is None and not work.closed
        if not keep:
            self._release(work)
        now = time.monotonic()
        record = {
            "work": work.id,
            "operation": work.operation,
            "worker": work.worker.id if work.worker else None,
            "pid": work.worker.pid if work.worker else None,
            "ended_at": _now(),
            "receiving_seconds": round((work.submitted or now) - work.created, 3),
            "waiting_seconds": round((work.started or now) - work.submitted, 3) if work.submitted else None,
            "running_seconds": round(now - work.started, 3) if work.started else None,
            "outcome": error.code.value if error else "done",
            "detail": error.detail if error else None,
            # An answer that came after the caller was told that the outcome is
            # unknown. It is not used, but it says what really happened.
            "late_answer": work.late_answer,
        }
        with self._changed:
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
            self._busy_slots.discard(threading.current_thread())
            while True:
                left = idle_until - time.monotonic()
                if self._closing or len(self._slots) > setting("compute_worker_processes"):
                    break
                if self._queue:
                    if not self._room_for_results():
                        self._changed.wait(_SETTING_CHECK_SECONDS)  # the limit may be raised meanwhile
                        continue
                    work = self._queue.popleft()
                    self._busy_slots.add(threading.current_thread())
                    self._add_slots()  # the setting may have been raised
                    return work
                if left <= 0:
                    break
                self._changed.wait(left)
            # In the same step as finding no work, so that none is left behind.
            self._slots.discard(threading.current_thread())
            return None

    def _slot(self) -> None:
        running: Optional[_Worker] = None
        work: Optional[Work] = None
        try:
            while (work := self._next()) is not None:
                running = self._do(work, running)
            if running is not None:
                self._end(running, STOPPED if self._closing else IDLE)
        except Exception:
            logger.exception("A worker slot failed")
            try:
                if running is not None:
                    self._end(running, INTERNAL_ERROR)
            except Exception:
                logger.exception("A worker could not be ended")
        finally:
            # A thread that is counted but gone would block all later work.
            stranded: list[Work] = []
            with self._changed:
                self._slots.discard(threading.current_thread())
                self._busy_slots.discard(threading.current_thread())
                if self._queue and not self._closing:
                    self._add_slots()
                    if not self._slots:
                        stranded = list(self._queue)
                        self._queue.clear()
            if work is not None:
                self._finish(work, error=_internal_error(work))
            for waiting in stranded:
                self._finish(waiting, error=_no_start_error())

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
        except Exception:
            logger.exception("Work for a worker failed inside Theseus")
            reason = INTERNAL_ERROR
            error = _internal_error(work)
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
        try:
            with self._changed:
                if self._starter is None:
                    self._starter = ThreadPoolExecutor(1, thread_name_prefix="worker-starter")
                try:
                    starting = self._starter.submit(_Worker, self.kind, home)
                except RuntimeError:
                    # Without a thread it keeps the request, and would later
                    # start a worker nobody waits for.
                    self._starter = None
                    raise
            running = starting.result()
        except (OSError, RuntimeError) as exc:
            logger.error("A %s worker could not start: %s", self.kind.name, exc)
            raise _no_start_error() from exc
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
                files = self._open_results(work, value["files"])
            except (OSError, ValueError) as exc:
                logger.error("worker %s: a file was refused: %s", running.id, type(exc).__name__)
                raise bad_answer from exc
            return WorkResult(value["result"], files)

    def _open_results(self, work: Work, entries: list[Mapping[str, Any]]) -> dict[str, BinaryIO]:
        size = sum(entry["size"] for entry in entries)
        if size > work.max_output_bytes:
            raise ValueError("more than was allowed")
        files: dict[str, BinaryIO] = {}
        for entry in entries:
            files[entry["name"]] = _open_file(work.folder, entry)
            work._results.append(files[entry["name"]])
        with self._changed:
            work.output_bytes = size
        return files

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
            waiting, others = list(self._queue), [w for w in self._open_work if w not in self._queue]
            self._queue.clear()
            slots = list(self._slots)
            self._changed.notify_all()
        for work in waiting:
            self._finish(work, error=_closing_error())
        for work in others:
            work.close()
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
                "accepted_bytes": self._held_bytes(),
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
def _open_file(folder: Path, entry: Mapping[str, Any]) -> BinaryIO:
    """Open a file the worker names, once its content was checked."""
    # O_NONBLOCK so that a pipe under that name cannot hold this thread.
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_NONBLOCK", 0))
    path = folder / entry["name"]
    if path.is_symlink():
        raise ValueError("a link")
    opened = open(os.open(path, flags), "rb")
    try:
        found = os.fstat(opened.fileno())
        if not stat.S_ISREG(found.st_mode) or found.st_size != entry["size"]:
            raise ValueError("not the file that was named")
        digest = hashlib.sha256()
        while chunk := opened.read(CHUNK_BYTES):
            digest.update(chunk)
        if opened.tell() != entry["size"] or digest.hexdigest() != entry["sha256"]:
            raise ValueError("not the file that was named")
        opened.seek(0)
    except BaseException:
        opened.close()
        raise
    return opened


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
