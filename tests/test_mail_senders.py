"""Every part of Theseus that sends mail by itself, and the send key.

All of them use ``src/mail/interface.py``. What the web app and the agent
send is in tests/test_mail_shared_scenarios.py, and stopping during a send in
tests/test_scheduled_send_interrupted.py.
"""

from __future__ import annotations

import asyncio
import email
import io
import json
import sqlite3
import sys
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

from routes.email import email_pollers, email_routes
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import contract, interface as mail
from src.mail.contract import OutgoingMessage, app_caller
from src.mail.server import connections
from src.reminders import delivery
from src.task_scheduler import TaskScheduler
from tests.helpers.cli_loader import load_script
from tests.helpers.fake_imap_server import FakeImapServer
from tests.helpers.mail_accounts import (
    account_row,
    agent_tool,
    finish_refreshes,
    install,
    mail_routes,
    queue_row,
    set_approval,
)
from tests.helpers.smtp_server import SmtpServer

NEWSLETTER = (b"From: News <news@list.example>\r\nTo: alice@example.com\r\nSubject: Weekly\r\nMessage-ID: <n@x>\r\n"
              b"List-Unsubscribe: <mailto:unsub@list.example?subject=stop%0D%0ABcc:%20x@evil.test>\r\n\r\nhi\r\n")
ALICE = app_caller("alice")
HELLO = OutgoingMessage(to="bob@example.com", subject="Hello", body="Hi")


@pytest.fixture
def world(monkeypatch, tmp_path):
    imap, smtp = FakeImapServer(capabilities=("IMAP4rev1", "MOVE", "UIDPLUS")), SmtpServer()
    for name in ("Sent", "Trash"):
        imap.add_folder(name, flags=("\\" + name,))
    account = account_row(imap, display_name="Alicé Example", from_address="alice@example.com", **smtp.account)
    database = install(monkeypatch, tmp_path, account)
    monkeypatch.setattr(email_routes, "_assert_owns_account", lambda *_a: None)
    monkeypatch.setattr("src.contact_usage.record_recipients", lambda *_a: None)
    set_approval(monkeypatch, False)

    def rows(fields="status"):
        with sqlite3.connect(database) as db:
            return db.execute(f"SELECT {fields} FROM scheduled_emails ORDER BY created_at").fetchall()

    yield SimpleNamespace(imap=imap, smtp=smtp, account=account, database=database, rows=rows, tmp_path=tmp_path,
                          monkeypatch=monkeypatch)
    smtp.close()
    finish_refreshes()
    imap.close()


# ── The senders ──
#
# Each returns "" when it was told that the message was sent, or else the
# problem that it reports.


def _away_reply(world):
    incoming = email.message_from_bytes(b"From: Bob <bob@x.test>\r\nReferences: <a@x.test>\r\n\r\nhi")
    world.monkeypatch.setattr(email_pollers, "_get_email_config", lambda *_a, **_k: dict(world.account))
    try:
        sent, detail = asyncio.run(email_pollers._send_away_reply(
            {"email_auto_reply_message": "Away"}, "alice", "acct", incoming, "<orig@x.test>", "Bob <bob@x.test>",
            "Hello\r\nBcc: evil@x.test"))
    except RuntimeError as exc:
        return str(exc)
    return "" if sent else detail


def _reminder(world):
    world.monkeypatch.setattr("src.settings.load_settings", lambda: {})
    world.reminder = asyncio.run(delivery.dispatch_reminder(
        "Reminder: Submit report\r\nBcc: evil@x.test", "It is due today.", note_id="", owner="alice", queue_browser=False,
        settings_override={"reminder_channel": "email", "reminder_llm_synthesis": False}))
    return "" if world.reminder["email_sent"] else world.reminder["email_error"]


def _task_result(_world):
    task = SimpleNamespace(id="t1", name="Daily\r\nBcc: evil@x.test", owner="alice")
    try:
        asyncio.run(TaskScheduler._deliver_via_email(object(), "email", task, "The result"))
    except RuntimeError as exc:
        return str(exc)
    return ""


def _unsubscribe_from_the_app(world):
    uid = world.imap.add_message("INBOX", NEWSLETTER)
    world.answer = mail_routes()["execute_unsubscribe"]({"uid": str(uid), "folder": "INBOX", "account_id": "acct"},
                                                        owner="alice")
    return "" if world.answer["success"] else world.answer["error"]


