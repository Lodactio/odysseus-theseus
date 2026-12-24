"""The same mail scenarios through the web app and the agent's email tools.

Both sides use one in-memory IMAP server, one scheduled-mail database (which
also holds the header index) and one account, as they do in an install. The
web side calls the route handlers and the agent side calls the MCP tools by
name, so each test checks what a user or a model would be told.

A scenario that is known to fail is marked ``xfail(strict)`` with its issue.
The change that fixes the issue has to remove the mark.
"""

import asyncio
import json
import re
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

import mcp_servers.email_server as es
from routes.email import email_helpers
from routes.email import email_pollers as ep
from routes.email import email_routes as er
from src.mail.server import connections
from src.tools.contacts import do_resolve_contact
from tests.helpers.fake_imap_server import FakeImapServer, session_factory, simple_message
from tests.helpers.mail_accounts import account_row, finish_refreshes, install, list_folder, mail_routes

OWNER = "alice"
COMMA_NAME = '"Smith, John" <john@corp.example>'


def _run(value):
    return asyncio.run(value) if asyncio.iscoroutine(value) else value


class Web:
    """The mail routes, as the browser calls them."""

    def __init__(self, world):
        self.world = world
        self.endpoints = {getattr(r, "name", ""): r.endpoint for r in er.setup_email_routes().routes}

    def call(self, name, *args, **kwargs):
        return _run(self.endpoints[name](*args, owner=OWNER, **kwargs))

    def list(self, *, unread=False, folder="INBOX", refresh=0):
        result = self.call(
            "list_emails", folder=folder, limit=50, offset=0, filter="unread" if unread else "all",
            from_addr=None, account_id="acct", has_attachments=0, date_from=None, date_to=None,
            cached_only=0, refresh=refresh,
        )
        return {e["subject"] for e in result["emails"]}

    def search(self, query):
        result = self.call("search_emails", q=query, folder="INBOX", limit=50, account_id="acct",
                           local_only=False, scope="folder")
        return {e["subject"] for e in result["emails"]}

    def read(self, uid, folder="INBOX"):
        """The text, and why it is a saved copy or "" when it is not."""
        result = self.call("read_email_by_uid", str(uid), folder=folder, account_id="acct", mark_seen=False, full=True)
        return result.get("body"), result.get("error", "")

    def attachment(self, uid, number, folder="INBOX"):
        """The saved file, or None."""
        result = self.call("get_attachment_path", str(uid), number, folder=folder, account_id="acct")
        return Path(result["path"]) if "path" in result else None

    def contacts(self, name):
        return {(c["name"], c["email"]) for c in _run(self.endpoints["resolve_contact"](name=name, owner=OWNER))["contacts"]}

    def _change(self, name, uid, **kwargs):
        return self.call(name, str(uid), folder="INBOX", account_id="acct", **kwargs)["success"]

    def mark_read(self, uid):
        return self._change("mark_read", uid)

    def mark_unread(self, uid):
        return self._change("mark_unread", uid)

    def archive(self, uid):
        return self._change("archive_email", uid)

    def delete(self, uid, permanent=False):
        if permanent:
            return self._change("delete_email_permanent", uid)
        return self._change("delete_email", uid, message_id=None)

    def bulk_delete(self, uids):
        return self.call("delete_email_bulk", {"uids": uids, "folder": "INBOX", "account_id": "acct"})["success"]

    def send(self, **fields):
        from fastapi import BackgroundTasks

        tasks = BackgroundTasks()
        result = self.call(
            "send_email", er.SendEmailRequest(subject="s", body="b", account_id="acct", **fields), tasks)
        asyncio.run(tasks())
        return result["success"]


