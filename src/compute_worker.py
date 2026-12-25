"""Heavy local computation, run in a worker process by ``src.worker_supervisor``.

Keep this module free of ``core``, routes, settings and the database: a worker
loads it on every start, and holds no secret of the app.
"""
from __future__ import annotations

import sys
from typing import Any, Mapping

from src.execution import worker
from src.execution.errors import ErrorCode, ExecutionError

KIND = "compute"
# Raise this when an operation, its parameters or its files change.
VERSION = 1


def sharpen_image(work: worker.Work) -> Mapping[str, Any]:
    """Unsharp mask on ``input``; writes ``output`` as PNG."""
    from PIL import Image, ImageFilter

    try:
        with Image.open(work.input("input")) as opened:
            image = opened.convert("RGB")
    except MemoryError:
        raise
    except Exception as exc:
        raise ExecutionError(ErrorCode.INVALID_REQUEST, "Invalid image", area="image") from exc
    sharpened = image.filter(ImageFilter.UnsharpMask(radius=2, percent=work.params["percent"], threshold=3))
    work.write("output", lambda out: sharpened.save(out, format="PNG"))
    return {}


OPERATIONS: dict[str, worker.Operation] = {"image.sharpen": sharpen_image}


def main() -> None:
    worker.main(KIND, VERSION, OPERATIONS, sys.argv[1:])


if __name__ == "__main__":
    main()
