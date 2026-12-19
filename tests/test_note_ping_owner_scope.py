"""The background note-reminder scan sends legacy null-owner notes only to the single user.

With accounts set up, a note nobody owns is hidden from every account's Notes
list, so no account's reminder channel (email, ntfy, webhook) may carry its
contents. With auth off or not yet configured, null-owner notes are the one
user's notes and still remind them.
"""
import datetime
from types import SimpleNamespace

import pytest

from tests.helpers.database import disposable_database


@pytest.fixture
def scan(tmp_path, monkeypatch):
    import core.auth as auth_mod
    import src.owner_identity as owner_identity
    from core import database
    from routes import note_routes  # noqa: F401
    from src.reminders import delivery as reminder_delivery
    from src import builtin_actions, settings

    mode = SimpleNamespace(configured=True, disabled=False)
    dispatched = []

    class _Auth:
        @property
        def is_configured(self):
            return mode.configured

    async def dispatch(**kw):
        dispatched.append(kw)
        return {"browser_sent": True}

    monkeypatch.setattr(auth_mod, "AuthManager", _Auth)
    monkeypatch.setattr(owner_identity, "auth_disabled", lambda: mode.disabled)
    monkeypatch.setattr(reminder_delivery, "dispatch_reminder", dispatch)
    monkeypatch.setattr(settings, "load_settings", lambda: {"reminder_channel": "browser"})
    monkeypatch.setattr(builtin_actions, "DATA_DIR", str(tmp_path))
    due = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + "Z"
    with disposable_database(tmp_path) as factory:
        monkeypatch.setattr(database, "SessionLocal", factory)
        with factory() as db:
            db.add(database.Note(id="mine", owner="alice", title="Alice's", due_date=due))
            db.add(database.Note(id="legacy", owner=None, title="Nobody's", due_date=due))
            db.add(database.Note(id="bobs", owner="bob", title="Bob's", due_date=due))
            db.commit()

        async def run(owner="alice"):
            dispatched.clear()
            await builtin_actions.action_ping_notes(owner)
            return sorted(d["note_id"] for d in dispatched)

        yield SimpleNamespace(run=run, mode=mode)


@pytest.mark.asyncio
async def test_accounts_mode_keeps_null_owner_notes_off_every_account(scan):
    assert await scan.run("alice") == ["mine"]
    assert await scan.run("bob") == ["bobs"]


@pytest.mark.asyncio
@pytest.mark.parametrize("configured,disabled", [(False, False), (True, True)])
async def test_single_user_modes_still_remind_null_owner_notes(scan, configured, disabled):
    scan.mode.configured, scan.mode.disabled = configured, disabled
    assert await scan.run("alice") == ["legacy", "mine"]
