"""Incremental list refresh: the header index is kept in step with the
mailbox from UIDVALIDITY, UIDNEXT, EXISTS and (with CONDSTORE) HIGHESTMODSEQ,
so a refresh of an unchanged folder sends no SEARCH or FETCH, and a changed
one fetches only what changed (src/email_folder_sync.py, port of Roundcube
rcube_imap_cache::synchronize and Mailspring syncFolderChangesViaCondstore).

Every test drives the real list route over the in-memory IMAP server.
"""

import asyncio

import pytest

from routes.email import email_helpers
from routes.email import email_routes as er
from src import email_folder_sync as fs
from tests.helpers.fake_imap_server import FakeImapServer, fetch_uid_sets, session_factory, simple_message

CONDSTORE_CAPS = ("IMAP4rev1", "MOVE", "UIDPLUS", "ENABLE", "CONDSTORE")
PLAIN_CAPS = ("IMAP4rev1", "MOVE", "UIDPLUS")


def _routes(monkeypatch, tmp_path, server):
    database = tmp_path / "email.db"
    monkeypatch.setattr(email_helpers, "SCHEDULED_DB", database)
    monkeypatch.setattr(er, "SCHEDULED_DB", database)
    email_helpers._init_scheduled_db()
    monkeypatch.setattr(er, "_start_poller", lambda: None)
    monkeypatch.setattr("routes.email.email_helpers._imap_session", session_factory(server))
    router = er.setup_email_routes()
    endpoints = {getattr(r, "name", ""): r.endpoint for r in router.routes}

    def call(name, *args, **kwargs):
        result = endpoints[name](*args, **kwargs)
        return asyncio.run(result) if asyncio.iscoroutine(result) else result

    return call


def _list(call, **over):
    # A manual refresh: always reaches IMAP in the foreground (no response
    # cache, no stale-while-revalidate snapshot), as the refresh button does.
    kwargs = dict(
        folder="INBOX", limit=50, offset=0, filter="all", from_addr=None,
        account_id="acct", has_attachments=0, date_from=None, date_to=None,
        cached_only=0, cache_bust="x", refresh=1, owner="alice",
    )
    kwargs.update(over)
    return call("list_emails", **kwargs)


def _mailbox(server, count):
    for n in range(1, count + 1):
        server.add_message(
            "INBOX",
            simple_message(f"m{n}", message_id=f"<m{n}@x>", date=f"Mon, {n:02d} Jun 2026 10:00:00 +0000"),
            uid=n,
        )


def _since(server, mark):
    return server.commands[mark:]


def _searches(cmds):
    return [c for c in cmds if c.upper().startswith(b"UID SEARCH")]


def _fetches(cmds):
    return [c for c in cmds if c.upper().startswith(b"UID FETCH")]


@pytest.fixture
def condstore_server():
    with FakeImapServer(capabilities=CONDSTORE_CAPS) as srv:
        yield srv


@pytest.fixture
def plain_server():
    with FakeImapServer(capabilities=PLAIN_CAPS) as srv:
        yield srv


# ── CONDSTORE servers ────────────────────────────────────────────────────────

def test_unchanged_condstore_folder_is_served_without_search_or_fetch(monkeypatch, tmp_path, condstore_server):
    server = condstore_server
    _mailbox(server, 3)
    call = _routes(monkeypatch, tmp_path, server)
    first = _list(call)
    assert [e["uid"] for e in first["emails"]] == ["3", "2", "1"]
    assert first["sync"]["mode"] == "full"
    assert b"ENABLE CONDSTORE" in server.commands

    mark = len(server.commands)
    again = _list(call)

    assert [e["subject"] for e in again["emails"]] == ["m3", "m2", "m1"]
    assert again["sync"]["mode"] == "unchanged"
    assert _searches(_since(server, mark)) == []
    assert _fetches(_since(server, mark)) == []


def test_flag_change_elsewhere_is_fetched_with_changedsince_only(monkeypatch, tmp_path, condstore_server):
    server = condstore_server
    _mailbox(server, 3)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)
    server.set_flags("INBOX", 2, {"\\Seen", "\\Flagged"})

    mark = len(server.commands)
    result = _list(call)

    by_uid = {e["uid"]: e for e in result["emails"]}
    assert by_uid["2"]["is_read"] is True and by_uid["2"]["is_flagged"] is True
    assert by_uid["1"]["is_read"] is False
    cmds = _since(server, mark)
    assert _searches(cmds) == []
    fetches = _fetches(cmds)
    assert len(fetches) == 1 and b"CHANGEDSINCE" in fetches[0] and b"RFC822.HEADER" not in fetches[0]
    # The durable index (paint-fast path) has the new flags too.
    rows, _, _ = er._email_index_list("alice", "acct", "INBOX", "all", 50, 0)
    assert {r["uid"]: r["is_flagged"] for r in rows} == {"3": False, "2": True, "1": False}


