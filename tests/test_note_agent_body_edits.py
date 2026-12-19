"""manage_notes edits part of a body: append, replace_text, section_edit, and
the heading outline `view` shows for them; plus the bulk notes reorder.

The edits share update's write path, so the tests check what that path
guarantees: share permissions, the note-chat scope, the body revision, a
version snapshot, the Trash and the search index. Same harness as
tests/test_notes_sharing.py (real routes and tool over a disposable database).
"""
import pytest

import routes.note.note_routes as note_routes_impl
from core import note_sections
from core.database import Note, NoteVersion
from core.note_sections import NoteEditError, outline, section_edit
from tests.test_notes_sharing import env  # noqa: F401  (fixture)
from tests.test_note_agent_edit_scope import MINE, _read, _row, _run, _scope, db  # noqa: F401  (fixture)

DOC = (
    "# Garden\n"
    "intro\n"
    "## Shopping\n"
    "- seeds\n"
    "```\n"
    "# not a heading\n"
    "```\n"
    "### Later\n"
    "pots\n"
    "## Jobs\n"
    "dig\n"
)


# --- the text functions -----------------------------------------------------

def test_outline_lists_headings_with_levels_and_lines_and_skips_fenced_code():
    assert outline(DOC) == [
        {"level": 1, "text": "Garden", "line": 1},
        {"level": 2, "text": "Shopping", "line": 3},
        {"level": 3, "text": "Later", "line": 8},
        {"level": 2, "text": "Jobs", "line": 10},
    ]
    assert outline("## Closed ##\n#not a heading\n    # indented code") == [
        {"level": 2, "text": "Closed", "line": 1}]


def test_a_section_runs_to_the_next_heading_of_the_same_or_higher_level():
    replaced = section_edit(DOC, "Shopping", "replace", "- bulbs")
    assert replaced == "# Garden\nintro\n## Shopping\n- bulbs\n\n## Jobs\ndig\n"
    appended = section_edit(DOC, "## Jobs", "append", "weed")
    assert appended.endswith("## Jobs\ndig\nweed\n")
    deleted = section_edit(DOC, "later", "delete")
    assert "### Later\n\n## Jobs" in deleted and "pots" not in deleted


def test_a_heading_inside_a_fence_is_not_a_section():
    with pytest.raises(NoteEditError, match="No heading 'not a heading'"):
        section_edit(DOC, "not a heading", "replace", "x")


def test_several_matching_headings_need_a_level():
    doc = "# Notes\na\n## Notes\nb\n"
    with pytest.raises(NoteEditError, match="2 headings match"):
        section_edit(doc, "Notes", "replace", "x")
    assert section_edit(doc, "Notes", "replace", "x", level=2) == "# Notes\na\n## Notes\nx\n"


def test_replace_text_needs_exactly_one_match_unless_replace_all():
    with pytest.raises(NoteEditError, match="0 matches"):
        note_sections.replace_text("a b a", "c", "d")
    with pytest.raises(NoteEditError, match="matches 2 times"):
        note_sections.replace_text("a b a", "a", "d")
    assert note_sections.replace_text("a b a", "a", "d", replace_all=True) == ("d b d", 2)
    assert note_sections.replace_text("a b a", "b", "c") == ("a c a", 1)


def test_append_starts_a_new_line_and_keeps_crlf():
    assert note_sections.append_text("one", "two") == "one\ntwo"
    assert note_sections.append_text("one\n", "two") == "one\ntwo"
    assert note_sections.append_text("", "two") == "two"
    assert section_edit("# A\r\nx\r\n# B\r\ny\r\n", "A", "replace", "z") == "# A\r\nz\r\n\r\n# B\r\ny\r\n"


# --- through the tool -------------------------------------------------------

def _versions(env, note_id):
    with env.factory() as s:
        return s.query(NoteVersion).filter(NoteVersion.note_id == note_id).count()


def test_append_adds_to_the_body_and_keeps_a_version(env):
    env.seed("n1", owner="alice", content="first line")
    result = env.tool("alice", action="append", id="n1", content="second line")
    assert result["exit_code"] == 0, result
    assert "appended text" in result["response"]
    assert env.row("n1").content == "first line\nsecond line"
    assert result["body_revision"] == env.revision("n1")
    assert _versions(env, "n1") == 1


