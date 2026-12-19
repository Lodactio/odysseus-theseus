"""Notes Trash, full-text note search and the list's aggregate ETag.

- Delete moves a note to the Trash (core/note_trash.py): hidden from lists,
  reads, shares, the tool and the reminder owner scan; restored as it was, or
  purged with its shares and versions, by hand or after the retention.
- `manage_notes search` uses the notes FTS5 index (core/note_search.py) with
  bm25 order and snippets, scoped exactly as before, kept in step by triggers,
  with a LIKE prefilter when FTS5 is missing or finds nothing.
- GET /api/notes answers 304 from aggregates before loading any note.
"""
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import text

import routes.note_routes as nr
from core.database import Note, NoteVersion, utcnow_naive
from core import note_trash
from core.note_search import install_notes_fts
from tests.test_notes_sharing import _PEER, _Identity, env  # noqa: F401  (fixture)


def _install_fts(env):
    raw = env.factory.kw["bind"].raw_connection()
    try:
        assert install_notes_fts(raw.driver_connection)
        raw.driver_connection.commit()
    finally:
        raw.close()


async def _list(env, user="alice", etag=None, path="/api/notes"):
    headers = {"x-test-user": user}
    if etag:
        headers["If-None-Match"] = etag
    transport = httpx.ASGITransport(app=_Identity(env.app), client=_PEER)
    async with httpx.AsyncClient(transport=transport, base_url="http://notes.test") as c:
        return await c.get(path, headers=headers)


def _ids(response):
    return [n["id"] for n in response.json()["notes"]]


# ---------------------------------------------------------------------------
# Trash
# ---------------------------------------------------------------------------

async def test_delete_trashes_the_note_and_restore_brings_it_back_shared(env):
    env.seed("n1", content="keep me", shares=[("bob", "edit")])
    env.seed("n2", content="other")
    deleted = await env.call("DELETE", "/api/notes/n1")
    assert deleted.status_code == 200 and deleted.json() == {"ok": True, "trashed": True}
    # Gone from the owner's and the collaborator's list and from every route.
    assert _ids(await _list(env)) == ["n2"]
    assert _ids(await _list(env, user="bob")) == []
    assert (await env.call("GET", "/api/notes/n1")).status_code == 404
    assert (await env.call("POST", "/api/notes/n1/pin")).status_code == 404
    assert (await env.call("POST", "/api/notes/n1/share", json={"users": ["carol"], "permission": "view"})).status_code == 404
    assert (await env.atool("alice", action="view", id="n1"))["exit_code"] == 1
    assert "n1" not in (await env.atool("alice", action="list")).get("results", "")
    # The owner's Trash lists it; nobody else's does.
    trash = (await _list(env, path="/api/notes/trash")).json()
    assert [n["id"] for n in trash["notes"]] == ["n1"] and trash["notes"][0]["deleted_at"]
    assert (await _list(env, user="bob", path="/api/notes/trash")).json()["notes"] == []
    # Only the owner restores; it comes back with its share.
    assert (await env.call("POST", "/api/notes/n1/restore", user="bob")).status_code == 404
    restored = await env.call("POST", "/api/notes/n1/restore")
    assert restored.status_code == 200 and restored.json()["content"] == "keep me"
    assert sorted(_ids(await _list(env))) == ["n1", "n2"]
    assert _ids(await _list(env, user="bob")) == ["n1"]
    # A live note is not in the Trash, so neither restore nor purge reaches it.
    assert (await env.call("DELETE", "/api/notes/n1/purge")).status_code == 404


async def test_purge_removes_the_row_shares_and_versions(env):
    env.seed("n1", content="x", shares=[("bob", "view")])
    with env.factory() as db:
        db.add(NoteVersion(note_id="n1", fields="{}", digest="d", source="user", author="alice"))
        db.commit()
    assert (await env.call("DELETE", "/api/notes/n1")).status_code == 200
    assert (await env.call("DELETE", "/api/notes/n1/purge", user="bob")).status_code == 404
    assert (await env.call("DELETE", "/api/notes/n1/purge")).status_code == 200
    assert env.row("n1") is None and env.grants() == []
    with env.factory() as db:
        assert db.query(NoteVersion).count() == 0


