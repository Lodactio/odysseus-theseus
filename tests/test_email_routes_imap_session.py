"""The web mail routes end to end over ImapSession.

Every route here runs against the in-memory IMAP server through the real
connection pool (``_pooled_connect`` → ``_imap_session``), so selection,
UID SEARCH/FETCH/STORE/MOVE and the pool's reuse and health check all go
over a socket.
"""

import asyncio
import io
import zipfile
from email.message import EmailMessage

import pytest

from routes.email import email_helpers
from routes.email import email_routes as er
from tests.helpers.fake_imap_server import FakeImapServer, session_factory, simple_message


@pytest.fixture
def server():
    with FakeImapServer(capabilities=("IMAP4rev1", "MOVE", "UIDPLUS")) as srv:
        for name, flags in (("Archive", ("\\Archive",)), ("Trash", ("\\Trash",)), ("Sent", ("\\Sent",))):
            srv.add_folder(name, flags=flags)
        yield srv


@pytest.fixture
def routes(monkeypatch, tmp_path, server):
    database = tmp_path / "email.db"
    monkeypatch.setattr(email_helpers, "SCHEDULED_DB", database)
    monkeypatch.setattr(er, "SCHEDULED_DB", database)
    monkeypatch.setattr(email_helpers, "ATTACHMENTS_DIR", tmp_path / "attachments")
    email_helpers._init_scheduled_db()
    monkeypatch.setattr(er, "_start_poller", lambda: None)
    monkeypatch.setattr(er, "_imap_session", session_factory(server))
    router = er.setup_email_routes()
    endpoints = {getattr(r, "name", ""): r.endpoint for r in router.routes}

    def call(name, *args, **kwargs):
        result = endpoints[name](*args, **kwargs)
        return asyncio.run(result) if asyncio.iscoroutine(result) else result

    return call


def _list(call, **over):
    kwargs = dict(
        folder="INBOX", limit=50, offset=0, filter="all", from_addr=None,
        account_id="acct", has_attachments=0, date_from=None, date_to=None,
        cached_only=0, cache_bust=None, refresh=0, owner="alice",
    )
    kwargs.update(over)
    return call("list_emails", **kwargs)


def _with_attachments() -> bytes:
    msg = EmailMessage()
    msg["From"] = "Bob <bob@example.com>"
    msg["To"] = "alice@example.com"
    msg["Subject"] = "Invoice"
    msg["Message-ID"] = "<invoice@example.com>"
    msg["Date"] = "Mon, 01 Jun 2026 10:00:00 +0000"
    msg.set_content("See attached")
    msg.add_attachment(b"%PDF first", maintype="application", subtype="pdf", filename="first.pdf")
    msg.add_attachment(b"second text", maintype="text", subtype="plain", filename="second.txt")
    return msg.as_bytes()


def test_list_reads_flags_and_orders_newest_first(routes, server):
    server.add_message("INBOX", simple_message("older", date="Mon, 01 Jun 2026 10:00:00 +0000"), uid=3, flags=("\\Seen",))
    server.add_message("INBOX", simple_message("newer", date="Tue, 02 Jun 2026 10:00:00 +0000"), uid=8, flags=("\\Flagged",))

    result = _list(routes)

    assert [(e["uid"], e["subject"]) for e in result["emails"]] == [("8", "newer"), ("3", "older")]
    by_uid = {e["uid"]: e for e in result["emails"]}
    assert by_uid["3"]["is_read"] is True and by_uid["3"]["is_flagged"] is False
    assert by_uid["8"]["is_read"] is False and by_uid["8"]["is_flagged"] is True
    assert result["total"] == 2
    # Listing never marks anything read.
    assert server.flags("INBOX", 8) == {"\\Flagged"}


def test_list_filters_run_as_uid_searches(routes, server):
    server.add_message("INBOX", simple_message("read"), uid=1, flags=("\\Seen",))
    server.add_message("INBOX", simple_message("unread"), uid=2)

    assert [e["uid"] for e in _list(routes)["emails"]] == ["2", "1"]
    assert [e["uid"] for e in _list(routes, filter="unread")["emails"]] == ["2"]
    assert [e["uid"] for e in _list(routes, filter="favorites")["emails"]] == []
    assert b"UID SEARCH (UNSEEN)" in server.commands


def test_sequential_requests_reuse_one_pooled_login(routes, server):
    server.add_message("INBOX", simple_message("hello"), uid=4)

    for name in ("mark_read", "mark_unread", "mark_read"):
        assert routes(name, "4", folder="INBOX", account_id="acct", owner="alice")["success"] is True

    assert server.connections == 1
    assert len(server.logins) == 1
    assert server.flags("INBOX", 4) == {"\\Seen"}


def test_pool_replaces_a_connection_that_fails_its_health_check(routes, server):
    server.add_message("INBOX", simple_message("hello"), uid=4)
    assert routes("mark_read", "4", folder="INBOX", account_id="acct", owner="alice")["success"] is True

    # The server drops the pooled connection; the next request's NOOP fails
    # and the pool logs in again instead of erroring.
    for sock in list(server._client_socks):
        sock.shutdown(2)
    assert routes("mark_unread", "4", folder="INBOX", account_id="acct", owner="alice")["success"] is True

    assert server.connections == 2
    assert server.flags("INBOX", 4) == set()


def test_missing_folder_is_reported(routes, server):
    result = _list(routes, folder="Nope")
    assert result["error"] == "Folder not found: Nope"
    assert result["emails"] == []


