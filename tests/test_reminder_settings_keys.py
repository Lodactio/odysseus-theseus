"""The settings endpoint saves only keys that have a default."""

import re
from pathlib import Path

from src.agent_tools.admin_tools import SENSITIVE_SETTINGS
from src.settings import DEFAULT_SETTINGS

PANEL = Path(__file__).resolve().parents[1] / "static/js/settings/reminders.js"


def test_every_setting_the_reminders_panel_saves_has_a_default():
    saved = set(re.findall(r"(?:save|_postSettings)\(\{\s*([a-z_]+):", PANEL.read_text(encoding="utf-8")))  # source-read: the panel and the backend must name the same keys

    assert "reminder_email_account_id" in saved
    assert saved <= set(DEFAULT_SETTINGS)


def test_every_sensitive_setting_has_a_default():
    assert SENSITIVE_SETTINGS <= set(DEFAULT_SETTINGS)