class Agent:
    """The MCP email tools, as the model calls them. ``account`` is left out
    by default, which is what a model with one mailbox usually does."""

    def __init__(self, world, account=None):
        self.world = world
        self.account = {"account": account} if account else {}

    def tool(self, name, **arguments):
        arguments = {**self.account, **arguments, es._MCP_OWNER_ARG: OWNER}
        return asyncio.run(es.call_tool(name, arguments))[0].text

    @staticmethod
    def _subjects(text):
        return set(re.findall(r"^\d+\. \*\*(.*)\*\*$", text, re.M))

    def list(self, *, unread=False, folder="INBOX"):
        return self._subjects(self.tool("list_emails", folder=folder, unread_only=unread))

    def search(self, query):
        return self._subjects(self.tool("search_emails", query=query, folders=["INBOX"]))

    def read(self, uid, folder="INBOX"):
        answer = self.tool("read_email", uid=str(uid), folder=folder)
        return answer, answer if answer.startswith("Error") else ""

    def attachment(self, uid, number, folder="INBOX"):
        found = re.search(r"^.*?(/\S+/mail-files/[^\s`]+)", self.tool(
            "download_attachment", uid=str(uid), index=number, folder=folder), re.M)
        return Path(found.group(1)) if found else None

    def contacts(self, name):
        answer = asyncio.run(do_resolve_contact(json.dumps({"name": name}), owner=OWNER))
        return set(re.findall(r"^- (.*) <(.*)> \(email history\)$", answer["output"], re.M))

    def mark_read(self, uid):
        return self.tool("mark_email_read", uid=str(uid)).startswith("Marked")

    def mark_unread(self, uid):
        return self.tool("mark_email_read", uid=str(uid), read=False).startswith("Marked")

    def archive(self, uid):
        return self.tool("archive_email", uid=str(uid)).startswith("Archived")

    def delete(self, uid, permanent=False):
        return self.tool("delete_email", uid=str(uid), permanent=permanent).startswith("Deleted")

    def bulk_delete(self, uids):
        return self.tool("bulk_email", action="delete", uids=[str(u) for u in uids]).startswith("Done")

    def send(self, **fields):
        return self.tool("send_email", subject="s", body="b", **fields).startswith("Sent")


@pytest.fixture
def world(monkeypatch, tmp_path):
    server = FakeImapServer(capabilities=("IMAP4rev1", "MOVE", "UIDPLUS"))
    for name in ("Sent", "Archive", "Trash"):
        server.add_folder(name, flags=("\\" + name,))
    account = account_row(server, owner=OWNER, smtp_host="smtp.example.com", smtp_user=server.user,
                          smtp_password="secret")
    database = install(monkeypatch, tmp_path, account)
    monkeypatch.setattr("src.constants.MAIL_ATTACHMENTS_DIR", str(tmp_path / "mail-files"))
    monkeypatch.setattr("routes.contacts_routes._fetch_contacts", lambda *_a: [])
    monkeypatch.setattr(es, "_fixture_email_enabled", lambda: False)
    monkeypatch.setattr(es, "_read_agent_email_confirm_setting", lambda: False)

    web_config = {**account, "account_id": "acct", "account_name": "Work", "display_name": "Alice Example"}
    monkeypatch.setattr(er, "_assert_owns_account", lambda *a, **k: None)
    monkeypatch.setattr(er, "_resolve_send_config", lambda *a, **k: dict(web_config))
    monkeypatch.setattr(ep, "_get_email_config", lambda *a, **k: dict(web_config))
    monkeypatch.setattr(er, "_record_sent_recipients", lambda *a, **k: None)
    monkeypatch.setattr("src.contact_usage.record_recipients", lambda *a, **k: None)
    for module in (email_helpers, ep):
        monkeypatch.setattr(module, "_imap_session", session_factory(server))

    sent = []  # (envelope recipients, From header)

    def deliver(_cfg, _from, recipients, message, **_kwargs):
        sent.append((list(recipients), re.search(r"^From: (.*)$", message, re.M).group(1)))

    class Smtp:
        def send_message(self, message, from_addr, to_addrs):
            sent.append((list(to_addrs), str(message["From"])))

        def quit(self):
            pass

    monkeypatch.setattr(er, "_send_smtp_message", deliver)
    monkeypatch.setattr(ep, "_send_smtp_message", deliver)
    monkeypatch.setattr(es, "_smtp_connect", lambda *a, **k: Smtp())
    yield SimpleNamespace(server=server, account=account, sent=sent, database=database, monkeypatch=monkeypatch)
    finish_refreshes()
    server.close()


