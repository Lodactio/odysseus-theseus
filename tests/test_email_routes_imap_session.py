"""The web mail routes end to end over ImapSession.

Every route here runs against the in-memory IMAP server through the real
connection pool (``_pooled_connect`` → ``_imap_session``), so selection,
UID SEARCH/FETCH/STORE/MOVE and the pool's reuse and health check all go
over a socket.
"""

import asyncio
import io
import threading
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
    monkeypatch.setattr("routes.email.email_helpers._imap_session", session_factory(server))
    # The folder list is already read by the mail server.
    monkeypatch.setattr("src.mail.server.accounts.config_for", lambda *a, **k: {})
    monkeypatch.setattr("src.mail.server.connections.open_imap", lambda config: None)
    monkeypatch.setattr("src.mail.server.connections.as_session", session_factory(server))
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
    # These two views are painted from the index and refreshed on a thread.
    for thread in threading.enumerate():
        if thread.name == "email-list-refresh":
            thread.join(timeout=10)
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


# ── Moves to a folder that does not exist (#80) ──────────────────────────────

@pytest.mark.parametrize("dest", ["Cabinet", "Robin", "Undeleted", "Projects/Archive", "Not spam"])
def test_move_to_a_missing_folder_is_refused_and_keeps_the_message(routes, server, dest):
    server.add_folder("Junk", flags=("\\Junk",))
    server.add_message("INBOX", simple_message("keep"), uid=5)

    result = routes("move_email", "5", folder="INBOX", dest=dest, account_id="acct", owner="alice")

    assert result == {"success": False, "error": f"Failed to move to {dest}"}
    assert server.uids("INBOX") == [5]
    assert server.uids("Trash") == server.uids("Archive") == server.uids("Junk") == []


@pytest.mark.parametrize("dest, real, flag", [
    ("Junk", "[Gmail]/Spam", "\\Junk"),
    ("[Gmail]/Bin", "Papierkorb", "\\Trash"),
    ("INBOX.Trash", "Papierkorb", "\\Trash"),
    ("Deleted Items", "Papierkorb", "\\Trash"),
])
def test_move_still_maps_conventional_names_to_the_providers_folder(routes, server, dest, real, flag):
    del server.folders["Trash"]
    server.add_folder(real, flags=(flag,))
    server.add_message("INBOX", simple_message("go"), uid=5)

    assert routes("move_email", "5", folder="INBOX", dest=dest, account_id="acct", owner="alice") == {"success": True}
    assert server.uids("INBOX") == [] and len(server.uids(real)) == 1


# ── Failed fetches and searches (#83) ────────────────────────────────────────

@pytest.mark.parametrize("verb", ["UID FETCH", "UID SEARCH"])
def test_a_refused_list_is_an_error_and_is_not_cached(routes, server, verb):
    server.add_message("INBOX", simple_message("hello"), uid=4)
    server.refuse[verb] = "NO try later"

    failed = _list(routes, filter="unread")
    assert failed["emails"] == [] and "mail server" in failed["error"]

    server.refuse.clear()
    again = _list(routes, filter="unread")
    assert "error" not in again
    assert [e["uid"] for e in again["emails"]] == ["4"]


