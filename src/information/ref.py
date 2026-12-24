"""References to items, and whether what they point at is still the same."""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
import hashlib
import json
import re
from typing import Any, Mapping, Optional, Union

_KIND = re.compile(r"[a-z][a-z0-9_]*")


def content_version(content: Union[str, bytes, Mapping[str, Any]]) -> str:
    """The version of an item: a SHA-256 of the content a reader would see.

    A store with several fields passes a mapping of the ones a reader sees.
    Leave out pins, use counts and read flags, so they never change a version.
    """
    if isinstance(content, Mapping):
        content = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if isinstance(content, str):
        # A lone surrogate can reach stored text from a client; it must not fail here.
        content = content.encode("utf-8", errors="surrogatepass")
    return hashlib.sha256(content).hexdigest()


@dataclass(frozen=True)
class ItemRef:
    """Points at one item. Holds no text, title or owner.

    ``id`` is the store's own ID, never a position or a title. It is empty only
    for something that has none, such as built-in instructions.
    ``version`` is compared only for equality. Empty means "whatever is current".
    ``part`` names a passage or range, and belongs to that version only.
    """

    kind: str
    id: str = ""
    version: str = ""
    part: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not _KIND.fullmatch(self.kind):
            raise ValueError(f"kind must be a lower-case name: {self.kind!r}")
        for name in ("id", "version", "part"):
            if not isinstance(getattr(self, name), str):
                raise ValueError(f"{name} must be a string")

    def at(self, version: str) -> "ItemRef":
        """The same item at ``version``. A part is dropped unless the version is the same."""
        return replace(self, version=version, part=self.part if version == self.version else "")

    def to_dict(self) -> dict[str, str]:
        """Empty fields are left out."""
        fields = {"kind": self.kind, "id": self.id, "version": self.version, "part": self.part}
        return {name: value for name, value in fields.items() if value}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ItemRef":
        return cls(
            kind=data["kind"],
            id=data.get("id", ""),
            version=data.get("version", ""),
            part=data.get("part", ""),
        )


class ItemState(str, Enum):
    SAME = "same"
    CHANGED = "changed"
    # Deleted, in the trash or not allowed. A store must not say which, or a
    # reference would reveal that something exists.
    GONE = "gone"
    # The store could not be reached. Never report this as "found nothing".
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class ItemCheck:
    """A store's answer about one reference."""

    asked: ItemRef
    state: ItemState
    version: str = ""              # what is there now; always set for SAME and CHANGED

    def __post_init__(self) -> None:
        object.__setattr__(self, "state", ItemState(self.state))
        found = self.state in (ItemState.SAME, ItemState.CHANGED)
        if found != bool(self.version):
            raise ValueError(f"a {self.state.value} item must {'' if found else 'not '}have a version")

    @classmethod
    def compare(cls, asked: ItemRef, current_version: Optional[str]) -> "ItemCheck":
        """Check ``asked`` against what the store holds for this caller now.

        Pass None when the caller may not see it or it no longer exists.
        """
        if current_version is None:
            return cls(asked, ItemState.GONE)
        same = asked.version in ("", current_version)
        return cls(asked, ItemState.SAME if same else ItemState.CHANGED, current_version)

    @property
    def current(self) -> Optional[ItemRef]:
        """The reference to record: it always names the version that was found."""
        if not self.version:
            return None
        if not self.asked.version:
            return replace(self.asked, version=self.version)
        return self.asked.at(self.version)
