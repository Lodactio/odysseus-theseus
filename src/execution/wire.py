"""Messages between Theseus and a worker process it started.

Each message is a length, then that many bytes of JSON. The length is checked
before anything is read, and every message is checked on arrival, on both sides.
Files never travel in a message; they are named, with their size and SHA-256.

Theseus sends ``run`` and ``stop``. A worker sends ``ready`` once, then one
``done`` or ``failed`` for each ``run``.
"""
from __future__ import annotations

import json
import re
import struct
from typing import Any, BinaryIO, Mapping, Optional

# Raise this when the meaning or shape of a message changes. A worker with
# another number is refused: an update can replace the files of a running app.
PROTOCOL_VERSION = 1

# A guard against a broken or hostile length, not a limit on the work: pictures
# and other large data travel as files.
MAX_MESSAGE_BYTES = 1024 * 1024

_HEADER = struct.Struct(">I")
_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_SHA256 = re.compile(r"[0-9a-f]{64}")

# The fields of each message, and their types. No others are accepted.
_TO_WORKER: dict[str, dict[str, type]] = {
    "run": {"id": str, "operation": str, "params": dict, "folder": str, "changes": bool,
            "max_output_bytes": int},
    "stop": {},
}
_FROM_WORKER: dict[str, dict[str, type]] = {
    "ready": {"protocol": int, "kind": str, "version": int},
    "done": {"id": str, "result": dict, "files": list},
    "failed": {"id": str, "error": dict},
}


class WireError(ValueError):
    """The other side sent something that is not a valid message."""


class MessageTooLarge(WireError):
    pass


def is_file_name(name: Any) -> bool:
    """A plain name inside the folder of the work: no path, not hidden."""
    return isinstance(name, str) and _FILE_NAME.fullmatch(name) is not None


def encode(message: Mapping[str, Any], *, limit: int = MAX_MESSAGE_BYTES) -> bytes:
    try:
        body = json.dumps(message, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError, RecursionError) as exc:
        raise WireError(f"a message must be plain data ({type(exc).__name__})") from exc
    if len(body) > limit:
        raise MessageTooLarge(f"a message of {len(body)} bytes is over the limit of {limit}")
    return _HEADER.pack(len(body)) + body


def _read_exactly(stream: BinaryIO, count: int) -> Optional[bytes]:
    data = bytearray()
    while len(data) < count:
        chunk = stream.read(count - len(data))
        if not chunk:
            return None
        data += chunk
    return bytes(data)


def _refuse_constant(name: str) -> None:
    raise ValueError(name)


def _read(stream: BinaryIO, shapes: Mapping[str, Mapping[str, type]], limit: int) -> Optional[dict[str, Any]]:
    header = _read_exactly(stream, _HEADER.size)
    if header is None:
        return None
    (length,) = _HEADER.unpack(header)
    if length > limit:
        raise MessageTooLarge(f"a message of {length} bytes is over the limit of {limit}")
    body = _read_exactly(stream, length)
    if body is None:
        return None
    try:
        message = json.loads(body.decode("utf-8"), parse_constant=_refuse_constant)
    except (ValueError, RecursionError) as exc:
        raise WireError("a message is not valid JSON") from exc
    kind = message.pop("type", None) if isinstance(message, dict) else None
    shape = shapes.get(kind) if isinstance(kind, str) else None
    if shape is None:
        raise WireError("a message has no known type")
    # type() rather than isinstance(): True must not pass for a number.
    if message.keys() != shape.keys() or any(type(message[k]) is not t for k, t in shape.items()):
        raise WireError(f"a {kind} message has missing, unknown or wrong fields")
    return {"type": kind, **message}


def read_from_app(stream: BinaryIO, *, limit: int = MAX_MESSAGE_BYTES) -> Optional[dict[str, Any]]:
    """The next message for a worker, or None when Theseus closed the pipe."""
    return _read(stream, _TO_WORKER, limit)


def read_from_worker(stream: BinaryIO, *, limit: int = MAX_MESSAGE_BYTES) -> Optional[dict[str, Any]]:
    """The next message from a worker, or None when it has ended."""
    message = _read(stream, _FROM_WORKER, limit)
    if message is None:
        return None
    if message["type"] == "done":
        names = [_file_entry(entry)["name"] for entry in message["files"]]
        if len(set(names)) != len(names):
            raise WireError("a file is named twice")
    if message["type"] == "failed":
        error = message["error"]
        if (not isinstance(error.get("code"), str) or not isinstance(error.get("message"), str)
                or not isinstance(error.get("detail"), (str, type(None)))):
            raise WireError("an error has missing or wrong fields")
    return message


def _file_entry(entry: Any) -> Mapping[str, Any]:
    if (not isinstance(entry, dict) or entry.keys() != {"name", "size", "sha256"}
            or not is_file_name(entry["name"])
            or type(entry["size"]) is not int or entry["size"] < 0
            or not isinstance(entry["sha256"], str) or not _SHA256.fullmatch(entry["sha256"])):
        raise WireError("a file entry is not valid")
    return entry
