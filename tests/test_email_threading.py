"""Conversation threading over the local email header index.

Messages are linked by Message-ID through References / In-Reply-To
(notmuch-style reference union with ghost rows), per owner and account,
across folders.
"""
import asyncio
import sqlite3

import pytest

from routes.email import email_helpers
from routes.email import email_routes as er


@pytest.fixture
def scheduled_db(monkeypatch, tmp_path):
    database = tmp_path / "email.db"
    monkeypatch.setattr(email_helpers, "SCHEDULED_DB", database)
    monkeypatch.setattr(er, "SCHEDULED_DB", database)
    email_helpers._init_scheduled_db()
    return database


def _msg(uid, mid, *, subject="Plan", irt="", refs="", date=1_000_000.0):
    return {
        "uid": str(uid), "message_id": mid, "subject": subject,
        "in_reply_to": irt, "references": refs, "date_epoch": date,
        "from_address": "a@example.com",
    }


def _index(folder, *messages, owner="alice", account_id="acct"):
    er._email_index_upsert(owner, account_id, folder, list(messages))


def _threads(folder, owner="alice", account_id="acct"):
    emails, _total, _at = er._email_index_list(owner, account_id, folder, "all", 50, 0)
    return {e["message_id"]: (e["thread_id"], e["thread_size"]) for e in emails}


def _thread_endpoint(**kwargs):
    router = er.setup_email_routes()
    endpoint = next(r.endpoint for r in router.routes if getattr(r, "name", "") == "get_email_thread")
    params = {"message_id": None, "thread_id": None, "account_id": "acct", "limit": 200, "owner": "alice"}
    params.update(kwargs)
    return endpoint(**params)


def test_reply_in_sent_joins_inbox_thread_and_endpoint_lists_both_folders(scheduled_db, monkeypatch):
    monkeypatch.setattr(er, "_assert_owns_account", lambda *a, **k: None)
    _index("INBOX", _msg(1, "<a@x>", date=100))
    _index("Sent", _msg(7, "<b@x>", subject="Re: Plan", irt="<a@x>", refs="<a@x>", date=200))
    _index("INBOX", _msg(2, "<c@x>", subject="Re: Plan", irt="<b@x>", refs="<a@x> <b@x>", date=300))
    _index("INBOX", _msg(3, "<other@x>", subject="Unrelated", date=150))

    inbox = _threads("INBOX")
    sent = _threads("Sent")
    assert inbox["<a@x>"][0] == inbox["<c@x>"][0] == sent["<b@x>"][0]
    assert inbox["<a@x>"][1] == 3
    assert inbox["<other@x>"] != inbox["<a@x>"] and inbox["<other@x>"][1] == 1

    by_mid = _thread_endpoint(message_id="<c@x>")
    assert [(e["folder"], e["uid"]) for e in by_mid["emails"]] == [("INBOX", "1"), ("Sent", "7"), ("INBOX", "2")]
    assert by_mid["emails"][1]["in_reply_to"] == "<a@x>"
    by_tid = _thread_endpoint(thread_id=inbox["<a@x>"][0])
    assert by_tid["emails"] == by_mid["emails"]


def test_missing_parent_becomes_ghost_that_siblings_and_parent_join(scheduled_db):
    _index("INBOX", _msg(2, "<b@x>", irt="<a@x>", date=200))
    _index("INBOX", _msg(3, "<c@x>", refs="<a@x>", date=300))
    before = _threads("INBOX")
    assert before["<b@x>"][0] == before["<c@x>"][0]
    assert before["<b@x>"][1] == 2  # the ghost parent is not counted

    _index("Archive", _msg(1, "<a@x>", date=100))
    after = _threads("INBOX")
    assert after["<b@x>"] == (before["<b@x>"][0], 3)
    assert _threads("Archive")["<a@x>"][0] == before["<b@x>"][0]


def test_message_bridging_two_threads_merges_them_in_any_order(scheduled_db):
    def run(order, account_id):
        msgs = {
            "a": _msg(1, "<a@x>", date=100),
            "b": _msg(2, "<b@x>", date=110),
            "c": _msg(3, "<c@x>", refs="<a@x> <b@x>", date=120),
        }
        for key in order:
            _index("INBOX", msgs[key], account_id=account_id)
        groups = _threads("INBOX", account_id=account_id)
        return len({tid for tid, _size in groups.values()}), {size for _tid, size in groups.values()}

    assert run("abc", "one") == (1, {3})
    assert run("cba", "two") == (1, {3})


