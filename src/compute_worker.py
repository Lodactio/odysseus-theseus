"""Heavy local computation, run in a worker process by ``src.worker_supervisor``.

Keep this module free of ``core``, routes, settings and the database: a worker
loads it on every start, and holds no secret of the app.
"""
from __future__ import annotations

import base64
import io
import json
import sys
from typing import Any, BinaryIO, Mapping

from src.execution import worker
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.files import LimitedFile

KIND = "compute"
# Raise this when an operation, its parameters or its files change.
VERSION = 1


def _refused(message: str) -> ExecutionError:
    return ExecutionError(ErrorCode.INVALID_REQUEST, message, area="image")


def _read_request(work: worker.Work) -> dict[str, Any]:
    """The JSON the browser sent. Theseus itself never looks inside it."""
    try:
        body = json.loads(work.input(worker.REQUEST).read_bytes())
    except (ValueError, RecursionError) as exc:
        raise _refused("Invalid JSON body") from exc
    if not isinstance(body, dict):
        raise _refused("Invalid JSON body")
    return body


def _take_picture(body: dict[str, Any]) -> BinaryIO:
    """The picture as sent: base64, with or without a ``data:`` prefix."""
    text = body.pop("image", None)
    if not text or not isinstance(text, str):
        raise _refused("Missing image")
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    try:
        return io.BytesIO(base64.b64decode(text))
    except ValueError as exc:
        raise _refused("Invalid image") from exc


class _Base64Writer:
    """Writes what it is given as base64, without holding all of it."""

    def __init__(self, out: LimitedFile) -> None:
        self._out = out
        self._rest = b""

    def write(self, data: Any) -> int:
        size = len(data)
        data = self._rest + bytes(data)
        whole = len(data) - len(data) % 3
        self._out.write(base64.b64encode(data[:whole]))
        self._rest = data[whole:]
        return size

    def flush(self) -> None:
        pass  # up to two bytes wait for the next write

    def finish(self) -> None:
        self._out.write(base64.b64encode(self._rest))


def _answer_with(work: worker.Work, image: Any) -> None:
    def save(out: LimitedFile) -> None:
        out.write(b'{"image":"')
        picture = _Base64Writer(out)
        image.save(picture, format="PNG")
        picture.finish()
        out.write(b'"}')

    work.write(worker.RESPONSE, save)


def sharpen_image(work: worker.Work) -> Mapping[str, Any]:
    """Unsharp mask. The browser sends ``image`` and ``amount`` and gets ``image`` back."""
    from PIL import Image, ImageFilter

    body = _read_request(work)
    try:
        percent = int(body.get("amount", 50) / 100.0 * 200)
    except (TypeError, ValueError, OverflowError) as exc:
        raise _refused("Invalid amount") from exc
    picture = _take_picture(body)
    try:
        with Image.open(picture) as opened:
            image = opened.convert("RGB")
    except MemoryError:
        raise
    except Exception as exc:
        raise _refused("Invalid image") from exc
    del picture
    _answer_with(work, image.filter(ImageFilter.UnsharpMask(radius=2, percent=percent, threshold=3)))
    return {}


OPERATIONS: dict[str, worker.Operation] = {"image.sharpen": sharpen_image}


def main() -> None:
    worker.main(KIND, VERSION, OPERATIONS, sys.argv[1:])


if __name__ == "__main__":
    main()