@pytest.fixture
def web(world):
    return Web(world)


@pytest.fixture
def agent(world):
    return Agent(world)


@pytest.fixture(params=["web", "agent"])
def client(request, web, agent):
    return {"web": web, "agent": agent}[request.param]


@pytest.fixture
def inbox(world, web):
    """Three unread messages that the web app has already listed, so the
    header index holds them."""
    uids = [world.server.add_message("INBOX", simple_message(name, message_id=f"<{name}@x>"))
            for name in ("one", "two", "three")]
    assert web.list() == {"one", "two", "three"}
    return uids


# ── Changes, then lists ──


def test_a_deleted_message_leaves_the_list(client, world, inbox):
    assert client.delete(inbox[1])
    assert client.list() == {"one", "three"}
    assert len(world.server.uids("Trash")) == 1


def test_a_permanently_deleted_message_leaves_the_list(client, world, inbox):
    assert client.delete(inbox[1], permanent=True)
    assert client.list() == {"one", "three"}
    assert world.server.uids("Trash") == []


def test_an_archived_message_leaves_the_list(client, inbox):
    assert client.archive(inbox[0])
    assert client.list() == {"two", "three"}


def test_bulk_deleted_messages_leave_the_list(client, inbox):
    assert client.bulk_delete(inbox[:2])
    assert client.list() == {"three"}


def test_reading_a_message_updates_the_unread_list(client, inbox):
    assert client.mark_read(inbox[0])
    assert client.list(unread=True) == {"two", "three"}
    assert client.mark_unread(inbox[0])
    assert client.list(unread=True) == {"one", "two", "three"}


def test_a_failed_delete_keeps_the_message_listed(client, world, inbox):
    world.server.refuse = {"UID MOVE": "NO denied", "UID COPY": "NO denied"}
    assert not client.delete(inbox[0])
    assert client.list() == {"one", "two", "three"}


def test_a_deleted_message_is_not_found_by_search(client, inbox):
    assert client.search("two") == {"two"}
    assert client.delete(inbox[1])
    assert client.search("two") == set()


def test_naming_the_account_makes_no_difference(world, web, inbox):
    named = Agent(world, account="Work")
    assert named.delete(inbox[1])
    assert named.mark_read(inbox[0])
    assert Agent(world).list() == {"one", "three"}
    assert named.list(unread=True) == {"three"}


def test_agent_bulk_flags_update_the_unread_list(agent, inbox):
    assert agent.tool("bulk_email", action="mark_read", uids=[str(u) for u in inbox[:2]]).startswith("Done")
    assert agent.list(unread=True) == {"three"}
    assert agent.tool("bulk_email", action="delete", permanent=True, uids=[str(inbox[0])]).startswith("Done")
    assert agent.list() == {"two", "three"}


def test_new_mail_is_listed(client, world, inbox):
    world.server.add_message("INBOX", simple_message("fresh", message_id="<fresh@x>"))
    # The web app reuses a list for 45 seconds unless asked to refresh it.
    listed = client.list(refresh=1) if isinstance(client, Web) else client.list()
    assert listed == {"one", "two", "three", "fresh"}


def test_search_finds_mail_the_index_lacks(client, world, inbox):
    world.server.add_message("INBOX", simple_message("two again", message_id="<again@x>"))
    assert client.search("two") == {"two", "two again"}


@pytest.fixture(params=["one", "many"])
def delete(request, client, inbox):
    """Delete the first message, or the first two in one request."""
    if request.param == "one":
        return inbox[:1], lambda: client.delete(inbox[0])
    return inbox[:2], lambda: client.bulk_delete(inbox[:2])