def test_replace_text_reports_the_match_count_and_saves_nothing_on_ambiguity(env):
    env.seed("n1", owner="alice", content="cat and cat")
    result = env.tool("alice", action="replace_text", id="n1", find="cat", replace="dog")
    assert result["exit_code"] == 1 and "matches 2 times" in result["error"]
    assert env.row("n1").content == "cat and cat"
    assert _versions(env, "n1") == 0
    result = env.tool("alice", action="replace_text", id="n1", find="cat", replace="dog", replace_all=True)
    assert result["exit_code"] == 0 and "replaced 2 matches" in result["response"]
    assert env.row("n1").content == "dog and dog"


def test_section_edit_through_the_tool(env):
    env.seed("n1", owner="alice", content=DOC)
    result = env.tool("alice", action="section_edit", id="n1", heading="Jobs", mode="append", content="weed")
    assert result["exit_code"] == 0, result
    assert env.row("n1").content.endswith("## Jobs\ndig\nweed\n")
    missing = env.tool("alice", action="section_edit", id="n1", heading="Nope", content="x")
    assert missing["exit_code"] == 1 and "No heading 'Nope'" in missing["error"]


def test_view_adds_the_outline_and_keeps_its_fields(env):
    env.seed("n1", owner="alice", content=DOC)
    env.seed("n2", owner="alice", content="no headings")
    viewed = env.tool("alice", action="view", id="n1")
    assert viewed["outline"][1] == {"level": 2, "text": "Shopping", "line": 3}
    assert "line 3: ## Shopping" in viewed["results"]
    assert viewed["body_revision"] == env.revision("n1")
    plain = env.tool("alice", action="view", id="n2")
    assert set(plain) == {"results", "body_revision", "exit_code"}


def test_a_stale_body_revision_is_a_conflict(env):
    env.seed("n1", owner="alice", content="v1")
    stale = env.revision("n1")
    env.tool("alice", action="append", id="n1", content="v2")
    result = env.tool("alice", action="append", id="n1", content="v3", body_revision=stale)
    assert result["exit_code"] == 1 and result.get("conflict") is True
    assert env.row("n1").content == "v1\nv2"


def test_edits_follow_share_permissions_and_the_trash(env):
    env.seed("ro", owner="carol", content="x", shares=[("alice", "view")])
    env.seed("rw", owner="carol", content="x", shares=[("alice", "edit")])
    env.seed("bob1", owner="bob", content="x")
    env.seed("gone", owner="alice", content="x")
    with env.factory() as s:
        from core.database import utcnow_naive
        s.get(Note, "gone").deleted_at = utcnow_naive()
        s.commit()
    assert "view only" in env.tool("alice", action="append", id="ro", content="y")["error"]
    assert env.tool("alice", action="append", id="rw", content="y")["exit_code"] == 0
    assert env.row("rw").content == "x\ny"
    assert "not found" in env.tool("alice", action="append", id="bob1", content="y")["error"]
    assert "not found" in env.tool("alice", action="append", id="gone", content="y")["error"]
    assert env.row("bob1").content == "x" and env.row("gone").content == "x"


def test_an_edit_carries_only_body_fields(env):
    env.seed("n1", owner="alice", title="Keep", content="x")
    result = env.tool("alice", action="append", id="n1", content="y", label="work")
    assert result["exit_code"] == 1 and "with action=update" in result["error"]
    # Empty values models fill in are ignored; the title only finds the note.
    result = env.tool("alice", action="append", title="Keep", content="y", pinned=False, color="")
    assert result["exit_code"] == 0, result
    row = env.row("n1")
    assert (row.title, row.content, row.label) == ("Keep", "x\ny", None)
    assert "needs the exact text" in env.tool("alice", action="replace_text", id="n1", replace="z")["error"]
    assert "needs the section text" in env.tool("alice", action="section_edit", id="n1", heading="H")["error"]


