"""The worker's side: a process that does one piece of work at a time.

A worker module calls :func:`main` with its operations. The process then
protects the pipe from native libraries that print, makes sure it cannot
outlive Theseus, says which version it is, and waits for work.

Work runs on the main thread. A second thread reads the pipe, so a request to
stop, or the end of Theseus, is noticed while the work runs.

Process isolation is not a sandbox: a worker has the file and network access of
the account that runs Theseus.
"""
from __future__ import annotations

import hashlib
import os
import queue
import signal
import sys
import threading
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Callable, Mapping, Optional, Sequence

from src.execution import wire
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.files import CHUNK_BYTES, LimitedFile

OUT_OF_MEMORY = "out_of_memory"
GPU_OUT_OF_MEMORY = "gpu_out_of_memory"
FAILED = "failed"

# File names for work that is one HTTP request; see src/worker_request.py.
REQUEST = "request"
RESPONSE = "response"

EXIT_OK = 0
EXIT_ORPHANED = 3       # Theseus was already gone
EXIT_BAD_MESSAGE = 4

_PR_SET_PDEATHSIG = 1   # linux/prctl.h
# When memory runs out, Linux should end a worker rather than Theseus. The
# scale is -1000 to 1000, and raising one's own score needs no permission.
_OOM_SCORE_ADJ = "500"
_STD_INPUT_HANDLE, _STD_OUTPUT_HANDLE, _STD_ERROR_HANDLE = -10, -11, -12


@dataclass
class Work:
    """One piece of work, as its operation sees it."""

    params: Mapping[str, Any]
    folder: Path
    stopping: threading.Event
    max_output_bytes: int
    _files: list[dict[str, Any]] = field(default_factory=list)

    def input(self, name: str) -> Path:
        return self.folder / name

    def write(self, name: str, save: Callable[[LimitedFile], Any]) -> None:
        """Write an output file. It gets its name only once it is complete."""
        if not wire.is_file_name(name):
            raise ValueError("not a plain file name")
        partial = self.folder / f".{name}.partial"
        left = self.max_output_bytes - sum(entry["size"] for entry in self._files)
        with LimitedFile(partial, left, "The result is larger than the limit in Settings.") as out:
            save(out)
        digest = hashlib.sha256()
        with open(partial, "rb") as written:
            while chunk := written.read(CHUNK_BYTES):
                digest.update(chunk)
            size = written.tell()
        os.replace(partial, self.folder / name)
        self._files.append({"name": name, "size": size, "sha256": digest.hexdigest()})


Operation = Callable[[Work], Mapping[str, Any]]


def main(kind: str, version: int, operations: Mapping[str, Operation], argv: Sequence[str]) -> None:
    """Run this process as a worker. ``argv`` holds the process ID of Theseus."""
    _end_with_parent(int(argv[0]))
    inbox, outbox = _take_pipes()
    _offer_to_oom_killer()
    _send(outbox, wire.encode({"type": "ready", "protocol": wire.PROTOCOL_VERSION,
                               "kind": kind, "version": version}))
    _serve(operations, inbox, outbox)
    _leave(EXIT_OK)


def _send(outbox: BinaryIO, message: bytes) -> None:
    outbox.write(message)
    outbox.flush()


def _leave(code: int) -> None:
    # Not sys.exit: a library's own threads must not keep the process alive.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (AttributeError, OSError, ValueError):
            pass
    os._exit(code)


def _end_with_parent(parent: int) -> None:
    """On Linux, have the kernel end this process when Theseus ends.

    Closing the pipe is not enough: a worker stuck in code that never releases
    Python does not see it. Windows uses a job object, which Theseus holds.
    """
    if sys.platform.startswith("linux"):
        import ctypes

        if ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
            print("The kernel will not end this worker with Theseus.", file=sys.stderr)
    # Theseus may have ended before the line above, and then no signal comes.
    if os.name != "nt" and os.getppid() != parent:
        os._exit(EXIT_ORPHANED)


def _take_pipes() -> tuple[BinaryIO, BinaryIO]:
    """Move the pipe away from standard input and output.

    A native library writes to file descriptor 1 without asking Python, so
    replacing ``sys.stdout`` would not protect the messages. Copies made by
    ``os.dup`` are not passed on to programs that the work starts.
    """
    if os.name == "nt":
        _open_windows_pipes()
    inbox, outbox = os.dup(0), os.dup(1)
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    os.dup2(2, 1)
    if os.name == "nt":
        import msvcrt

        for fd in (inbox, outbox):
            msvcrt.setmode(fd, os.O_BINARY)
        _set_windows_handles()
    # A windowed Windows program starts without these.
    if sys.stderr is None:
        sys.stderr = open(2, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)
    if sys.stdout is None:
        sys.stdout = sys.stderr
    else:
        sys.stdout.reconfigure(line_buffering=True)  # a log, so not held back
    return open(inbox, "rb", buffering=0), open(outbox, "wb")


