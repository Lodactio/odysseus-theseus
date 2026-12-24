"""Which model calls are background work, and how they give way to a person.

A local model server handles one request at a time (``_local_model_slot`` in
``src/llm_core.py``). A foreground call, such as a chat reply, takes the server
from a background call. Only that model call ends; it is made again once the
server is free, so the task it belongs to goes on.

Work that runs without a person waiting calls :func:`background_model_work`
around itself. Model calls made inside it are background calls, including ones
in shared code that never names a workload.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Optional

BACKGROUND = "background"
FOREGROUND = "foreground"

RESTARTS_SETTING = "background_model_restarts_max"
IDLE_SETTING = "background_model_idle_seconds"
INT_RANGES = {RESTARTS_SETTING: (0, 1000)}
FLOAT_RANGES = {IDLE_SETTING: (0.0, 3600.0)}

_in_background: ContextVar[bool] = ContextVar("background_model_work", default=False)


@contextmanager
def background_model_work():
    """Treat every model call made inside as background work."""
    token = _in_background.set(True)
    try:
        yield
    finally:
        _in_background.reset(token)


def resolve_workload(workload: Optional[str]) -> str:
    if _in_background.get() or str(workload or "").lower() == BACKGROUND:
        return BACKGROUND
    return FOREGROUND


@dataclass
class BackgroundCall:
    """One attempt at a background model call.

    The attempt runs in its own asyncio task, so ending it is never mistaken
    for cancelling the run that waits for it (a person pressing Stop).
    """

    protected: bool = False  # restarted often enough; now it may finish
    preempted: bool = False
    task: Optional[asyncio.Task] = None

    def give_way(self) -> bool:
        """End this attempt for a foreground call. False if it goes on."""
        if self.protected or self.preempted or self.task is None or self.task.done():
            return False
        self.preempted = self.task.cancel()
        return self.preempted


def _number_setting(key: str, low: float, high: float) -> float:
    from src.settings import DEFAULT_SETTINGS, get_setting

    default = DEFAULT_SETTINGS[key]
    try:
        value: Any = float(get_setting(key, default))
    except Exception:
        return float(default)
    if value != value:
        return float(default)
    return max(low, min(value, high))


def max_restarts() -> int:
    """How often one background call may be interrupted before it may finish."""
    return int(_number_setting(RESTARTS_SETTING, *INT_RANGES[RESTARTS_SETTING]))


def idle_seconds() -> float:
    """How long a server must be free of foreground calls before a background
    call starts, so it does not slip in between the steps of one chat reply."""
    return _number_setting(IDLE_SETTING, *FLOAT_RANGES[IDLE_SETTING])