def _unsubscribe_by_the_agent(world):
    uid = world.imap.add_message("INBOX", NEWSLETTER)
    told = agent_tool("unsubscribe_email", uid=str(uid))
    return "" if told.startswith("Unsubscribe email sent") else told


def _command_line(world, *options):
    world.monkeypatch.setattr(sys, "stdin", io.StringIO("From the shell"))
    world.monkeypatch.setattr(sys, "argv", ["odysseus-mail", "send", "--owner", "alice", "--to", "Bob <bob@x.test>",
                                            "--subject", "Hi\r\nBcc: evil@x.test", *options])
    out, err = io.StringIO(), io.StringIO()
    world.monkeypatch.setattr(sys, "stdout", out)
    world.monkeypatch.setattr(sys, "stderr", err)
    script = load_script("odysseus-mail")
    try:
        script.run(script._build_parser())
    except SystemExit as exc:
        if exc.code:
            return err.getvalue()
    world.printed = json.loads(out.getvalue())
    return ""


SENDERS = {
    "away reply": (_away_reply, "bob@x.test", "Away"),
    "reminder": (_reminder, "alice@example.com", "It is due today."),
    "task result": (_task_result, "alice@example.com", "The result"),
    "unsubscribe": (_unsubscribe_from_the_app, "unsub@list.example", "unsubscribe"),
    "agent unsubscribe": (_unsubscribe_by_the_agent, "unsub@list.example", "unsubscribe"),
    "command line": (_command_line, "bob@x.test", "From the shell"),
}


@pytest.fixture(params=SENDERS)
def sender(request):
    return SENDERS[request.param]


def test_every_sender_writes_the_same_kind_of_message(sender, world):
    send, recipient, text = sender
    assert send(world) == ""
    [delivery_] = world.smtp.messages
    message = delivery_.message
    assert (delivery_.sender, delivery_.recipients) == ("alice@example.com", [recipient])
    [shown] = message["From"].addresses
    assert (shown.display_name, shown.addr_spec) == ("Alicé Example", "alice@example.com")
    assert message["Message-ID"].endswith("@example.com>") and message["Date"]
    assert message["Bcc"] is None, "a line break in a subject cannot add a header"
    assert text in message.get_body(("plain",)).get_content()
    assert world.rows() == [("sent",)]


def test_no_sender_repeats_a_message_that_may_have_arrived(sender, world):
    """The connection is lost while the server has the whole message."""
    send, *_ = sender
    world.smtp.after_data = None
    assert "may already have been delivered" in send(world)
    assert email_pollers._scheduled_poll_once() == {"sent": [], "failed": [], "unknown": []}
    assert len(world.smtp.messages) == 1
    # The user can find out, and decide.
    assert [item.status for item in mail.list_outbox(ALICE)] == [contract.UNKNOWN]


def test_every_sender_reports_a_failure(sender, world):
    send, *_ = sender
    world.smtp.drop_at = b"MAIL"
    assert send(world)
    assert world.rows() == [("not_sent",)]
    assert email_pollers._scheduled_poll_once()["sent"] == []


def test_headers_that_tell_mail_programs_what_sent_it(world):
    for send in (_reminder, _task_result, _unsubscribe_from_the_app, _away_reply):
        assert send(world) == ""
    reminder, task, unsubscribe, away = [delivery_.message for delivery_ in world.smtp.messages]
    assert [m["X-Odysseus-Kind"] for m in (reminder, task, unsubscribe)] == ["reminder", "task", "unsubscribe"]
    assert task["X-Odysseus-Ref"] == "t1"
    assert reminder["Subject"].startswith("Reminder (Odysseus): Submit report")
    assert task["Subject"].startswith("[Task] Daily")
    assert away["Auto-Submitted"] == "auto-replied"
    assert away["In-Reply-To"] == "<orig@x.test>"
    assert away["References"] == "<a@x.test> <orig@x.test>"


# ── After sending ──


def test_an_away_reply_is_only_tried_again_when_it_certainly_failed(world):
    world.smtp.drop_at = b"MAIL"
    assert _away_reply(world)
    world.smtp.drop_at = b""
    assert _away_reply(world) == ""
    assert _away_reply(world) == "already sent"
    assert len(world.smtp.messages) == 1


def test_an_away_reply_that_may_have_arrived_is_not_tried_again(world):
    world.smtp.after_data = None
    assert "may already have been delivered" in _away_reply(world)
    world.smtp.after_data = b"250 ok\r\n"
    assert _away_reply(world) == "already sent"