def test_reference_loop_and_self_reference_terminate_in_one_thread(scheduled_db):
    _index("INBOX",
           _msg(1, "<a@x>", refs="<b@x> <a@x>", date=100),
           _msg(2, "<b@x>", irt="<a@x>", refs="<a@x> <b@x>", date=200))
    _index("INBOX", _msg(1, "<a@x>", refs="<b@x> <a@x>", date=100))  # re-index is a no-op
    groups = _threads("INBOX")
    assert groups["<a@x>"] == groups["<b@x>"]
    assert groups["<a@x>"][1] == 2


def test_threads_are_scoped_per_owner_and_account(scheduled_db):
    _index("INBOX", _msg(1, "<a@x>"), owner="alice")
    _index("INBOX", _msg(2, "<b@x>", irt="<a@x>"), owner="bob")
    _index("INBOX", _msg(3, "<c@x>", irt="<a@x>"), owner="alice", account_id="other")
    assert _threads("INBOX", owner="alice")["<a@x>"][1] == 1
    assert _threads("INBOX", owner="bob")["<b@x>"][1] == 1
    assert _threads("INBOX", account_id="other")["<c@x>"][1] == 1


def test_subject_fallback_is_off_by_default(scheduled_db):
    _index("INBOX", _msg(1, "<a@x>", subject="Budget", date=100))
    _index("INBOX", _msg(2, "<b@x>", subject="Re: Budget", date=200))
    groups = _threads("INBOX")
    assert groups["<a@x>"][0] != groups["<b@x>"][0]


def test_subject_fallback_needs_prefix_window_and_no_references(scheduled_db, monkeypatch):
    import src.settings as settings

    real = settings.get_setting
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: (
        30 if key == "email_thread_subject_window_days" else real(key, default)))
    day = 86400.0
    _index("INBOX", _msg(1, "<a@x>", subject="Budget", date=day))
    _index("INBOX", _msg(2, "<b@x>", subject="RE: Fwd:  budget", date=3 * day))  # joins
    _index("INBOX", _msg(3, "<c@x>", subject="Re: Budget", date=90 * day))  # outside window
    _index("INBOX", _msg(4, "<d@x>", subject="Invoice", date=day))
    _index("INBOX", _msg(5, "<e@x>", subject="Invoice", date=2 * day))  # no prefix on either side
    _index("INBOX", _msg(6, "<f@x>", subject="Re: Budget", refs="<zzz@x>", date=4 * day))  # has refs
    g = _threads("INBOX")
    assert g["<a@x>"][0] == g["<b@x>"][0]
    assert g["<c@x>"][0] != g["<a@x>"][0]
    assert g["<d@x>"][0] != g["<e@x>"][0]
    assert g["<f@x>"][0] != g["<a@x>"][0]


def test_uidvalidity_change_keeps_links_and_reindexed_messages_rejoin(scheduled_db):
    _index("INBOX", _msg(1, "<a@x>", date=100))
    _index("Sent", _msg(5, "<b@x>", irt="<a@x>", date=200))
    tid = _threads("Sent")["<b@x>"][0]
    email_helpers.email_folder_uidvalidity_changed("alice", er._account_cache_key("acct", "alice"), "INBOX", "1")
    email_helpers.email_folder_uidvalidity_changed("alice", er._account_cache_key("acct", "alice"), "INBOX", "2")
    assert _threads("Sent")["<b@x>"] == (tid, 1)  # the INBOX row is gone
    _index("INBOX", _msg(40, "<a@x>", date=100))
    assert _threads("INBOX")["<a@x>"] == (tid, 2)


def test_owner_rename_moves_thread_links(scheduled_db):
    assert "email_thread_ref" in email_helpers.OWNER_SCOPED_SCHEDULED_TABLES
    _index("INBOX", _msg(1, "<a@x>"), owner="alice")
    email_helpers.rename_scheduled_email_owner("alice", "carol", db_path=scheduled_db)
    conn = sqlite3.connect(scheduled_db)
    try:
        owners = {r[0] for r in conn.execute("SELECT owner FROM email_thread_ref")}
    finally:
        conn.close()
    assert owners == {"carol"}


def test_rows_indexed_before_threading_are_refetched_once(scheduled_db):
    conn = sqlite3.connect(scheduled_db)
    try:
        conn.execute(
            "INSERT INTO email_message_index (owner, account_key, folder, uid, message_id, subject, updated_at) "
            "VALUES ('alice', 'acct', 'INBOX', '9', '<old@x>', 'Old', 'now'), "
            "('alice', 'acct', 'INBOX', '10', '', 'No id', 'now')"
        )
        conn.commit()
    finally:
        conn.close()
    assert set(er._email_index_rows("alice", "acct", "INBOX", ["9", "10"])) == {"10"}
    _index("INBOX", _msg(9, "<old@x>"))
    assert set(er._email_index_rows("alice", "acct", "INBOX", ["9", "10"])) == {"9", "10"}