def test_checklist_items_survive_body_edits(env):
    env.seed("c1", owner="alice", note_type="checklist", content="Shop\n- [ ] milk\n- [x] eggs")
    # Prose and new tasks are fine.
    assert env.tool("alice", action="replace_text", id="c1", find="Shop", replace="Weekly shop")["exit_code"] == 0
    assert env.tool("alice", action="append", id="c1", content="- [ ] bread")["exit_code"] == 0
    assert env.row("c1").content == "Weekly shop\n- [ ] milk\n- [x] eggs\n- [ ] bread"
    # Changing, ticking or dropping an existing item is left to toggle_item / checklist_items.
    for find, replace in (("- [ ] milk", "- [x] milk"), ("- [x] eggs\n", ""), ("milk", "oat milk")):
        result = env.tool("alice", action="replace_text", id="c1", find=find, replace=replace)
        assert result["exit_code"] == 1 and "checklist items" in result["error"], (find, result)
    assert env.row("c1").content == "Weekly shop\n- [ ] milk\n- [x] eggs\n- [ ] bread"


def test_the_search_index_follows_an_edit(env):
    env.seed("n1", owner="alice", title="Plants", content="roses")
    env.tool("alice", action="append", id="n1", content="zinnias")
    found = env.tool("alice", action="search", query="zinnias")
    assert "n1" in found.get("results", ""), found


# --- in a chat started from a note ------------------------------------------

def test_a_note_chat_edits_its_own_note_and_needs_a_fresh_read(db):
    scope = _scope(db)
    result = _run({"action": "append", "content": "boots"}, scope)
    assert result["exit_code"] == 1, "unread note"
    _read(db, scope)
    result = _run({"action": "append", "content": "boots"}, scope)
    assert result["exit_code"] == 0 and result["agent_edit"] is True, result
    assert _row(db, MINE).content == "Pack light\n- [ ] book the cabin\nboots"
    other = _run({"action": "replace_text", "id": "othr0002-note-bbbb", "find": "milk", "replace": "oats"}, scope)
    assert other["exit_code"] == 1 and "may change only that note" in other["error"]


# --- bulk reorder -----------------------------------------------------------

async def test_reorder_moves_only_my_live_notes_and_bumps_updated_at(env):
    env.seed("a", owner="alice", sort_order=0)
    env.seed("b", owner="alice", sort_order=1)
    env.seed("c", owner="alice", sort_order=2)
    env.seed("bobs", owner="bob", sort_order=7)
    env.seed("legacy", owner=None, sort_order=7)
    env.seed("trashed", owner="alice", sort_order=7)
    with env.factory() as s:
        from core.database import utcnow_naive
        s.get(Note, "trashed").deleted_at = utcnow_naive()
        s.commit()
    before = {n: env.row(n).updated_at for n in ("a", "b", "c")}
    r = await env.call("POST", "/api/notes/reorder",
                       json={"ids": ["c", "b", "a", "bobs", "legacy", "trashed", 5, "a"]})
    assert r.status_code == 200 and r.json() == {"ok": True, "count": 8}
    # A repeated id takes its last place, as before.
    assert [env.row(n).sort_order for n in ("a", "b", "c")] == [7, 1, 0]
    assert env.row("b").updated_at == before["b"], "a note that did not move keeps its updated_at"
    assert env.row("a").updated_at > before["a"] and env.row("c").updated_at > before["c"]
    assert [env.row(n).sort_order for n in ("bobs", "legacy", "trashed")] == [7, 7, 7]


async def test_reorder_without_configured_auth_includes_ownerless_notes(env):
    env.seed("a", owner="alice", sort_order=5)
    env.seed("legacy", owner=None, sort_order=5)
    env.auth.is_configured = False
    r = await env.call("POST", "/api/notes/reorder", json={"ids": ["legacy", "a"]})
    assert r.status_code == 200
    assert (env.row("legacy").sort_order, env.row("a").sort_order) == (0, 1)


async def test_reorder_caps_the_number_of_ids(env, monkeypatch):
    monkeypatch.setattr(note_routes_impl, "REORDER_MAX_IDS", 2)
    env.seed("a", owner="alice", sort_order=5)
    r = await env.call("POST", "/api/notes/reorder", json={"ids": ["a", "b", "c"]})
    assert r.status_code == 400
    assert env.row("a").sort_order == 5
