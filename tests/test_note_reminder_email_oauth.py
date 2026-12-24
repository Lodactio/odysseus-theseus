"""Google accounts have no SMTP password and can still send reminders.
How a reminder is sent is covered in tests/test_mail_senders.py."""

from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]


def test_reminder_settings_offer_oauth_smtp_accounts():
    source = (_REPO / "static" / "js" / "settings" / "reminders.js").read_text(encoding="utf-8")
    helper = source[source.index("const smtpAccountReady"):source.index("const smtpAccountReady") + 260]

    assert "account.has_smtp_password || account.oauth_provider === 'google'" in helper
    assert source.count(".filter(smtpAccountReady)") == 2