def test_a_fetch_that_breaks_is_an_error_and_drops_the_connection(routes, server, monkeypatch):
    server.add_message("INBOX", simple_message("hello"), uid=4)
    real_fetch = er._fetch_uids

    def broken(*_args, **_kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(er, "_fetch_uids", broken)
    failed = _list(routes)
    assert failed["emails"] == [] and failed["total"] == 1
    assert failed["error"] == "Could not load messages from the mail server: timed out"

    monkeypatch.setattr(er, "_fetch_uids", real_fetch)
    assert [e["uid"] for e in _list(routes)["emails"]] == ["4"]
    assert server.connections == 2


@pytest.mark.parametrize("verb", ["UID FETCH", "UID SEARCH"])
def test_a_failed_search_is_an_error(routes, server, verb):
    server.add_message("INBOX", simple_message("hello"), uid=4)
    server.refuse[verb] = "NO try later"

    result = routes("search_emails", q="hello", folder="INBOX", limit=50, account_id="acct",
                    local_only=False, scope="folder", owner="alice")

    assert result["emails"] == [] and result["error"]


# ── Sender filter with accents (#85) ─────────────────────────────────────────

@pytest.mark.parametrize("filter_, expected", [
    ("all", ["4", "3"]), ("unread", ["3"]), ("favorites", ["4"]), ("unanswered", ["3"]),
    ("undone", ["4", "3"]), ("reminders", ["3"]), ("pending_30d", ["4", "3"]), ("stale_30d", ["4", "3"]),
])
@pytest.mark.parametrize("sender", ["Jörg", "joerg@example.de"])
def test_sender_filter_combines_with_every_list_filter(routes, server, filter_, expected, sender):
    who = "Jörg <joerg@example.de>"
    day = "Mon, {:02d} Jun 2026 10:00:00 +0000".format
    server.add_message("INBOX", simple_message(
        "a", sender=who, date=day(1), extra_headers="X-Odysseus-Kind: reminder\r\n"), uid=3)
    server.add_message("INBOX", simple_message("b", sender=who, date=day(2)), uid=4, flags=("\\Seen", "\\Flagged"))
    server.add_message("INBOX", simple_message(
        "c", date=day(3), extra_headers="X-Odysseus-Kind: reminder\r\n"), uid=5, flags=("\\Flagged",))

    result = _list(routes, from_addr=sender, filter=filter_)

    assert "error" not in result
    assert [e["uid"] for e in result["emails"]] == expected


def test_sender_filter_applies_to_tagged_mail(routes, server):
    import sqlite3

    server.add_message("INBOX", simple_message("a", sender="Jörg <joerg@example.de>"), uid=3)
    server.add_message("INBOX", simple_message("b"), uid=4)
    with sqlite3.connect(er.SCHEDULED_DB) as db:
        for uid in ("3", "4"):
            db.execute(
                "INSERT INTO email_tags (message_id, uid, folder, owner, account_id, spam_verdict, created_at) "
                "VALUES (?, ?, 'INBOX', 'alice', 'acct', 1, '2026-06-01')", (f"<{uid}@x>", uid))

    assert {e["uid"] for e in _list(routes, filter="tag:spam")["emails"]} == {"3", "4"}
    assert [e["uid"] for e in _list(routes, filter="tag:spam", from_addr="Jörg")["emails"]] == ["3"]


# ── Sending: LAN servers (#84) and the Sent list (#86) ───────────────────────

@pytest.fixture
def send(routes, monkeypatch):
    """Send through /send with a stubbed SMTP connection; returns the
    ``block_private`` each connection was opened with."""
    opened = []

    class _SMTP:
        def __init__(self, host, port, *, block_private, **_kwargs):
            opened.append(block_private)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def login(self, *_args):
            pass

        def sendmail(self, *_args):
            pass

    monkeypatch.setattr("src.email_imap.PolicySMTP", _SMTP)
    monkeypatch.setattr(er, "_assert_owns_account", lambda *_args: None)
    monkeypatch.setattr(er, "_record_sent_recipients", lambda *_args: None)
    monkeypatch.setattr(er, "_get_email_config", lambda account_id=None, owner="": {
        "account_id": "acct", "owner": owner, "from_address": "alice@example.com",
        "smtp_host": "192.168.1.10", "smtp_port": 25, "smtp_security": "none",
        "smtp_user": "alice", "smtp_password": "pw",
    })

    def _send(owner="alice", subject="Fresh"):
        req = er.SendEmailRequest(to="bob@example.com", subject=subject, body="Hi",
                                  account_id="acct", wait_for_delivery=True)
        return routes("send_email", req, None, owner=owner)

    _send.opened = opened
    return _send


def test_send_applies_the_private_address_rule_to_the_signed_in_user(send, monkeypatch):
    import src.tool_security as tool_security

    for name in ("EMAIL_BLOCK_PRIVATE_IPS", "EMAIL_ALLOW_PRIVATE_IPS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tool_security, "owner_is_admin_or_single_user", lambda owner: owner == "admin")

    assert send(owner="admin")["success"] is True
    assert send(owner="bob")["success"] is True  # the stub records, it does not refuse
    assert send.opened == [False, True]


@pytest.mark.parametrize("account_id", ["acct", None])
@pytest.mark.parametrize("cached_only", [0, 1])
def test_sent_list_shows_a_message_just_sent(routes, server, send, account_id, cached_only):
    server.add_message("Sent", simple_message("Earlier"), uid=1)
    assert [e["subject"] for e in _list(routes, folder="Sent", account_id=account_id)["emails"]] == ["Earlier"]

    assert send()["success"] is True

    listed = _list(routes, folder="Sent", account_id=account_id, cached_only=cached_only)
    assert [e["subject"] for e in listed["emails"]] == ["Fresh", "Earlier"]
    assert listed["total"] == 2


def test_first_view_of_sent_after_sending_lists_the_whole_folder(routes, server, send):
    server.add_message("Sent", simple_message("Earlier"), uid=1)

    assert send()["success"] is True

    assert [e["subject"] for e in _list(routes, folder="Sent")["emails"]] == ["Fresh", "Earlier"]


# ── Deleting removes only the chosen message (#79) ───────────────────────────

def _marked_and_target(server, folder="INBOX"):
    """UID 8 was marked deleted by another client; UID 9 is the target."""
    server.add_message(folder, simple_message("marked elsewhere"), uid=8, flags=("\\Deleted",))
    server.add_message(folder, simple_message("target"), uid=9)


def test_permanent_delete_keeps_messages_marked_deleted_elsewhere(routes, server):
    _marked_and_target(server)

    assert routes("delete_email_permanent", "9", folder="INBOX", account_id="acct", owner="alice") == {"success": True}
    assert server.uids("INBOX") == [8]


@pytest.mark.parametrize("capabilities, refuse", [
    (("IMAP4rev1",), {}),
    (("IMAP4rev1", "UIDPLUS"), {"UID EXPUNGE": "NO not allowed"}),
])
def test_permanent_delete_that_cannot_be_selective_changes_nothing(routes, server, capabilities, refuse):
    server.capabilities = capabilities
    server.refuse.update(refuse)
    _marked_and_target(server)

    result = routes("delete_email_permanent", "9", folder="INBOX", account_id="acct", owner="alice")

    assert result["success"] is False and "mail server" in result["error"]
    assert server.uids("INBOX") == [8, 9]
    assert server.flags("INBOX", 9) == set() and server.flags("INBOX", 8) == {"\\Deleted"}


def test_move_without_imap_move_keeps_messages_marked_deleted_elsewhere(routes, server):
    server.capabilities = ("IMAP4rev1", "UIDPLUS")
    _marked_and_target(server)

    assert routes("archive_email", "9", folder="INBOX", account_id="acct", owner="alice")["success"] is True
    assert server.uids("INBOX") == [8] and len(server.uids("Archive")) == 1


def test_move_is_refused_before_copying_without_move_or_uidplus(routes, server):
    server.capabilities = ("IMAP4rev1",)
    _marked_and_target(server)

    assert routes("archive_email", "9", folder="INBOX", account_id="acct", owner="alice")["success"] is False
    assert server.uids("INBOX") == [8, 9] and server.uids("Archive") == []


def test_reminder_cleanup_keeps_messages_marked_deleted_elsewhere(routes, server, monkeypatch):
    monkeypatch.setattr(er, "_get_email_config", lambda *_args, **_kwargs: {})
    _marked_and_target(server)
    server.add_message("INBOX", simple_message("r", extra_headers="X-Odysseus-Kind: reminder\r\n"), uid=10)

    result = routes("delete_odysseus_reminder_emails", account_id=None, permanent=True, owner="alice")

    assert result["success"] is True and result["deleted"] == 1
    assert server.uids("INBOX") == [8, 9]


def test_sending_a_draft_keeps_other_drafts_marked_deleted(routes, server, send):
    server.add_folder("Drafts", flags=("\\Drafts",))
    _marked_and_target(server, "Drafts")
    req = er.SendEmailRequest(to="bob@example.com", subject="s", body="b", account_id="acct",
                              wait_for_delivery=True, draft_uid="9", draft_folder="Drafts")

    assert routes("send_email", req, None, owner="alice")["success"] is True
    assert server.uids("Drafts") == [8]


def test_resaving_a_draft_keeps_other_drafts_marked_deleted(routes, server, send):
    server.add_folder("Drafts", flags=("\\Drafts",))
    _marked_and_target(server, "Drafts")
    req = er.SendEmailRequest(to="bob@example.com", subject="s", body="b", account_id="acct",
                              draft_uid="9", draft_folder="Drafts")

    assert routes("save_draft", req, owner="alice")["success"] is True
    assert server.uids("Drafts") == [8, 10]


@pytest.mark.parametrize("account_id", ["acct", None])
@pytest.mark.parametrize("cached_only", [0, 1])
def test_sent_list_shows_a_scheduled_message_once_delivered(
    routes, server, send, monkeypatch, tmp_path, account_id, cached_only,
):
    import sqlite3

    from routes.email import email_pollers

    monkeypatch.setattr(email_pollers, "SCHEDULED_DB", tmp_path / "email.db")
    monkeypatch.setattr(email_pollers, "_get_email_config", er._get_email_config)
    monkeypatch.setattr(email_pollers, "_imap_session", session_factory(server))
    server.add_message("Sent", simple_message("Earlier"), uid=1)
    assert [e["subject"] for e in _list(routes, folder="Sent", account_id=account_id)["emails"]] == ["Earlier"]
    with sqlite3.connect(tmp_path / "email.db") as db:
        db.execute(
            "INSERT INTO scheduled_emails (id, to_addr, subject, body, send_at, created_at, status, owner, account_id) "
            "VALUES ('s1', 'bob@example.com', 'Later', 'Hi', '2026-01-01T00:00:00', '2026-01-01T00:00:00', "
            "'pending', 'alice', ?)", (account_id,))

    assert email_pollers._scheduled_poll_once()["sent"] == ["s1"]

    listed = _list(routes, folder="Sent", account_id=account_id, cached_only=cached_only)
    assert [e["subject"] for e in listed["emails"]] == ["Later", "Earlier"]
