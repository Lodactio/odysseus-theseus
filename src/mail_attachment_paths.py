"""Where email attachments are kept under MAIL_ATTACHMENTS_DIR.

Each message's extracted attachments have a directory of their own. Files that
wait to be sent are in the compose folder, named by a token.
"""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger(__name__)


def attachment_scope_dir(root, folder, uid, *, owner, account_id) -> Path:
    """Return the extraction directory for one message's attachments.

    IMAP UIDs are small per-mailbox counters and folder names are server- or
    caller-supplied (`/`-delimited hierarchies, absolute or `..` segments), so
    neither may become a path. The directory is one hex segment derived from
    (owner, account, folder, uid): distinct principals and mailboxes never
    share it, and no input can steer it out of *root*. Containment is checked
    after resolution, so a symlinked entry cannot redirect it either.
    """
    scope = json.dumps(
        [str(owner or ""), str(account_id or ""), str(folder or ""), str(uid or "")],
        ensure_ascii=False,
    )
    base = Path(root).resolve()
    target = (base / hashlib.sha256(scope.encode("utf-8")).hexdigest()[:32]).resolve()
    if target.parent != base:
        raise ValueError("attachment directory escapes the extraction root")
    return target


def compose_uploads_dir() -> Path:
    from src import constants

    return Path(constants.MAIL_ATTACHMENTS_DIR) / "_compose"


def compose_upload_path(token) -> Optional[Path]:
    """The file a token stands for, strictly inside the compose folder. None
    when the token could mean anything else."""
    from src.path_confinement import confine

    if not isinstance(token, str):
        return None
    raw = token.strip()
    if not raw or "\x00" in raw or "\n" in raw or "\r" in raw:
        return None
    name = Path(raw).name
    if not name or name in (".", ".."):
        return None
    try:
        return Path(confine(compose_uploads_dir(), name, allow_root=False))
    except (ValueError, OSError):
        return None


def missing_compose_uploads(tokens: Iterable[str]) -> list[str]:
    """The names of the files that are not there (any more)."""
    paths = ((token, compose_upload_path(token)) for token in tokens)
    return [compose_upload_name(token) for token, path in paths if path is None or not path.is_file()]


def read_compose_uploads(tokens: Iterable[str]) -> list[tuple[str, bytes, str]]:
    """``(filename, data, mime type)`` of each file. Raises ``OSError`` when
    one is missing: a message must not go out without it."""
    found = []
    for token in tokens:
        path = compose_upload_path(token)
        if path is None or not path.is_file():
            raise FileNotFoundError(f"The attachment {compose_upload_name(token)!r} is no longer available")
        kind, encoding = mimetypes.guess_type(str(path))
        if kind is None or encoding is not None:
            kind = "application/octet-stream"
        found.append((compose_upload_name(path.name), path.read_bytes(), kind))
    return found


def compose_upload_name(token: str) -> str:
    """The user's own file name: a token is ``<uuid>_<name>``."""
    name = Path(str(token)).name
    return name.split("_", 1)[1] if "_" in name else name


def remove_compose_uploads(tokens: Iterable[str]) -> None:
    """Delete files that were sent. Never raises."""
    for token in tokens:
        path = compose_upload_path(token)
        try:
            if path is not None:
                path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("A sent attachment was not removed: %s", exc)
