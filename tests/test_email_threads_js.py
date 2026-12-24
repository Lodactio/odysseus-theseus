"""Run the Email conversation-threading frontend contracts in the pytest CI shards."""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_email_thread_grouping_conversation_plan_and_preference_contracts():
    result = subprocess.run(
        ["node", "--test", "tests/emailThreads.test.mjs"], cwd=ROOT,
        env=dict(os.environ), capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