def _open_windows_pipes() -> None:
    """Give descriptors 0 to 2 the pipes, if the C runtime did not."""
    import ctypes
    import msvcrt

    get_handle = ctypes.windll.kernel32.GetStdHandle
    get_handle.restype = ctypes.c_void_p
    for fd, which in ((0, _STD_INPUT_HANDLE), (1, _STD_OUTPUT_HANDLE), (2, _STD_ERROR_HANDLE)):
        try:
            os.fstat(fd)
        except OSError:
            opened = msvcrt.open_osfhandle(get_handle(which), os.O_RDONLY if fd == 0 else 0)
            if opened != fd:
                os.dup2(opened, fd)
                os.close(opened)


def _set_windows_handles() -> None:
    """Native code can also ask Windows, not the C runtime, where to write."""
    import ctypes
    import msvcrt

    set_handle = ctypes.windll.kernel32.SetStdHandle
    set_handle.argtypes = [ctypes.c_ulong, ctypes.c_void_p]
    for fd, which in ((0, _STD_INPUT_HANDLE), (1, _STD_OUTPUT_HANDLE), (2, _STD_ERROR_HANDLE)):
        set_handle(which & 0xFFFFFFFF, msvcrt.get_osfhandle(fd))


def _offer_to_oom_killer() -> None:
    try:
        with open("/proc/self/oom_score_adj", "w", encoding="ascii") as score:
            score.write(_OOM_SCORE_ADJ)
    except OSError:
        pass  # not Linux, or the system does not allow it


def _serve(operations: Mapping[str, Operation], inbox: BinaryIO, outbox: BinaryIO) -> None:
    requests: queue.SimpleQueue[Optional[dict[str, Any]]] = queue.SimpleQueue()
    stopping = threading.Event()
    # Work that may change something, and so gets to finish: taken in, not answered yet.
    finishing: set[str] = set()

    def read() -> None:
        while True:
            try:
                message = wire.read_from_app(inbox)
            except wire.WireError as exc:
                print(f"A message from Theseus was refused: {exc}", file=sys.stderr)
                _leave(EXIT_BAD_MESSAGE)
            if message is None:
                _leave(EXIT_OK)
            if message["type"] == "stop":
                stopping.set()
                requests.put(None)
                if not finishing:
                    _leave(EXIT_OK)
            else:
                if message["changes"]:
                    finishing.add(message["id"])
                requests.put(message)

    threading.Thread(target=read, name="worker-pipe", daemon=True).start()
    while (request := requests.get()) is not None:
        answer = _run(operations, request, stopping)
        try:
            _send(outbox, answer)
        except OSError:
            return
        finishing.discard(request["id"])


def _run(operations: Mapping[str, Operation], request: Mapping[str, Any], stopping: threading.Event) -> bytes:
    work = Work(params=request["params"], folder=Path(request["folder"]), stopping=stopping,
                max_output_bytes=request["max_output_bytes"])
    try:
        operation = operations.get(request["operation"])
        if operation is None:
            raise ExecutionError(ErrorCode.INVALID_REQUEST, "This worker does not know that operation.")
        return wire.encode({"type": "done", "id": request["id"],
                            "result": dict(operation(work)), "files": work._files})
    except Exception as exc:
        error = _describe(exc)
    return wire.encode({"type": "failed", "id": request["id"], "error": error.to_dict()})


def _describe(exc: Exception) -> ExecutionError:
    if isinstance(exc, ExecutionError):
        return exc
    # The text of an exception can hold parts of the user's data, so the log
    # gets its type and place only.
    print("".join(traceback.format_tb(exc.__traceback__)) + type(exc).__name__, file=sys.stderr)
    if isinstance(exc, MemoryError):
        return ExecutionError(ErrorCode.OVERLOADED, "There was not enough memory for this.",
                              detail=OUT_OF_MEMORY)
    # torch.OutOfMemoryError, known by name so that this file needs no library.
    if any(c.__name__ == "OutOfMemoryError" and c.__module__.split(".")[0] == "torch"
           for c in type(exc).__mro__):
        return ExecutionError(ErrorCode.OVERLOADED, "The graphics card has not enough free memory for this.",
                              detail=GPU_OUT_OF_MEMORY)
    return ExecutionError(ErrorCode.UNAVAILABLE, "This failed because of an error in Theseus. The log has the details.",
                          detail=FAILED)
