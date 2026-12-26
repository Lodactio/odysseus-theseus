"""Answers an HTTP request with work done in a worker process.

The body of the request goes to a file as it arrives, and the worker reads and
checks it. The answer is a file too, sent in pieces. So Theseus itself holds
about one piece of each request, whatever its size, and a request that finds no
place is refused before its body is read.

Check the caller's permission first; nothing here does.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, AsyncIterator, BinaryIO, Mapping, Optional

from fastapi import HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive, Scope, Send

from src import worker_supervisor
from src.client_disconnect import unless_disconnected
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.files import CHUNK_BYTES, TOO_LARGE
from src.execution.worker import REQUEST, RESPONSE

logger = logging.getLogger(__name__)

_STATUS = {
    ErrorCode.INVALID_REQUEST: 400,
    ErrorCode.OVERLOADED: 503,
    ErrorCode.UNAVAILABLE: 503,
    ErrorCode.TIMED_OUT: 504,
}
_CLIENT_CLOSED_REQUEST = 499  # as nginx reports it; nobody receives this answer
# Smaller than for the upload, because each piece may be compressed on the event loop.
_SEND_BYTES = 128 * 1024


async def answer(request: Request, supervisor: worker_supervisor.Supervisor, operation: str, *,
                 params: Optional[Mapping[str, Any]] = None, changes: bool, time_limit: float) -> Response:
    """Do ``operation`` with the body of ``request`` and answer with the JSON it writes.

    The operation reads the file ``REQUEST`` and writes the file ``RESPONSE``.
    """
    stall = worker_supervisor.setting("compute_transfer_stall_seconds")
    try:
        work = supervisor.reserve(operation, params=params or {}, input_bytes=_declared_size(request),
                                  changes=changes, time_limit=time_limit)
    except ExecutionError as exc:
        raise _http_error(exc) from exc
    try:
        await _receive(request, work, stall)
        result = await unless_disconnected(request, work.run())
        if result is not None:
            return _WorkResponse(work, result.files[RESPONSE], stall)
    except ClientDisconnect:
        pass
    except TimeoutError as exc:
        await _close(work)
        raise HTTPException(408, "The upload stopped, so this was given up.") from exc
    except ExecutionError as exc:
        await _close(work)
        raise _http_error(exc) from exc
    except BaseException:
        await _close(work)
        raise
    await _close(work)
    return Response(status_code=_CLIENT_CLOSED_REQUEST)


def _http_error(error: ExecutionError) -> HTTPException:
    status = 413 if error.detail == TOO_LARGE else _STATUS.get(error.code, 500)
    return HTTPException(status, error.message)


def _declared_size(request: Request) -> Optional[int]:
    value = request.headers.get("content-length", "")
    return int(value) if value.isdecimal() else None


async def _receive(request: Request, work: worker_supervisor.Work, stall: float) -> None:
    file = await asyncio.to_thread(work.open_input, REQUEST)
    waiting = bytearray()
    chunks = request.stream()
    while True:
        async with asyncio.timeout(stall):
            chunk = await anext(chunks, None)
        if chunk is not None:
            waiting += chunk
        if len(waiting) >= CHUNK_BYTES or (chunk is None and waiting):
            await asyncio.to_thread(file.write, waiting)
            waiting = bytearray()
        if chunk is None:
            break
    await asyncio.to_thread(file.close)


async def _close(work: worker_supervisor.Work) -> None:
    # In a thread that finishes even if this request is cancelled meanwhile.
    try:
        closing = asyncio.get_running_loop().run_in_executor(None, work.close)
    except RuntimeError:  # no thread to be had
        work.close()
    else:
        await asyncio.shield(closing)


async def _pieces(file: BinaryIO) -> AsyncIterator[bytes]:
    while piece := await asyncio.to_thread(file.read, _SEND_BYTES):
        yield piece


class _WorkResponse(StreamingResponse):
    """Sends the file and then closes the work, also when the browser is gone."""

    def __init__(self, work: worker_supervisor.Work, file: BinaryIO, stall: float) -> None:
        super().__init__(_pieces(file), media_type="application/json",
                         headers={"content-length": str(os.fstat(file.fileno()).st_size)})
        self._work = work
        self._stall = stall

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_in_time(message: Message) -> None:
            try:
                async with asyncio.timeout(self._stall):
                    await send(message)
            except TimeoutError:
                logger.info("A browser stopped reading the result of worker work %s", self._work.id)
                raise ClientDisconnect from None

        try:
            await super().__call__(scope, receive, send_in_time)
        finally:
            await _close(self._work)
