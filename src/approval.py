"""Whether an operation waits for a person.

This is the one rule for every route (decision 16 in
docs/theseus/decisions/0004-execution-contract.md): what counts is the
operation and who chose it, not whether a chat, a scheduled task or a worker
asks for it. The operation itself calls it, for example ``src/mail/interface.py``
and ``src/external_actions.py``.
"""
from __future__ import annotations

from typing import Callable

from src.execution.caller import Caller, CallerKind

# A model wrote what these ask for, or may have. The others are a person, or
# Theseus carrying out what a person has set up.
_CHOSEN_BY_A_MODEL = frozenset({CallerKind.AGENT, CallerKind.TASK})


def waits_for_a_person(caller: Caller, approval_is_on: Callable[[], bool]) -> bool:
    """``approval_is_on`` reads the user's setting for this kind of operation.
    When it cannot be read, the operation waits."""
    if caller.kind not in _CHOSEN_BY_A_MODEL:
        return False
    try:
        return bool(approval_is_on())
    except Exception:
        return True
