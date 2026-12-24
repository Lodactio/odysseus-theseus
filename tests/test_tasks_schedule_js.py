"""Runs the Tasks schedule-form domain suite (tests/tasksSchedule.test.mjs).

Recurrence rule building, cron descriptions and the urgency sort live in
frontend/src/features/tasks/domain; this wrapper puts the node:test suite in
the normal pytest job.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary not on PATH")
def test_tasks_schedule_domain_behavior():
    result = subprocess.run(
        ["node", "--test", "tests/tasksSchedule.test.mjs"],
        cwd=_REPO,
        capture_output=True,
        timeout=60,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"node --test failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
