"""Runs the ProseMirror visual surface suite (tests/visualSurface.test.mjs).

This wrapper puts the node:test suite in the normal pytest job.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary not on PATH")
def test_visual_surface_commands():
    result = subprocess.run(
        ["node", "--test", "tests/visualSurface.test.mjs"],
        cwd=_REPO,
        capture_output=True,
        timeout=60,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"node --test failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
