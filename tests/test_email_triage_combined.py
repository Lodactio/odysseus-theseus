"""Background email triage: one combined model call, rules first, per-label fallback.

The poller labels new mail for classification (tags, spam) and calendar
events. With ``email_triage_combined`` on (default) both labels come from one
call; a missing or garbled part falls back to that feature's own call, and
deterministic rules settle "not spam" without the model. The outcomes (tags
row, Junk move, calendar events) must match the separate-call path.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import core.database as cdb
from routes.email import email_triage
from tests.helpers.fake_imap_server import FakeImapServer, session_factory

_URL = "https://utility.example.invalid/v1/chat/completions"


def _raw_email(*, sender, subject, body, message_id, extra_headers=b""):
    return (
        b"From: " + sender.encode() + b"\r\n"
        b"To: Alice <alice@example.com>\r\n"
        b"Subject: " + subject.encode() + b"\r\n"
        b"Message-ID: " + message_id.encode() + b"\r\n"
        b"Date: Tue, 01 Dec 2026 09:00:00 +0000\r\n"
        + extra_headers
        + b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        + body.encode()
    )


MEETING = {
    "raw": _raw_email(
        sender="Sam Lee <sam@client.example>",
        subject="Project review on Thursday",
        message_id="<meeting@client.example>",
        body=("Hi Alice, can we hold the project review on Thursday 3 December at 14:00 "
              "in Room 2? Please confirm so I can book it. Thanks, Sam."),
    ),
    "classification": {"tags": ["work", "calendar", "action-needed"], "spam": False,
                       "reason": "client asks to confirm a meeting"},
    "events": [{"action": "create", "title": "Project review with Sam",
                "date": "2026-12-03T14:00:00", "end_date": None,
                "location": "Room 2", "description": "Confirm with Sam"}],
}

PROMO = {
    "raw": _raw_email(
        sender="Deals <deals@shop.example>",
        subject="Limited time: 50% off everything",
        message_id="<promo@shop.example>",
        extra_headers=b"List-Unsubscribe: <mailto:unsub@shop.example>\r\n",
        body=("Our biggest sale of the year is here. Use code SAVE50 at checkout for half off "
              "every item in the store until Sunday. Shop now before it is gone!"),
    ),
    "classification": {"tags": ["promo", "urgent"], "spam": True, "reason": "marketing blast"},
    "events": [],
}


class FakeLLM:
    """Answers each prompt kind from the message's labels and counts calls."""

    def __init__(self, labels, *, combined_reply=None):
        self.labels = labels
        self.combined_reply = combined_reply
        self.calls = []

    async def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        if system.rstrip().endswith("just the JSON array.") or "Return ONLY a JSON array" in system:
            kind = "calendar"
            reply = json.dumps(self.labels["events"])
        elif "Triage the email" in system:
            kind = "combined"
            reply = self.combined_reply if self.combined_reply is not None else (
                "<think>checking</think>```json\n"
                + json.dumps({"classification": self.labels["classification"],
                              "events": self.labels["events"]})
                + "\n```"
            )
        elif "Classify the email" in system:
            kind = "classify"
            reply = json.dumps(self.labels["classification"])
        else:
            raise AssertionError(f"unexpected prompt: {system[:80]}")
        self.calls.append((kind, kwargs.get("max_tokens")))
        return reply


@pytest.fixture
def imap_server():
    with FakeImapServer() as server:
        yield server