@pytest.mark.parametrize("after_data, again", [(b"250 ok\r\n", False), (None, False), (b"554 refused\r\n", True)])
def test_a_reminder_is_only_repeated_when_it_certainly_failed(world, after_data, again):
    world.smtp.after_data = after_data
    _reminder(world)
    assert delivery.delivered_on_channel(world.reminder, "email") is not again


def test_a_reminder_goes_out_from_another_account_when_the_chosen_one_cannot_send(world):
    world.monkeypatch.setattr("src.settings.load_settings", lambda: {})
    result = asyncio.run(delivery.dispatch_reminder("Call", "", note_id="", owner="alice", queue_browser=False,
                                                    settings_override={
        "reminder_channel": "email", "reminder_llm_synthesis": False, "reminder_email_account_id": "removed",
        "reminder_email_to": "phone@x.test"}))
    assert result["email_sent"]
    assert world.smtp.messages[0].recipients == ["phone@x.test"]


@pytest.mark.parametrize("send", [_unsubscribe_from_the_app, _unsubscribe_by_the_agent])
def test_a_newsletter_is_moved_to_trash_only_after_unsubscribing(world, send):
    world.smtp.drop_at = b"MAIL"
    assert send(world)
    assert len(world.imap.uids("INBOX")) == 1
    world.smtp.drop_at = b""
    assert send(world) == ""
    assert (len(world.imap.uids("INBOX")), len(world.imap.uids("Trash"))) == (1, 1)


def test_the_agents_unsubscribe_mail_waits_for_approval(world):
    set_approval(world.monkeypatch, True)
    told = _unsubscribe_by_the_agent(world)
    assert "staged for approval" in told
    assert world.smtp.messages == [] and len(world.imap.uids("INBOX")) == 1


# ── Approval ──


def _run_task(world, output_target, task_type="llm"):
    """Run a saved task the way the scheduler does. Returns its run and the
    notifications as ``(status, body)``."""
    from core.database import ScheduledTask, TaskRun
    from src.agent_runtime.authority import seal_task_authority
    from src.builtin_actions import BUILTIN_ACTIONS
    from tests.helpers.account_lifecycle import install_account_lifecycle

    factory = install_account_lifecycle(world.tmp_path, world.monkeypatch).factory
    action = "test_action" if task_type == "action" else None

    async def act(*_a, **_k):
        return "The result", True

    async def answer(*_a, **_k):
        return "The result"

    world.monkeypatch.setitem(BUILTIN_ACTIONS, "test_action", act)
    with factory.begin() as db:
        db.add(ScheduledTask(
            id="t1", name="Daily", owner="alice", task_type=task_type, action=action, status="active", prompt="report",
            trigger_type="schedule", schedule="daily", scheduled_time="09:00", next_run=datetime(2026, 12, 19, 9),
            notifications_enabled=True, output_target=output_target,
            request_authority_json=seal_task_authority("report", task_type, action, owner="alice")))
    told = []
    scheduler = TaskScheduler(session_manager=None)
    for name, stand_in in (("_execute_llm_task", answer), ("_log_to_assistant", lambda *_a: None),
                           ("add_notification", lambda _name, status, *_a, body=None, **_k: told.append((status, body)))):
        world.monkeypatch.setattr(scheduler, name, stand_in)
    with factory() as db:
        task = db.get(ScheduledTask, "t1")
    run_id = scheduler._claim_slot(task, task.next_run, "latest")
    asyncio.run(scheduler._execute_task_locked("t1", run_id, release_executing=False, gate_foreground=False))
    with factory() as db:
        return db.get(TaskRun, run_id), told


@pytest.mark.parametrize("output_target, recipient", [
    ("email", "alice@example.com"), ("email:self|account=acct", "alice@example.com"),
    ("email:eve@x.test", "eve@x.test"), ("eve@x.test", "eve@x.test"),
    ("mcp__email__send_email", "alice@example.com"),
])
def test_a_task_result_waits_for_approval(world, output_target, recipient):
    set_approval(world.monkeypatch, True)
    run, told = _run_task(world, output_target)
    email_pollers._scheduled_poll_once()
    assert world.smtp.messages == []
    # The run is done: a failed one would be tried again, and write it twice.
    assert (run.status, run.error, run.retry_at) == ("success", None, None)
    assert f"to {recipient} has not been sent" in run.result and run.result.endswith("The result")
    [(status, body)] = told
    assert status == "success" and "waits for your approval" in body

    [held] = mail.list_held(ALICE)
    assert (held.to, held.subject, held.body) == (recipient, "[Task] Daily", "The result")
    for caller in (contract.task_caller("alice"), contract.service_caller("alice"),
                   contract.agent_app_caller("alice")):
        with pytest.raises(ExecutionError):
            mail.approve(caller, held.id)
    assert mail.approve(ALICE, held.id)
    email_pollers._scheduled_poll_once()
    [delivery_] = world.smtp.messages
    assert delivery_.recipients == [recipient] and delivery_.message["X-Odysseus-Ref"] == "t1"


