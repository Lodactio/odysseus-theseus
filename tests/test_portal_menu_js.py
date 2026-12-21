"""Run the shared portal-menu and Deep Research hit-test browser checks."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def _playwright_ready() -> bool:
    if not NODE:
        return False
    probe = subprocess.run(
        ["node", "-e", "require.resolve('playwright')"],
        cwd=ROOT,
        capture_output=True,
    )
    return probe.returncode == 0


pytestmark = pytest.mark.skipif(
    not _playwright_ready(),
    reason="node with the playwright package is required (npm ci)",
)


def _run_node(script: str, extra_env: dict | None = None) -> None:
    env = os.environ.copy()
    chrome = env.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or env.get("CHROME_PATH")
    if not chrome and Path("/usr/local/bin/google-chrome").exists():
        env["CHROME_PATH"] = "/usr/local/bin/google-chrome"
        env["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"] = "/usr/local/bin/google-chrome"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        ["node", str(ROOT / script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_portal_menu_helper_behaviour():
    _run_node("tests/portalMenu.test.mjs")


def test_research_history_job_menu_is_hit_testable(tmp_path):
    shot = tmp_path / "research-job-menu.png"
    _run_node("tests/researchJobMenuHitTest.mjs", {"RESEARCH_MENU_SCREENSHOT": str(shot)})
    assert shot.is_file()
