"""The facts that decide whether an item may be used at all.

Eligibility comes before ranking. A search filters on these facts; it does not
rank first and remove other people's items afterwards.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Origin(str, Enum):
    PERSON = "person"
    MODEL = "model"
    IMPORT = "import"
    OUTSIDE = "outside"            # mail, web pages and other people's text
    UNKNOWN = "unknown"            # older items do not say


@dataclass(frozen=True)
class ItemFacts:
    """What an index stores beside each entry. Shares are not among them."""

    owner: str = ""                # an account ID; empty when nobody is recorded
    project: str = ""              # empty until Theseus has projects
    origin: Origin = Origin.UNKNOWN
    # True for outside content and for anything made from it, whoever made it.
    untrusted: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "origin", Origin(self.origin))
        if self.origin is Origin.OUTSIDE:
            object.__setattr__(self, "untrusted", True)


def may_see(facts: ItemFacts, user: str, *, sign_in_on: bool, shared_with_user: bool = False) -> bool:
    """Whether ``user`` may see an item with these facts.

    ``user`` and ``facts.owner`` are both permanent account IDs. Never compare
    usernames here: a username can be renamed, or used again by someone else.
    ``shared_with_user`` is the store's answer now, not a copy kept in an index.
    With sign-in off there is one person, who sees everything. With it on, an
    item without an owner is hidden until it is assigned to someone.
    """
    if not sign_in_on:
        return True
    if not user or not facts.owner:
        return False
    return facts.owner == user or shared_with_user
