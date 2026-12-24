"""Things made from an item so that it can be found: embeddings, OCR text, captions.

A representation can always be thrown away and made again. It never replaces its
source, and it gives nobody access to that source.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional

from src.information.ref import ItemRef, content_version


class Modality(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"
    DATA = "data"                  # structured fields and relationships


@dataclass(frozen=True)
class RepresentationConfig:
    """How a representation is made. Any difference here gives another fingerprint.

    Vectors with different fingerprints must never be compared or share an index.
    """

    form: str                      # "embedding", "ocr", "caption", "transcript"
    modality: Modality             # what it is made from
    producer: str                  # the model, algorithm or service, with its version
    # Whatever else changes the result, such as passage size or image scaling.
    settings: Mapping[str, Any] = field(default_factory=dict, hash=False)
    schema: int = 1                # the layout of the index entry

    def __post_init__(self) -> None:
        object.__setattr__(self, "modality", Modality(self.modality))
        object.__setattr__(self, "settings", dict(self.settings))
        if not self.form or not self.producer:
            raise ValueError("a representation config needs a form and a producer")

    @property
    def fingerprint(self) -> str:
        return content_version({
            "form": self.form, "modality": self.modality.value, "producer": self.producer,
            "settings": self.settings, "schema": self.schema,
        })


class Stale(str, Enum):
    """Why a representation cannot be used as it is. More than one can hold."""

    SOURCE = "source"              # what it was made from has changed
    CONFIG = "config"              # it was made another way than is wanted now
    GONE = "gone"                  # the source is deleted or not allowed


@dataclass(frozen=True)
class Representation:
    """One index entry's identity: what it was made from, and how.

    ``input_version`` fingerprints the exact text or bytes that went in, such as
    one passage or a card's portrait. A new portrait changes the card's version
    but not the input of its description, so the description's embedding stays.
    """

    source: ItemRef
    input_version: str
    config: str                    # RepresentationConfig.fingerprint

    def __post_init__(self) -> None:
        if not self.source.id or not self.source.version:
            raise ValueError("a representation names its source and the version it was made from")
        if not self.input_version or not self.config:
            raise ValueError("a representation needs an input version and a config")

    @property
    def id(self) -> str:
        """The key to store it under.

        The source is part of it, so equal text in two items gives two entries.
        The input is part of it, so a late job writes beside newer work and never
        over it. The computed vector may still be reused between entries.
        """
        return content_version({
            "kind": self.source.kind, "id": self.source.id, "part": self.source.part,
            "input": self.input_version, "config": self.config,
        })

    def stale(self, input_version: Optional[str], config: str) -> frozenset[Stale]:
        """What is wrong with it, given the input and config wanted now.

        Pass None for ``input_version`` when the source or that part of it is
        deleted, or the reader may not see it.
        """
        if input_version is None:
            return frozenset({Stale.GONE})
        reasons = set()
        if input_version != self.input_version:
            reasons.add(Stale.SOURCE)
        if config != self.config:
            reasons.add(Stale.CONFIG)
        return frozenset(reasons)