def test_new_mail_fetches_only_the_new_headers(monkeypatch, tmp_path, condstore_server):
    server = condstore_server
    _mailbox(server, 3)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)
    server.add_message("INBOX", simple_message("m4", message_id="<m4@x>", date="Thu, 04 Jun 2026 11:00:00 +0000"), uid=4)

    mark = len(server.commands)
    result = _list(call)

    assert [e["uid"] for e in result["emails"]] == ["4", "3", "2", "1"]
    assert result["total"] == 4
    cmds = _since(server, mark)
    assert _searches(cmds) == [b"UID SEARCH UID 4:*"]
    header_fetches = [c for c in _fetches(cmds) if b"RFC822.HEADER" in c]
    assert header_fetches == [b"UID FETCH 4 (UID FLAGS RFC822.HEADER RFC822.SIZE)"]


def test_expunge_elsewhere_is_dropped_from_list_and_index(monkeypatch, tmp_path, condstore_server):
    server = condstore_server
    _mailbox(server, 3)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)
    server.expunge("INBOX", 2)

    result = _list(call)

    assert [e["uid"] for e in result["emails"]] == ["3", "1"]
    assert result["total"] == 2
    rows, total, _ = er._email_index_list("alice", "acct", "INBOX", "all", 50, 0)
    assert total == 2 and [r["uid"] for r in rows] == ["3", "1"]


def test_expunge_and_new_mail_together_keep_counts_exact(monkeypatch, tmp_path, condstore_server):
    server = condstore_server
    _mailbox(server, 3)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)
    server.expunge("INBOX", 1)
    server.add_message("INBOX", simple_message("m4", message_id="<m4@x>", date="Thu, 04 Jun 2026 11:00:00 +0000"), uid=4)

    result = _list(call)

    assert [e["uid"] for e in result["emails"]] == ["4", "3", "2"]
    assert result["total"] == 3


def test_uidvalidity_change_still_rebuilds_from_scratch(monkeypatch, tmp_path, condstore_server):
    server = condstore_server
    _mailbox(server, 2)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)
    inbox = server.folders["INBOX"]
    inbox.messages.clear()
    inbox.uidvalidity = 2
    server.add_message("INBOX", simple_message("renumbered", message_id="<r@x>"), uid=1)

    result = _list(call)

    assert [(e["uid"], e["subject"]) for e in result["emails"]] == [("1", "renumbered")]
    assert result["sync"]["mode"] == "full"


def test_server_that_reports_modseq_without_enable(monkeypatch, tmp_path):
    caps = ("IMAP4rev1", "CONDSTORE")  # no ENABLE: modseq comes with every SELECT
    with FakeImapServer(capabilities=caps, report_modseq="always") as server:
        _mailbox(server, 2)
        call = _routes(monkeypatch, tmp_path, server)
        _list(call)
        mark = len(server.commands)
        assert _list(call)["sync"]["mode"] == "unchanged"
        assert _fetches(_since(server, mark)) == [] and _searches(_since(server, mark)) == []


def test_filtered_list_picks_up_flag_changes_from_the_sync(monkeypatch, tmp_path, condstore_server):
    server = condstore_server
    _mailbox(server, 2)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)
    server.set_flags("INBOX", 1, {"\\Seen"})

    result = _list(call, filter="unread")

    assert [e["uid"] for e in result["emails"]] == ["2"]
    rows, _, _ = er._email_index_list("alice", "acct", "INBOX", "all", 50, 0)
    assert {r["uid"]: r["is_read"] for r in rows} == {"2": False, "1": True}


def test_local_mark_read_during_sync_is_fenced(monkeypatch, tmp_path, condstore_server):
    """A cache invalidation while a sync runs keeps its deltas and state out
    of the index (the next refresh redoes them)."""
    server = condstore_server
    _mailbox(server, 2)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)
    server.set_flags("INBOX", 1, {"\\Flagged"})

    real = fs.synchronize

    def racing(*args, **kwargs):
        result = real(*args, **kwargs)
        er_invalidate = call("mark_read", "2", folder="INBOX", account_id="acct", owner="alice")
        assert er_invalidate["success"] is True
        return result

    monkeypatch.setattr(fs, "synchronize", racing)
    _list(call)
    monkeypatch.setattr(fs, "synchronize", real)

    state = email_helpers.email_folder_sync_state_get("alice", er._account_cache_key("acct", "alice"), "INBOX")
    assert state.highestmodseq is not None
    assert state.highestmodseq < server.folders["INBOX"].highestmodseq
    # The next refresh catches up on both changes.
    result = _list(call)
    by_uid = {e["uid"]: e for e in result["emails"]}
    assert by_uid["1"]["is_flagged"] is True and by_uid["2"]["is_read"] is True