async def test_retention_zero_deletes_at_once(env, monkeypatch):
    monkeypatch.setattr("src.settings.load_settings", lambda *a, **kw: {"note_trash_retention_days": 0})
    env.seed("n1", content="x", shares=[("bob", "view")])
    deleted = await env.call("DELETE", "/api/notes/n1")
    assert deleted.json() == {"ok": True, "trashed": False}
    assert env.row("n1") is None and env.grants() == []
    env.seed("n2", content="y")
    assert "permanently" in (await env.atool("alice", action="delete", id="n2"))["response"]
    assert env.row("n2") is None


def test_purge_expired_honours_the_retention(env):
    now = utcnow_naive()
    env.seed("old", content="a", deleted_at=now - timedelta(days=31))
    env.seed("recent", content="b", deleted_at=now - timedelta(days=1))
    env.seed("live", content="c")
    with env.factory() as db:
        assert note_trash.purge_expired(db, settings={"note_trash_retention_days": 30}) == 1
    assert env.row("old") is None
    assert env.row("recent") is not None and env.row("live") is not None


@pytest.mark.parametrize("raw, expected", [(None, 30), ("x", 30), (-5, 0), (7, 7), (10**9, 36_500)])
def test_retention_setting_is_clamped(raw, expected):
    settings = {} if raw is None else {"note_trash_retention_days": raw}
    assert note_trash.retention_days(settings) == expected


def test_agent_delete_says_trash_and_can_restore(env):
    env.seed("abcd1234-note", title="Groceries", content="milk", shares=[("bob", "edit")])
    result = env.tool("alice", action="delete", id="abcd1234")
    assert result["exit_code"] == 0 and result["trashed"] is True
    assert "Trash" in result["response"] and 'action="restore"' in result["response"]
    assert env.row("abcd1234-note").deleted_at is not None
    # A collaborator can neither see nor restore it.
    assert env.tool("bob", action="restore", id="abcd1234-note")["exit_code"] == 1
    restored = env.tool("alice", action="restore", id="abcd1234")
    assert restored["exit_code"] == 0, restored
    assert env.row("abcd1234-note").deleted_at is None
    assert env.tool("alice", action="view", id="abcd1234-note")["exit_code"] == 0


def test_reminder_owner_scan_skips_trashed_notes(env, monkeypatch):
    from src.task_scheduler import TaskScheduler
    env.seed("due", owner="dana", content="x", due_date="2030-01-01T09:00", deleted_at=utcnow_naive())
    env.seed("live-due", owner="erin", content="y", due_date="2030-01-01T09:00")
    owners = TaskScheduler._known_task_owners(TaskScheduler.__new__(TaskScheduler))
    assert "erin" in owners and "dana" not in owners


# ---------------------------------------------------------------------------
# Full-text search
# ---------------------------------------------------------------------------

def _seed_search_notes(env):
    env.seed("title-hit", title="Grocery run", content="eggs and bread")
    env.seed("body-hit", title="Weekend", content="remember the groceries for sunday")
    env.seed("bob-own", owner="bob", title="Grocery secrets", content="bob only")
    env.seed("shared", owner="bob", title="Shared groceries", content="for alice", shares=[("alice", "view")])
    env.seed("trashed", title="Grocery trash", content="gone", deleted_at=utcnow_naive())
    env.seed("other", title="Taxes", content="file by april")


def _result_ids(result):
    text = result.get("results", "")
    return [line.split("]")[0].removeprefix("- [") for line in text.splitlines() if line.startswith("- [")]