def test_delete_without_a_trash_folder_creates_one(client, world, delete):
    """#106"""
    uids, run = delete
    del world.server.folders["Trash"]
    assert run()
    assert len(world.server.uids("Trash")) == len(uids)
    assert not set(uids) & set(world.server.uids("INBOX"))


def test_delete_checks_that_the_server_moved_the_messages(client, world, delete):
    """#108"""
    uids, run = delete
    world.server.refuse = {"UID MOVE": "OK done"}  # answers OK and moves nothing
    assert run()
    assert not set(uids) & set(world.server.uids("INBOX"))
    assert len(world.server.uids("Trash")) == len(uids)


def test_a_delete_that_only_seems_to_work_is_reported(client, world, delete):
    """#108: neither way moves anything, though the server says it did."""
    world.server.refuse = {"UID MOVE": "OK done", "UID EXPUNGE": "OK done"}
    assert not delete[1]()
    assert client.list() == {"one", "two", "three"}


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
def test_a_delete_cut_off_partway_is_not_reported_as_done(client, world, delete, after):
    def cut_off(_args):
        world.server.drop_at, world.server.drop_after = len(world.server.commands) + 1, after

    world.server.refuse = {"LIST": cut_off}  # The next command moves the messages.
    assert not delete[1]()
    assert len([c for c in world.server.commands if c.startswith(b"UID MOVE")]) == 1
    world.server.refuse = {}
    # The web app first shows the saved rows, and what the server says after.
    listed = client.list(refresh=1) if isinstance(client, Web) else client.list()
    assert listed == ({"one", "two", "three"} if not after else
                             {"two", "three"} if len(delete[0]) == 1 else {"three"})


def _said(client):
    """The whole answer to a list and to a search, as each side gets it."""
    if isinstance(client, Agent):
        return client.tool("list_emails"), client.tool("search_emails", query="two")
    listed = list_folder(mail_routes(), refresh=1)
    found = client.call("search_emails", q="two", folder="INBOX", limit=50, account_id="acct",
                        local_only=False, scope="folder")
    return listed, found


def test_an_unreachable_server_gives_saved_mail_that_is_labeled(client, world, inbox):
    world.account["imap_port"] = 1  # nothing listens there
    connections.drop()
    listed, found = _said(client)
    if isinstance(client, Agent):
        assert client._subjects(listed) == {"one", "two", "three"} and client._subjects(found) == {"two"}
        for answer in (listed, found):
            assert "[SAVED EMAIL: Work (alice@example.com) could not be reached" in answer
            assert "last checked less than a minute ago" in answer
        return
    assert {e["subject"] for e in listed["emails"]} == {"one", "two", "three"}
    assert [e["subject"] for e in found["emails"]] == ["two"]
    for answer in (listed, found):
        assert "error" not in answer
        assert "could not be reached" in answer["sync"]["warning"]
        assert answer["sync"]["source"] == "index" and answer["sync"]["updated_at"]


def test_an_unreachable_server_without_saved_mail_is_an_error(client, world):
    world.account["imap_port"] = 1
    connections.drop()
    listed, found = _said(client)
    if isinstance(client, Agent):
        assert "[EMAIL ACCOUNT ERRORS" in listed or listed.startswith("Error:")
        assert found.startswith("Error: Search failed")
    else:
        assert listed["error"] and found["error"]


def _name_folder(monkeypatch, role, name, where):
    """Name the Trash or Archive folder in the settings or the environment."""
    if where == "environment":
        monkeypatch.setenv(f"{role.upper()}_FOLDER", name)
        return
    from src import settings

    saved = settings.get_setting
    monkeypatch.setattr(settings, "get_setting",
                        lambda key, *rest: name if key == f"{role}_folder" else saved(key, *rest))


