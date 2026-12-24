"""Runs the recurring-event scope suite (tests/calendarRecurrenceScope.test.mjs).

The choices, the PUT body and the DELETE query of the "This event / This and
following events / All events" dialog live in
frontend/src/features/calendar/domain; this wrapper puts the node:test suite
in the normal pytest job.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary not on PATH")
def test_calendar_recurrence_scope_domain_behavior():
    result = subprocess.run(
        ["node", "--test", "tests/calendarRecurrenceScope.test.mjs"],
        cwd=_REPO,
        capture_output=True,
        timeout=60,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"node --test failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
