"""References to items, and whether what they point at is still the same.

Four things that are easy to confuse: ``id`` says which item, ``version`` says
which content, ``revision`` says which moment in its history, and where the item
is stored now is none of them.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
import hashlib
import json
import re
from typing import Any, Mapping, Optional, Union

_KIND = re.compile(r"[a-z][a-z0-9_]*")


def content_version(content: Union[str, bytes, Mapping[str, Any]]) -> str:
    """A fingerprint of content: a SHA-256 of what a reader would see.

    Equal fingerprints mean equal content, not the same item. Two files with the
    same text are two sources, and deleting one must not touch the other.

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

    ``id`` is the store's own ID, never a path, position or title. It is empty
    only for something that has none, such as built-in instructions.
    ``version`` is a content fingerprint, compared only for equality. Empty means
    "whatever is current".
    ``part`` names a passage or range, and belongs to that version only.
    ``revision`` is the store's ID for one entry in the item's history. Content
    that goes from A to B and back to A has one version and three revisions.
    Empty when the store keeps no history or the moment does not matter.
    """

    kind: str
    id: str = ""
    version: str = ""
    part: str = ""
    revision: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not _KIND.fullmatch(self.kind):
            raise ValueError(f"kind must be a lower-case name: {self.kind!r}")
        for name in ("id", "version", "part", "revision"):
            if not isinstance(getattr(self, name), str):
                raise ValueError(f"{name} must be a string")

    def at(self, version: str, revision: str = "") -> "ItemRef":
        """The same item at ``version``. A part is dropped unless the version is the same."""
        part = self.part if version == self.version else ""
        return replace(self, version=version, part=part, revision=revision)

    def to_dict(self) -> dict[str, str]:
        """Empty fields are left out."""
        fields = {
            "kind": self.kind, "id": self.id, "version": self.version,
            "part": self.part, "revision": self.revision,
        }
        return {name: value for name, value in fields.items() if value}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ItemRef":
        return cls(
            kind=data["kind"],
            id=data.get("id", ""),
            version=data.get("version", ""),
            part=data.get("part", ""),
            revision=data.get("revision", ""),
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
    """A store's answer about one reference.

    SAME and CHANGED are about content. A reader that cares whether something
    happened in between compares ``revision`` as well.
    """

    asked: ItemRef
    state: ItemState
    version: str = ""              # what is there now; always set for SAME and CHANGED
    revision: str = ""             # empty when the store keeps no history

    def __post_init__(self) -> None:
        object.__setattr__(self, "state", ItemState(self.state))
        found = self.state in (ItemState.SAME, ItemState.CHANGED)
        if found != bool(self.version):
            raise ValueError(f"a {self.state.value} item must {'' if found else 'not '}have a version")

    @classmethod
    def compare(
        cls, asked: ItemRef, current_version: Optional[str], current_revision: str = ""
    ) -> "ItemCheck":
        """Check ``asked`` against what the store holds for this caller now.

        Pass None when the caller may not see it or it no longer exists.
        """
        if current_version is None:
            return cls(asked, ItemState.GONE)
        same = asked.version in ("", current_version)
        return cls(asked, ItemState.SAME if same else ItemState.CHANGED,
                   current_version, current_revision)

    @property
    def current(self) -> Optional[ItemRef]:
        """The reference to record: it always names the version that was found."""
        if not self.version:
            return None
        if not self.asked.version:
            return replace(self.asked, version=self.version, revision=self.revision)
        return self.asked.at(self.version, self.revision)
