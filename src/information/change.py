"""What can happen to an item, for the change log and for its history."""
from __future__ import annotations

from enum import Enum


class Change(str, Enum):
    """What a change log entry says. An index decides from it what to redo."""

    CONTENT = "content"            # created or edited: read it again
    ACCESS = "access"              # owner or sharing: check who may see it
    LOCATION = "location"          # moved or renamed: nothing to embed again
    DELETED = "deleted"


class HistoryKind(str, Enum):
    """Why a statement has a newer form. Only a person or clear evidence says which.

    When nobody said, it is a REVISION, which claims nothing about the world.
    """

    REVISION = "revision"          # the text was edited
    TRANSITION = "transition"      # the world changed; the old text was true until then
    CORRECTION = "correction"      # the old text was wrong and was never true
    OBSERVATION = "observation"    # someone learned it; says nothing about when it began