@pytest.fixture
def poll_env(tmp_path, monkeypatch, imap_server):
    import routes.calendar_routes as calendar_routes
    import routes.email.email_helpers as email_helpers
    import routes.email.email_pollers as email_pollers

    monkeypatch.setattr("src.constants.DATA_DIR", str(tmp_path))
    engine = create_engine(f"sqlite:///{tmp_path / 'calendar.db'}")
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    monkeypatch.setattr(calendar_routes, "SessionLocal", factory)

    async def no_push(*args, **kwargs):
        return None

    monkeypatch.setattr(calendar_routes, "_push_caldav_event_after_commit", no_push)

    db_path = tmp_path / "scheduled_emails.db"
    monkeypatch.setattr(email_helpers, "SCHEDULED_DB", db_path)
    monkeypatch.setattr(email_pollers, "SCHEDULED_DB", db_path)
    email_helpers._init_scheduled_db()

    moves = []

    async def fake_move(owner, account_id, uid, message_id, dest):
        moves.append(dest)
        return True

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(email_pollers, "_owner_for_email_account", lambda _aid: "alice")
    monkeypatch.setattr(email_pollers, "_get_email_config",
                        lambda account_id=None, owner="": {"from_address": "alice@example.com"})
    monkeypatch.setattr(email_pollers, "resolve_task_candidates",
                        lambda owner=None: [(_URL, "utility-model", {})])
    monkeypatch.setattr(email_pollers, "_detect_spam_folder", lambda conn: "Junk")
    monkeypatch.setattr(email_pollers, "_move_to_spam", fake_move)
    monkeypatch.setattr(email_pollers, "known_contact_addresses", lambda owner: set())
    monkeypatch.setattr("asyncio.sleep", no_sleep)

    async def run(message, settings, llm, *, known=None):
        for table in ("email_tags", "email_calendar_extractions", "email_calendar_settlements"):
            with sqlite3.connect(db_path) as c:
                try:
                    c.execute(f"DELETE FROM {table}")
                except sqlite3.OperationalError:
                    pass
        with factory() as db:
            db.query(cdb.CalendarEvent).delete()
            db.commit()
        moves.clear()
        if known is not None:
            monkeypatch.setattr(email_pollers, "known_contact_addresses", lambda owner: set(known))
        monkeypatch.setattr(email_pollers, "_load_settings", lambda: dict(settings))
        imap_server.folders["INBOX"].messages.clear()
        imap_server.add_message("INBOX", message["raw"])
        monkeypatch.setattr(email_pollers, "_imap_session", session_factory(imap_server))
        monkeypatch.setattr(email_pollers, "task_llm_call_async", llm)
        result = await email_pollers._auto_summarize_pass_single(account_id="acct-alice")
        assert not result.startswith(("Error", "Email account")), result
        with sqlite3.connect(db_path) as c:
            row = c.execute("SELECT tags, spam_verdict, spam_reason FROM email_tags").fetchone()
        with factory() as db:
            events = sorted((e.summary, e.location) for e in db.query(cdb.CalendarEvent).all())
        tags = json.loads(row[0]) if row else None
        return {"tags": tags, "spam": bool(row[1]) if row else None,
                "reason": row[2] if row else None, "moves": list(moves), "events": events}

    monkeypatch.setattr(
        "src.tool_security.owner_is_admin_or_single_user", lambda owner: True, raising=False
    )
    return run


_ALL = {"email_auto_tag": True, "email_auto_spam": True, "email_auto_calendar": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [MEETING, PROMO], ids=["meeting", "promo"])
async def test_combined_call_matches_separate_calls(poll_env, message):
    separate = FakeLLM(message)
    separate_out = await poll_env(message, {**_ALL, "email_triage_combined": False}, separate)
    combined = FakeLLM(message)
    combined_out = await poll_env(message, _ALL, combined)

    assert [k for k, _ in separate.calls] == ["calendar", "classify"]
    assert [k for k, _ in combined.calls] == ["combined"]
    assert combined_out == separate_out
    # The combined call keeps the larger (calendar) output budget.
    assert combined.calls[0][1] >= separate.calls[0][1]


@pytest.mark.asyncio
async def test_output_budgets_come_from_settings(poll_env, monkeypatch):
    import src.settings as settings_mod

    chosen = {"email_calendar_max_tokens": 5000, "email_classification_max_tokens": 700}
    real = settings_mod.get_setting
    monkeypatch.setattr(settings_mod, "get_setting",
                        lambda key, default=None: chosen.get(key, real(key, default)))
    separate, combined = FakeLLM(MEETING), FakeLLM(MEETING)
    await poll_env(MEETING, {**_ALL, "email_triage_combined": False}, separate)
    await poll_env(MEETING, _ALL, combined)

    assert separate.calls == [("calendar", 5000), ("classify", 700)]
    assert combined.calls == [("combined", 5000)]


@pytest.mark.asyncio
async def test_representative_outcomes(poll_env):
    meeting = await poll_env(MEETING, _ALL, FakeLLM(MEETING))
    assert meeting["tags"] == ["work", "calendar", "action-needed"]
    assert meeting["spam"] is False and meeting["moves"] == []
    assert meeting["events"] == [("Project review with Sam", "Room 2")]

    promo = await poll_env(PROMO, _ALL, FakeLLM(PROMO))
    # promo -> marketing; bulk mail never keeps "urgent".
    assert promo["tags"] == ["marketing"]
    assert promo["spam"] is True and promo["moves"] == ["Junk"]
    assert promo["events"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    "I could not decide.",
    "[]",
    '{"classification": "spam"}',
], ids=["prose", "array", "wrong-shape"])
async def test_invalid_combined_output_falls_back_to_per_label_calls(poll_env, reply):
    llm = FakeLLM(MEETING, combined_reply=reply)
    out = await poll_env(MEETING, _ALL, llm)
    assert [k for k, _ in llm.calls] == ["combined", "calendar", "classify"]
    assert out["tags"] == ["work", "calendar", "action-needed"]
    assert out["events"] == [("Project review with Sam", "Room 2")]