class FakeMailbox:
    def __init__(self, headers):
        self.headers = headers  # uid -> raw header bytes
        self.untagged_responses = {}

    def select(self, folder, readonly=False):
        self.untagged_responses = {"EXISTS": [str(len(self.headers)).encode()], "UIDVALIDITY": [b"1"]}
        return "OK", [str(len(self.headers)).encode()]

    def uid(self, command, *args):
        if command == "SEARCH":
            return "OK", [" ".join(self.headers).encode()]
        if command == "FETCH":
            uid_set = args[0].decode() if isinstance(args[0], bytes) else str(args[0])
            out = []
            for seq, uid in enumerate(uid_set.split(","), start=1):
                header = self.headers[uid]
                out.append((f"{seq} (UID {uid} FLAGS () RFC822.SIZE 100 RFC822.HEADER {{{len(header)}}}".encode(), header))
                out.append(b")")
            return "OK", out
        raise AssertionError(command)

    def noop(self):
        return "OK", []

    def logout(self):
        pass


def test_imap_list_response_carries_thread_fields_not_raw_references(scheduled_db, monkeypatch):
    _index("Sent", _msg(5, "<a@x>", date=100))
    parent_thread = _threads("Sent")["<a@x>"][0]
    mailbox = FakeMailbox({
        "1": b"Subject: Re: Plan\r\nMessage-ID: <b@x>\r\nIn-Reply-To: <a@x>\r\nReferences: <a@x>\r\n\r\n",
    })
    monkeypatch.setattr(er, "_start_poller", lambda: None)
    monkeypatch.setattr(er, "_imap_connect", lambda *a, **k: mailbox)
    monkeypatch.setattr(er, "_email_index_list", lambda *a, **k: ([], 0, None))
    router = er.setup_email_routes()
    endpoint = next(r.endpoint for r in router.routes if getattr(r, "name", "") == "list_emails")
    result = asyncio.run(endpoint(
        folder="INBOX", limit=50, offset=0, filter="all", from_addr=None,
        account_id="acct", has_attachments=0, date_from=None, date_to=None,
        cached_only=0, cache_bust=None, refresh=0, owner="alice",
    ))
    [row] = result["emails"]
    assert row["thread_size"] == 2
    assert row["thread_id"] == parent_thread
    assert "references" not in row and "in_reply_to" not in row


class FakeContextImap:
    """Serves full messages by folder + UID; sender search finds nothing."""

    def __init__(self, messages):
        self.messages = messages  # (folder, uid) -> raw bytes
        self.folder = None
        self.fetched = []

    def select(self, folder, readonly=False):
        self.folder = folder.strip('"')
        return "OK", [b"1"]

    def uid(self, command, uid, query):
        assert command == "FETCH"
        self.fetched.append((self.folder, uid))
        raw = self.messages.get((self.folder, uid))
        return ("OK", [(b"1 (UID " + uid.encode() + b" BODY[] {1}", raw), b")"]) if raw else ("OK", [None])

    def search(self, charset, criteria):
        return "OK", [b""]

    def close(self):
        pass

    def logout(self):
        pass


def test_reply_context_reads_thread_members_including_own_sent_reply(monkeypatch):
    sent = b"Subject: Re: Plan\r\nMessage-ID: <b@x>\r\nDate: Mon, 1 Jan 2026 10:00:00 +0000\r\n\r\nI can do Tuesday.\r\n"
    imap = FakeContextImap({("Sent", "7"): sent, ("INBOX", "1"): sent})
    monkeypatch.setattr(email_helpers, "_imap_connect", lambda *a, **k: imap)
    text = email_helpers._fetch_sender_thread_context(
        "", thread_members=[("Sent", "7"), ("INBOX", "1")], owner="alice",
    )
    assert "I can do Tuesday." in text
    assert text.count("I can do Tuesday.") == 1  # same Message-ID in two folders
    assert ("Sent", "7") in imap.fetched


def test_thread_context_members_exclude_the_message_being_answered(scheduled_db):
    _index("INBOX", _msg(1, "<a@x>", date=100))
    _index("Sent", _msg(7, "<b@x>", irt="<a@x>", date=200))
    _index("INBOX", _msg(2, "<c@x>", irt="<b@x>", date=300))
    assert er._email_thread_context_members("alice", "acct", "<c@x>", 3) == [("Sent", "7"), ("INBOX", "1")]
    assert er._email_thread_context_members("alice", "acct", "", 3) == []