def test_fts_search_ranks_scopes_and_snippets(env):
    _seed_search_notes(env)
    _install_fts(env)
    result = env.tool("alice", action="search", query="groceries")
    ids = _result_ids(result)
    # Stemmed (grocery/groceries), title matches before a body match, other
    # accounts' unshared notes and trashed notes left out, shared notes in.
    assert ids[-1] == "body-hit"
    assert sorted(ids) == ["body-hit", "shared", "title-hit"]
    assert "match: remember the groceries for sunday" in result["results"]


def test_fts_index_follows_every_write(env):
    env.seed("n1", title="Plans", content="buy a kayak")
    _install_fts(env)  # backfills the existing note
    assert _result_ids(env.tool("alice", action="search", query="kayak")) == ["n1"]
    with env.factory() as db:
        db.get(Note, "n1").content = "buy a canoe"
        db.commit()
    assert _result_ids(env.tool("alice", action="search", query="canoe")) == ["n1"]
    # The old word is gone from the index; the LIKE fallback finds nothing either.
    assert env.tool("alice", action="search", query="kayak")["response"] == "No notes found."
    env.seed("n2", title="Kayak club", content="")
    assert _result_ids(env.tool("alice", action="search", query="kayak")) == ["n2"]
    with env.factory() as db:
        db.delete(db.get(Note, "n2"))
        db.commit()
        assert db.execute(text("SELECT COUNT(*) FROM notes_fts WHERE note_id = 'n2'")).scalar() == 0


def test_like_fallback_without_fts_matches_as_before(env):
    _seed_search_notes(env)
    result = env.tool("alice", action="search", query="groceries")
    assert sorted(_result_ids(result)) == ["body-hit", "shared", "title-hit"]
    assert "match:" not in result["results"]
    # A part of a word still matches (the substring rule), and LIKE wildcards
    # in the query are literal.
    assert _result_ids(env.tool("alice", action="search", query="apri")) == ["other"]
    assert env.tool("alice", action="search", query="%")["response"] == "No notes found."


def test_fts_without_hits_falls_back_to_substring(env):
    env.seed("n1", title="Dessert", content="ice cream sundae")
    _install_fts(env)
    assert _result_ids(env.tool("alice", action="search", query="ream")) == ["n1"]


# ---------------------------------------------------------------------------
# List ETag
# ---------------------------------------------------------------------------

async def test_unchanged_list_is_answered_without_loading_notes(env, monkeypatch):
    env.seed("n1", content="hello", shares=[("bob", "view")])
    tag = (await _list(env)).headers["etag"]

    def boom(*a, **kw):
        raise AssertionError("a 304 must not build note payloads")
    monkeypatch.setattr(nr, "_note_to_dict", boom)
    assert (await _list(env, etag=tag)).status_code == 304


async def test_tag_moves_on_trash_restore_share_change_and_new_version(env):
    env.seed("n1", content="hello", shares=[("bob", "view")])
    env.seed("n2", content="world")
    tags = [(await _list(env)).headers["etag"]]
    bob_tag = (await _list(env, user="bob")).headers["etag"]

    async def changed():
        res = await _list(env, etag=tags[-1])
        assert res.status_code == 200
        tags.append(res.headers["etag"])

    await env.call("DELETE", "/api/notes/n2")
    await changed()
    await env.call("POST", "/api/notes/n2/restore")
    await changed()
    # The collaborator's permission changes: both readers see it.
    assert (await env.call("POST", "/api/notes/n1/share", json={"users": ["bob"], "permission": "edit"})).status_code == 200
    await changed()
    assert (await _list(env, user="bob", etag=bob_tag)).status_code == 200
    with env.factory() as db:
        db.add(NoteVersion(note_id="n1", fields="{}", digest="d", source="user", author="alice"))
        db.commit()
    await changed()
    assert len(set(tags)) == len(tags)
    assert (await _list(env, etag=tags[-1])).status_code == 304