def test_read_marks_seen_by_uid_and_returns_the_body(routes, server):
    server.add_message("INBOX", simple_message("hi", body="Hello Alice"), uid=12)

    result = routes("read_email_by_uid", "12", folder="INBOX", account_id="acct",
                    mark_seen=True, full=False, owner="alice")

    assert result["subject"] == "hi"
    assert "Hello Alice" in result["body"]
    assert server.flags("INBOX", 12) == {"\\Seen"}
    assert any(cmd.startswith(b"UID STORE 12 +FLAGS (\\Seen)") for cmd in server.commands)


def test_read_preview_does_not_mark_seen(routes, server):
    server.add_message("INBOX", simple_message("hi", body="Hello"), uid=12)

    result = routes("read_email_by_uid", "12", folder="INBOX", account_id="acct",
                    mark_seen=False, full=False, owner="alice")

    assert result["subject"] == "hi"
    assert server.flags("INBOX", 12) == set()


def test_flag_mark_unread_archive_and_delete_act_on_the_uid(routes, server):
    server.add_message("INBOX", simple_message("keep"), uid=1)
    server.add_message("INBOX", simple_message("target"), uid=2, flags=("\\Seen",))
    server.add_message("INBOX", simple_message("bin me"), uid=3)

    assert routes("flag_email", "2", folder="INBOX", account_id="acct", on=True, owner="alice")["success"] is True
    assert routes("mark_unread", "2", folder="INBOX", account_id="acct", owner="alice")["success"] is True
    assert server.flags("INBOX", 2) == {"\\Flagged"}
    assert server.flags("INBOX", 1) == set()

    assert routes("archive_email", "2", folder="INBOX", account_id="acct", owner="alice")["success"] is True
    assert routes("delete_email", "3", folder="INBOX", account_id="acct", message_id=None, owner="alice")["success"] is True
    assert server.uids("INBOX") == [1]
    assert len(server.uids("Archive")) == 1 and len(server.uids("Trash")) == 1


def test_actions_on_a_missing_uid_report_not_found_and_touch_nothing(routes, server):
    server.add_message("INBOX", simple_message("only"), uid=1)

    assert routes("mark_read", "99", folder="INBOX", account_id="acct", owner="alice") == {
        "success": False, "error": "Email not found",
    }
    assert routes("archive_email", "99", folder="INBOX", account_id="acct", owner="alice") == {
        "success": False, "error": "Email not found",
    }
    assert server.uids("INBOX") == [1]
    assert server.flags("INBOX", 1) == set()


def test_delete_bulk_moves_each_uid_to_trash(routes, server):
    for uid in (1, 2, 3):
        server.add_message("INBOX", simple_message(f"m{uid}"), uid=uid)

    result = routes("delete_email_bulk", {"uids": ["1", "3", "77"], "account_id": None}, owner="alice")

    assert result["deleted_uids"] == ["1", "3"]
    assert result["failed_uids"] == ["77"]
    assert server.uids("INBOX") == [2]
    assert len(server.uids("Trash")) == 2


def test_permanent_delete_expunges_only_after_flagging(routes, server):
    server.add_message("INBOX", simple_message("gone"), uid=5)
    server.add_message("INBOX", simple_message("stays"), uid=6)

    result = routes("delete_email_permanent", "5", folder="INBOX", account_id="acct", owner="alice")

    assert result == {"success": True}
    assert server.uids("INBOX") == [6]


def test_attachments_list_and_download_use_the_shared_part_indexes(routes, server):
    server.add_message("INBOX", _with_attachments(), uid=21)

    listed = routes("list_attachments", "21", folder="INBOX", account_id="acct", owner="alice")
    names = [(a["index"], a["filename"]) for a in listed["attachments"]]
    assert names == [(0, "first.pdf"), (1, "second.txt")]

    response = routes("download_attachment", "21", 1, folder="INBOX", account_id="acct", owner="alice")
    with open(response.path, "rb") as handle:
        assert handle.read() == b"second text"

    missing = routes("download_attachment", "21", 5, folder="INBOX", account_id="acct", owner="alice")
    assert missing == {"error": "Attachment index 5 not found"}


def test_attachment_zip_for_a_missing_message_keeps_its_500(routes, server):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        routes("download_all_attachments", "404", folder="INBOX", account_id="acct", owner="alice")
    assert caught.value.status_code == 500


def test_bulk_eml_export_fetches_the_original_bytes(routes, server):
    raw = simple_message("export me")
    server.add_message("INBOX", raw, uid=31)
    server.add_message("INBOX", simple_message("other"), uid=32)

    class _Request:
        async def json(self):
            return {"messages": [{"uid": "31"}, {"uid": "32"}]}

    response = routes("download_bulk_messages", _Request(), owner="alice")

    async def _drain():
        return b"".join([chunk async for chunk in response.body_iterator])

    body = asyncio.run(_drain())
    names = zipfile.ZipFile(io.BytesIO(body)).namelist()
    assert len(names) == 2
    assert zipfile.ZipFile(io.BytesIO(body)).read(next(n for n in names if "31" in n)) == raw


def test_search_sends_non_ascii_terms_as_utf8(routes, server):
    server.add_message("INBOX", simple_message("Grüße", sender="Jörg Müller <j@example.de>"), uid=3)
    server.add_message("INBOX", simple_message("Hello", sender="b@example.com"), uid=4)

    result = routes("search_emails", q="Müller", folder="INBOX", limit=50, account_id="acct",
                    local_only=False, scope="folder", owner="alice")

    assert [e["uid"] for e in result["emails"]] == ["3"]
    assert any(b"CHARSET UTF-8" in cmd for cmd in server.commands)


def test_folders_lists_server_names(routes, server):
    result = routes("list_folders", account_id="acct", cached_only=0, owner="alice")

    assert set(result["folders"]) == {"INBOX", "Archive", "Trash", "Sent"}
    assert result["sync"]["status"] == "OK"