@pytest.mark.asyncio
async def test_partial_combined_output_only_refetches_missing_part(poll_env):
    reply = json.dumps({"classification": MEETING["classification"]})
    llm = FakeLLM(MEETING, combined_reply=reply)
    out = await poll_env(MEETING, _ALL, llm)
    assert [k for k, _ in llm.calls] == ["combined", "calendar"]
    assert out["events"] == [("Project review with Sam", "Room 2")]
    assert out["tags"] == ["work", "calendar", "action-needed"]


@pytest.mark.asyncio
async def test_combined_call_raising_falls_back(poll_env):
    inner = FakeLLM(MEETING)

    async def flaky(messages, **kwargs):
        if "Triage the email" in messages[0]["content"]:
            inner.calls.append(("combined", kwargs.get("max_tokens")))
            raise RuntimeError("endpoint down")
        return await inner(messages, **kwargs)

    out = await poll_env(MEETING, _ALL, flaky)
    assert [k for k, _ in inner.calls] == ["combined", "calendar", "classify"]
    assert out["events"] == [("Project review with Sam", "Room 2")]


@pytest.mark.asyncio
@pytest.mark.parametrize("settings,expected", [
    ({"email_auto_tag": True}, ["classify"]),
    ({"email_auto_calendar": True}, ["calendar"]),
], ids=["tags-only", "calendar-only"])
async def test_only_enabled_features_are_asked(poll_env, settings, expected):
    llm = FakeLLM(MEETING)
    out = await poll_env(MEETING, settings, llm)
    assert [k for k, _ in llm.calls] == expected
    if "email_auto_calendar" not in settings:
        assert out["events"] == []
    else:
        assert out["tags"] is None


@pytest.mark.asyncio
async def test_own_mail_spam_settled_by_rule_without_model(poll_env):
    own = dict(PROMO, raw=PROMO["raw"].replace(b"Deals <deals@shop.example>", b"Alice <alice@example.com>"))
    llm = FakeLLM(PROMO)
    out = await poll_env(own, {"email_auto_spam": True}, llm)
    assert llm.calls == []
    assert out["spam"] is False and out["moves"] == [] and out["reason"] == "own message"


@pytest.mark.asyncio
async def test_saved_contact_is_never_moved_to_junk(poll_env):
    llm = FakeLLM(PROMO)
    out = await poll_env(PROMO, {"email_auto_tag": True, "email_auto_spam": True}, llm,
                         known={"deals@shop.example"})
    assert [k for k, _ in llm.calls] == ["classify"]  # tags still need the model
    assert out["tags"] == ["marketing"]
    assert out["spam"] is False and out["moves"] == []


@pytest.mark.asyncio
async def test_saved_contact_rule_ignored_when_authentication_fails(poll_env):
    spoofed = dict(PROMO, raw=PROMO["raw"].replace(
        b"List-Unsubscribe", b"Authentication-Results: mx.example; dmarc=fail\r\nList-Unsubscribe"))
    out = await poll_env(spoofed, {"email_auto_spam": True}, FakeLLM(PROMO),
                         known={"deals@shop.example"})
    assert out["spam"] is True and out["moves"] == ["Junk"]


# ── Pure helpers ───────────────────────────────────────────────────────────

def test_parse_combined_tolerates_prose_and_takes_last_answer():
    raw = ('Thinking {"note": 1}. Answer: {"classification": {"tags": ["work"], "spam": false}, '
           '"events": [{"action": "noop"}]} done')
    parsed = email_triage.parse_combined_triage(raw, classify=True, calendar=True)
    assert parsed["classification"] == {"tags": ["work"], "spam": False}
    assert parsed["events"] == [{"action": "noop"}]


def test_parse_combined_rejects_missing_or_malformed_parts():
    raw = '{"classification": {"tags": ["work"]}, "events": "none"}'
    assert email_triage.parse_combined_triage(raw, classify=True, calendar=True) == {
        "classification": None, "events": None,
    }
    assert email_triage.parse_combined_triage("", classify=True, calendar=True) == {
        "classification": None, "events": None,
    }


def test_string_spam_flag_is_read_as_its_meaning():
    tags, is_spam, _ = email_triage.normalize_classification(
        {"tags": "Action_Needed", "spam": "false"}, is_automated=False)
    assert tags == ["action-needed"] and is_spam is False
    assert email_triage.normalize_classification({"spam": "true"}, is_automated=False)[1] is True


def test_combined_prompt_lists_only_requested_keys():
    msgs = email_triage.build_combined_triage_messages(
        classify=True, calendar=False, folder="INBOX", is_sent=False,
        sender="a@b", subject="s", date="", body="b")
    assert '"classification"' in msgs[0]["content"] and '"events"' not in msgs[0]["content"]
