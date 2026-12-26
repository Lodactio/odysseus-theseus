"""Python runner for the Node unit tests of static/js/jobResume.js."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_job_resume_client_js():
    result = subprocess.run(
        ["node", "--test", "tests/jobResumeClient.test.mjs"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