@pytest.mark.parametrize("where", ["environment", "settings"])
def test_delete_uses_the_configured_trash_folder(client, world, inbox, monkeypatch, where):
    world.server.add_folder("Discarded")
    _name_folder(monkeypatch, "trash", "Discarded", where)
    assert client.delete(inbox[0])
    assert client.bulk_delete(inbox[1:2])
    assert len(world.server.uids("Discarded")) == 2
    assert world.server.uids("Trash") == []


@pytest.mark.parametrize("where", ["environment", "settings"])
def test_archive_uses_the_configured_archive_folder(client, world, inbox, monkeypatch, where):
    world.server.add_folder("Kept")
    _name_folder(monkeypatch, "archive", "Kept", where)
    assert client.archive(inbox[0])
    assert len(world.server.uids("Kept")) == 1
    assert world.server.uids("Archive") == []


def test_the_web_app_creates_a_missing_trash_folder_under_its_configured_name(web, world, inbox, monkeypatch):
    del world.server.folders["Trash"]
    monkeypatch.setenv("TRASH_FOLDER", "Discarded")
    assert web.delete(inbox[0])
    assert len(world.server.uids("Discarded")) == 1


def test_the_web_app_sees_an_agent_delete(web, agent, inbox):
    assert agent.delete(inbox[1])
    assert web.list() == {"one", "three"}


def test_each_side_sees_the_others_changes_at_once(web, agent, inbox):
    """Both keep recent lists, and a change on either side ends them on both."""
    for change, list_again in ((agent, web), (web, agent)):
        assert list_again.list(unread=True) >= {"one", "two"}
        assert change.mark_read(inbox[0])
        assert "one" not in list_again.list(unread=True)
        assert change.mark_unread(inbox[0])
        assert "one" in list_again.list(unread=True)
    assert agent.bulk_delete(inbox[:2])
    assert web.list() == {"three"}


# ── Reading, attachments and contacts ──


def _with_files(*files, text="see attached"):
    message = EmailMessage()
    message["From"], message["Subject"], message["Message-ID"] = "Bob <bob@x.example>", "files", "<files@x>"
    message.set_content(text)
    for name, content in files:
        message.add_attachment(content, maintype="application", subtype="octet-stream", filename=name)
    return message.as_bytes()


def test_a_message_is_read_and_stays_unread(client, world, inbox):
    text, error = client.read(inbox[0])
    assert "Body text" in text and not error
    assert "\\Seen" not in world.server.flags("INBOX", inbox[0])


def test_a_message_that_is_gone_is_an_error(client, inbox):
    assert client.read(999)[1]


@pytest.mark.parametrize("uid", ["1:*", "*", "1,2", "abc"])
def test_only_a_uid_names_a_message(client, world, inbox, uid):
    assert client.read(uid)[1]
    assert not any(command.startswith(b"UID FETCH " + uid.encode()) for command in world.server.commands)


def test_two_files_of_one_name_are_both_saved(client, world):
    uid = world.server.add_message("INBOX", _with_files(("report.pdf", b"first"), ("report.pdf", b"second")))
    saved = [client.attachment(uid, number) for number in (0, 1)]
    assert [path.read_bytes() for path in saved] == [b"first", b"second"]
    assert client.attachment(uid, 2) is None


def test_both_sides_save_an_attachment_as_the_same_file(web, agent, world):
    uid = world.server.add_message("INBOX", _with_files(("../../report.pdf", b"content")))
    assert web.attachment(uid, 0) == agent.attachment(uid, 0)


@pytest.fixture
def gmail(world):
    """The folders as Gmail names them, none of which is called "Sent"."""
    for name in ("Sent", "Archive", "Trash"):
        del world.server.folders[name]
    for name, flag in (("All Mail", "All"), ("Drafts", "Drafts"), ("Sent Mail", "Sent"), ("Bin", "Trash")):
        world.server.add_folder(f"[Gmail]/{name}", flags=("\\" + flag,))
    return world.server


