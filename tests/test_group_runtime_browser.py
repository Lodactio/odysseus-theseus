"""Run the real app and Chromium under the isolated pytest CI runner."""

import os
from pathlib import Path
import signal
import subprocess
import sys


def test_group_runtime_browser():
    """Exercise both auth modes with a local provider and disposable databases."""
    root = Path(__file__).resolve().parents[1]
    with subprocess.Popen(
        ["node", "scripts/verify_group_runtime.mjs"],
        cwd=root,
        env={**os.environ, "ODYSSEUS_TEST_PYTHON": sys.executable},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    ) as runtime:
        try:
            output, _ = runtime.communicate(timeout=300)
        except subprocess.TimeoutExpired:
            # Stop the app and its browser too if the test driver stalls.
            os.killpg(runtime.pid, signal.SIGKILL)
            raise
        assert runtime.returncode == 0, output
        assert "ALL RUNTIME CHECKS PASSED" in output, output
