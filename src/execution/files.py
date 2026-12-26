"""Files that Theseus and a worker hand to each other."""
from __future__ import annotations

import errno
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from src.execution.errors import ErrorCode, ExecutionError

# Details of an error.
TOO_LARGE = "too_large"
DISK_FULL = "disk_full"
NOT_WRITTEN = "not_written"

CHUNK_BYTES = 1024 * 1024


@contextmanager
def writing() -> Iterator[None]:
    """Turn a failed write into what a person is told about it."""
    try:
        yield
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise ExecutionError(ErrorCode.UNAVAILABLE, "The disk of the computer that runs Theseus is full.",
                                 detail=DISK_FULL) from exc
        raise ExecutionError(ErrorCode.UNAVAILABLE, "Theseus could not write the files for this.",
                             detail=NOT_WRITTEN) from exc


class LimitedFile:
    """A new file that refuses to grow past ``limit`` bytes.

    It has no ``fileno`` on purpose: a library that writes to the descriptor
    itself would pass the limit.
    """

    def __init__(self, path: Path, limit: int, message: str) -> None:
        with writing():
            self._opened = open(path, "wb")
        self._limit = limit
        self._message = message
        self.size = 0

    def write(self, data: Any) -> int:
        size = memoryview(data).nbytes
        if self.size + size > self._limit:
            raise ExecutionError(ErrorCode.INVALID_REQUEST, self._message, detail=TOO_LARGE)
        with writing():
            self._opened.write(data)
        self.size += size
        return size

    def flush(self) -> None:
        with writing():
            self._opened.flush()

    def close(self) -> None:
        with writing():
            self._opened.close()

    def __enter__(self) -> "LimitedFile":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