@pytest.mark.parametrize("query", ["smith", "John Smith", "smith, john", "corp.example"])
def test_a_contact_whose_name_has_a_comma_is_found_in_gmails_sent_folder(client, gmail, query):
    gmail.add_message("[Gmail]/Sent Mail", simple_message("hi", to=COMMA_NAME + ", bob@x.example"))
    assert client.contacts(query) == {("Smith, John", "john@corp.example")}


def test_an_encoded_name_with_a_comma_is_one_contact(client, gmail):
    gmail.add_message("INBOX", simple_message("hi", sender="=?utf-8?q?M=C3=BCller=2C_J=C3=B6rg?= <jorg@x.example>"))
    assert client.contacts("müller") == {("Müller, Jörg", "jorg@x.example")}


def test_no_contact_is_made_up(client, gmail):
    gmail.add_message("[Gmail]/Sent Mail", simple_message("smith in the subject", to="bob@x.example"))
    assert client.contacts("smith") == set()


def test_the_agent_is_told_when_the_email_history_was_not_searched(world):
    world.account["imap_port"] = 1
    connections.drop()
    answer = asyncio.run(do_resolve_contact(json.dumps({"name": "smith"}), owner=OWNER))
    assert "could not be searched" in answer["output"]


# ── Sending ──


def _scheduled(web, **fields):
    result = web.call("schedule_email", {
        "send_at": "2999-01-01T00:00:00", "subject": "s", "body": "b", "account_id": "acct", **fields})
    assert result["success"]
    _make_due(web.world)
    return ep._scheduled_poll_once()


def _approved(web, agent, **fields):
    web.world.monkeypatch.setattr(es, "_read_agent_email_confirm_setting", lambda: True)
    assert "staged for approval" in agent.tool("send_email", subject="s", body="b", **fields)
    [draft] = web.call("list_pending_agent_drafts")["pending"]
    assert web.call("approve_agent_draft", draft["id"])["success"]
    return ep._scheduled_poll_once()


def _make_due(world):
    import sqlite3

    with sqlite3.connect(world.database) as conn:
        conn.execute("UPDATE scheduled_emails SET send_at='2020-01-01T00:00:00'")
    conn.close()


@pytest.fixture(params=["web", "agent", "scheduled", "approved draft"])
def send(request, web, agent):
    """Each way to send a message, returning whether it was delivered."""
    return {
        "web": web.send,
        "agent": agent.send,
        "scheduled": lambda **f: not _scheduled(web, **f)["failed"],
        "approved draft": lambda **f: not _approved(web, agent, **f)["failed"],
    }[request.param]


def test_a_name_with_a_comma_is_one_recipient(send, world):
    assert send(to=COMMA_NAME, cc='"Doe, Jane" <jane@corp.example>, bob@x.example', bcc='"Roe, R" <r@x.example>')
    assert [r for r, _from in world.sent] == [
        ["john@corp.example", "jane@corp.example", "bob@x.example", "r@x.example"]]


def test_a_trailing_comma_is_ignored(send, world):
    assert send(to="bob@x.example, ")
    assert [r for r, _from in world.sent] == [["bob@x.example"]]


def test_an_unreadable_recipient_is_an_error_not_a_partial_send(web, agent, world):
    fields = {"to": "bob@x.example", "cc": "ann@x.example; joe@x.example"}
    assert "No valid email address" in agent.tool("send_email", subject="s", body="b", **fields)
    [failure] = _scheduled(web, **fields)["failed"]
    assert "No valid email address" in failure["error"]
    assert world.sent == []


@pytest.mark.parametrize("send", [
    "web",
    *(pytest.param(name, marks=pytest.mark.xfail(strict=True, raises=AssertionError, reason="#104: display name not used"))
      for name in ("agent", "scheduled", "approved draft")),
], indirect=True)
def test_the_sender_display_name_is_used(send, world):
    assert send(to="bob@x.example")
    assert [sender for _r, sender in world.sent] == ["Alice Example <alice@example.com>"]