# ── servers without CONDSTORE ────────────────────────────────────────────────

def test_without_condstore_an_unchanged_folder_skips_the_search(monkeypatch, tmp_path, plain_server):
    server = plain_server
    _mailbox(server, 3)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)

    mark = len(server.commands)
    result = _list(call)

    assert [e["uid"] for e in result["emails"]] == ["3", "2", "1"]
    assert result["sync"]["mode"] == "unchanged"
    assert _searches(_since(server, mark)) == []
    assert b"ENABLE CONDSTORE" not in server.commands


def test_without_condstore_refresh_rereads_flags_not_headers(monkeypatch, tmp_path, plain_server):
    server = plain_server
    _mailbox(server, 3)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)
    server.set_flags("INBOX", 3, {"\\Answered"})

    mark = len(server.commands)
    result = _list(call)

    assert {e["uid"]: e["is_answered"] for e in result["emails"]} == {"3": True, "2": False, "1": False}
    fetches = _fetches(_since(server, mark))
    assert fetches == [b"UID FETCH 1:3 (UID FLAGS)"]


def test_without_condstore_new_mail_searches_only_above_old_uidnext(monkeypatch, tmp_path, plain_server):
    server = plain_server
    _mailbox(server, 2)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)
    server.add_message("INBOX", simple_message("m3", message_id="<m3@x>", date="Wed, 03 Jun 2026 11:00:00 +0000"), uid=3)

    mark = len(server.commands)
    result = _list(call)

    assert [e["uid"] for e in result["emails"]] == ["3", "2", "1"]
    assert _searches(_since(server, mark)) == [b"UID SEARCH UID 3:*"]
    assert fetch_uid_sets(server)[-1] == [3]


# ── paging from the index ────────────────────────────────────────────────────

def test_paging_follows_message_dates_once_the_index_is_complete(monkeypatch, tmp_path, plain_server):
    server = plain_server
    # UID order and date order disagree (mail imported out of order).
    server.add_message("INBOX", simple_message("newest", message_id="<a@x>", date="Fri, 05 Jun 2026 10:00:00 +0000"), uid=1)
    server.add_message("INBOX", simple_message("oldest", message_id="<b@x>", date="Mon, 01 Jun 2026 10:00:00 +0000"), uid=2)
    server.add_message("INBOX", simple_message("middle", message_id="<c@x>", date="Wed, 03 Jun 2026 10:00:00 +0000"), uid=3)
    call = _routes(monkeypatch, tmp_path, server)
    _list(call)  # indexes every message

    first = _list(call, limit=1, offset=0)
    second = _list(call, limit=1, offset=1)
    third = _list(call, limit=1, offset=2)

    assert [p["emails"][0]["subject"] for p in (first, second, third)] == ["newest", "middle", "oldest"]
    assert first["total"] == 3


# ── the algorithm on its own ─────────────────────────────────────────────────

def test_uid_set_round_trip():
    assert fs.encode_uid_set([7, 1, 2, 3, 9, 10]) == "1:3,7,9:10"
    assert fs.decode_uid_set("1:3,7,9:10") == (1, 2, 3, 7, 9, 10)
    assert fs.decode_uid_set("") == ()
    assert fs.decode_uid_set(None) is None
    assert fs.decode_uid_set("3:1") is None
    assert fs.decode_uid_set("x") is None


class _RefusingSession:
    def try_search(self, criteria):
        return None


def test_refused_search_falls_back_to_the_old_path():
    current = fs.FolderState(uidvalidity=1, uidnext=5, exists=4)
    assert fs.synchronize(_RefusingSession(), current, None, condstore=False) is None
    stored = fs.FolderState(uidvalidity=1, uidnext=4, exists=3, uids=(1, 2, 3))
    assert fs.synchronize(_RefusingSession(), current, stored, condstore=False) is None


def test_select_without_uidvalidity_does_not_sync():
    assert fs.synchronize(_RefusingSession(), fs.FolderState(), None, condstore=True) is None