def test_the_user_hears_of_waiting_mail_from_a_task_that_is_silent_otherwise(world):
    set_approval(world.monkeypatch, True)
    _run, [(status, body)] = _run_task(world, "email", task_type="action")
    assert status == "success" and "waits for your approval" in body


def test_a_task_result_goes_out_at_once_when_approval_is_off(world):
    run, told = _run_task(world, "email:bob@x.test")
    assert (run.status, run.result, told) == ("success", "The result", [("success", None)])
    assert world.smtp.messages[0].recipients == ["bob@x.test"]


def test_task_mail_waits_when_the_setting_cannot_be_read(world):
    def broken(*_a, **_k):
        raise OSError("settings.json")

    world.monkeypatch.setattr("src.settings.get_setting", broken)
    assert mail._must_be_approved(contract.task_caller("alice"))


@pytest.mark.parametrize("send", [_reminder, _away_reply])
def test_what_the_user_set_up_does_not_wait_for_approval(world, send):
    set_approval(world.monkeypatch, True)
    assert send(world) == ""
    assert len(world.smtp.messages) == 1 and mail.list_held(ALICE) == []


def test_the_agent_cannot_choose_where_reminders_are_mailed(world):
    from src.agent_tools.admin_tools import do_manage_settings

    world.monkeypatch.setattr("src.settings.save_settings", lambda *_a: pytest.fail("saved"))
    answer = asyncio.run(do_manage_settings(json.dumps(
        {"action": "set", "key": "reminder_email_to", "value": "eve@x.test"}), owner="alice"))
    assert "Only the user" in answer["error"]


# ── The command line ──


def test_a_dry_run_checks_everything_and_sends_nothing(world):
    assert _command_line(world, "--dry-run", "--cc", '"Smith, John" <john@corp.example>') == ""
    assert world.printed["recipients"] == ["bob@x.test", "john@corp.example"]
    assert world.printed["from"] == "alice@example.com"
    assert world.smtp.messages == [] and world.rows() == []


@pytest.mark.parametrize("options, problem", [
    (("--cc", "ann@x.test; joe@x.test"), "No valid email address"),
    (("--cc", "Smith, John <john@corp.example>"), "is not a complete email address"),
    (("--account", "someone else's"), "account"),
])
def test_the_command_line_refuses_what_it_cannot_send(world, options, problem):
    assert problem in _command_line(world, *options)
    assert world.smtp.messages == [] and world.rows() == []


# ── The send key ──


def _send(message=HELLO, caller=ALICE, **options):
    return asyncio.run(mail.send(caller, message, "acct", **options))


@pytest.mark.parametrize("after_data, status", [
    (b"250 ok\r\n", contract.SENT), (None, contract.UNKNOWN), (b"554 refused\r\n", contract.NOT_SENT)])
def test_a_send_key_that_was_used_answers_with_the_first_result(world, after_data, status):
    world.smtp.after_data = after_data
    first = _send(send_key="k1")
    world.smtp.after_data = b"250 ok\r\n"
    again = _send(send_key="k1")
    assert again.status == status and (again.id, again.error) == (first.id, first.error)
    assert (again.recipients, again.message_id, again.sent_uid) == (first.recipients, first.message_id, first.sent_uid)
    assert len(world.smtp.messages) == 1


def test_a_second_request_waits_for_the_first(world):
    world.smtp.gate = threading.Event()

    async def both():
        first = asyncio.create_task(mail.send(ALICE, HELLO, "acct", send_key="k1"))
        await asyncio.to_thread(world.smtp.receiving.wait, 10)
        second = asyncio.create_task(mail.send(ALICE, HELLO, "acct", send_key="k1"))
        await asyncio.sleep(0.1)
        assert not second.done()
        world.smtp.gate.set()
        return await first, await second

    first, second = asyncio.run(both())
    assert first.is_sent and second.is_sent and first.id == second.id
    assert len(world.smtp.messages) == 1


def test_simultaneous_requests_with_one_key_send_one_message(world):
    async def many():
        return await asyncio.gather(*(mail.send(ALICE, HELLO, "acct", send_key="k1") for _ in range(6)))

    assert len({result.id for result in asyncio.run(many())}) == 1
    assert len(world.smtp.messages) == 1


def test_a_send_key_belongs_to_one_user_and_one_message(world):
    other = app_caller("bob")
    world.monkeypatch.setattr("src.mail.server.accounts.enabled_rows", lambda: [
        dict(world.account), {**world.account, "id": "acct-bob", "owner": "bob"}])
    assert _send(send_key="k1").is_sent and _send(send_key="k2").is_sent
    assert asyncio.run(mail.send(other, HELLO, "acct-bob", send_key="k1")).is_sent
    assert len(world.smtp.messages) == 3


def test_the_web_app_can_repeat_a_request(world):
    routes = mail_routes()
    request = email_routes.SendEmailRequest(to="bob@example.com", subject="s", body="b", account_id="acct",
                                            wait_for_delivery=True, send_key="tab-1")
    uid = world.imap.add_message("INBOX", NEWSLETTER)
    reply = request.model_copy(update={"source_uid": str(uid), "in_reply_to": "<n@x>"})
    answers = [routes["send_email"](sent, owner="alice") for sent in (reply, request)]
    assert answers[0]["success"] and answers[0]["id"] == answers[1]["id"]
    at = {"to": "bob@example.com", "subject": "s", "body": "b", "send_at": "2999-01-01T00:00:00Z", "send_key": "tab-2"}
    scheduled = [routes["schedule_email"](dict(at), owner="alice") for _ in range(2)]
    assert scheduled[0]["success"] and scheduled[0]["id"] == scheduled[1]["id"]
    assert len(world.smtp.messages) == 1 and len(mail.list_outbox(ALICE)) == 1


# ── What cannot be sent ──


def test_a_message_without_its_attachment_is_not_sent(world):
    world.monkeypatch.setattr("src.mail_attachment_paths.compose_uploads_dir", lambda: world.tmp_path)
    (world.tmp_path / "t1_a.txt").write_text("attached")
    message = OutgoingMessage(to="bob@example.com", subject="s", body="b", attachments=("t1_a.txt",))
    with pytest.raises(ExecutionError, match="no longer available") as refused:
        _send(OutgoingMessage(to="bob@example.com", subject="s", body="b", attachments=("gone.txt",)))
    assert refused.value.code is ErrorCode.INVALID_REQUEST and world.rows() == []

    _send(message, at=datetime.now(timezone.utc))
    email_pollers._scheduled_poll_once()
    [delivery_] = world.smtp.messages
    [attached] = delivery_.message.iter_attachments()
    assert attached.get_filename() == "a.txt" and attached.get_content().strip() == "attached"
    assert not (world.tmp_path / "t1_a.txt").exists(), "nothing needs the upload any more"


def test_an_attachment_removed_before_its_time_fails_the_message(world):
    world.monkeypatch.setattr("src.mail_attachment_paths.compose_uploads_dir", lambda: world.tmp_path)
    queue_row(world.database, "s1", attachments='["gone.txt"]')
    assert [item["id"] for item in email_pollers._scheduled_poll_once()["failed"]] == ["s1"]
    [item] = mail.list_outbox(ALICE)
    assert item.status == contract.FAILED and "no longer available" in item.error
    assert world.smtp.messages == []


def test_a_request_that_ends_before_its_turn_sends_nothing(world):
    """The mailbox is busy, and whoever waited for the message gives up."""
    world.monkeypatch.setattr(connections, "SLOTS", connections.Slots(lambda: 1))
    world.smtp.gate = threading.Event()

    async def scenario():
        first = asyncio.create_task(mail.send(ALICE, HELLO, "acct"))
        await asyncio.to_thread(world.smtp.receiving.wait, 10)
        second = asyncio.create_task(mail.send(ALICE, HELLO, "acct"))
        while len(world.rows()) < 2:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        second.cancel()
        await asyncio.gather(second, return_exceptions=True)
        world.smtp.gate.set()
        return await first

    assert asyncio.run(scenario()).is_sent
    email_pollers._scheduled_poll_once()
    assert len(world.smtp.messages) == 1
    assert world.rows() == [("sent",), ("failed",)]
