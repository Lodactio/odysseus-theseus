"""The memory store in the main database: src/memory.py."""
import json
import threading

import pytest

from core.database import MemoryItem, MemoryTidyMark, MemoryVersion
from src import settings
from src.information.access import Origin
from src.information.change import HistoryKind
from src.information.ref import ItemRef, ItemState
from src.memory import (
    EVERYONE, MemoriesChanged, MemoryManager, MemoryOwnerUnknown, MemoryStoreUnreadable, memory_version,
)
from tests.helpers.memory_store import install_memory_store


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda name: {})
    return install_memory_store(tmp_path, monkeypatch)


def texts(entries):
    return [entry["text"] for entry in entries]


def rows(env, model):
    with env.factory() as db:
        return db.query(model).count()


# ---- Owners ----

def test_a_memory_belongs_to_the_account_and_not_to_its_name(env):
    entry = env.memories.add("likes tea", owner="Alice")
    with env.factory() as db:
        assert db.get(MemoryItem, entry["id"]).account_id == env.account("alice")

    assert env.manager.rename_user("alice", "alicia", "admin")

    assert texts(env.memories.load("alicia")) == ["likes tea"]
    assert env.memories.load("alicia")[0]["owner"] == "alicia"
    assert env.memories.load("alice") == env.memories.load("bob") == []


def test_a_new_account_with_a_deleted_name_sees_nothing_of_the_old_one(env):
    env.memories.add("allergic to walnuts", owner="alice")
    old = env.account("alice")
    # Without the purge, so that only the ID keeps the two apart.
    assert env.manager.delete_user("alice", "admin")
    assert env.memories.load("alice") == []
    with pytest.raises(MemoryOwnerUnknown, match="deleted"):
        env.memories.add("too late", owner="alice")
    assert env.manager.finish_delete_user("alice")
    assert env.manager.create_user("alice", "another-password-1")

    assert env.account("alice") != old
    assert env.memories.load("alice") == [] and rows(env, MemoryItem) == 1


def test_an_unknown_or_deleted_owner_gets_nothing_and_saves_nothing(env):
    with pytest.raises(MemoryOwnerUnknown):
        env.memories.add("secret", owner="ghost")
    assert env.memories.load("ghost") == [] and rows(env, MemoryItem) == 0


def test_an_account_deleted_during_the_write_keeps_nothing(env, monkeypatch):
    find = env.manager.account_for_id
    monkeypatch.setattr(env.manager, "account_for_id", lambda account_id: None)
    with pytest.raises(MemoryOwnerUnknown):
        env.memories.add("secret", owner="alice")
    monkeypatch.setattr(env.manager, "account_for_id", find)
    assert rows(env, MemoryItem) == 0


def test_without_sign_in_there_is_one_person_who_sees_everything(tmp_path, monkeypatch):
    env = install_memory_store(tmp_path, monkeypatch)
    env.memories.add("alice's", owner="alice")
    env.memories.add("nobody's")
    assert env.memories.load(None) == [] and len(env.memories.load(EVERYONE)) == 2

    monkeypatch.setenv("AUTH_ENABLED", "false")
    assert len(env.memories.load(None)) == 2


def test_memories_without_an_account_are_hidden_until_assigned(env):
    env.memories.add("never had an owner")
    env.memories.add("from a tool", owner="api")
    with env.factory() as db:
        db.add(MemoryItem(id="x", account_id="gone-account", text="left behind", timestamp=1, added_at=1.0))
        db.commit()
    assert env.memories.load("alice") == env.memories.load("admin") == env.memories.load(None) == []
    assert env.memories.unassigned() == [("", 1), ("api", 1), ("gone-account", 1)]

    assert env.memories.assign("api", "alice") == 1
    assert env.memories.assign("gone-account", "alice") == 1
    assert env.memories.claim_ownerless("bob") == 1
    assert texts(env.memories.load("alice")) == ["left behind", "from a tool"]
    assert env.memories.unassigned() == []
    with pytest.raises(ValueError):
        env.memories.assign(env.account("bob"), "alice")
    with pytest.raises(MemoryOwnerUnknown):
        env.memories.assign("api", "ghost")


def test_nobody_can_touch_another_persons_memory(env):
    entry = env.memories.add("likes tea", owner="alice")
    m, i = env.memories, entry["id"]
    assert m.edit(i, owner="bob", text="x") is None and m.delete(i, owner="bob") is None
    assert not m.set_pinned(i, True, owner="bob") and m.get(i, "bob") is None
    m.edit(i, owner="alice", text="likes coffee")
    assert m.bring_back(i, owner="bob", revision=1) is None and m.past("bob") == []
    assert texts(m.load("alice")) == ["likes coffee"]


# ---- Versions and history ----

def test_a_to_b_and_back_is_one_version_and_three_revisions(env):
    ref = lambda: env.memories.check([ItemRef("memory", entry["id"])], "alice")[0]
    entry = env.memories.add("A", owner="alice")
    first = ref()
    env.memories.edit(entry["id"], owner="alice", text="B")
    second = ref()
    env.memories.edit(entry["id"], owner="alice", text="A")
    third = ref()

    assert first.version == third.version != second.version
    assert [first.revision, second.revision, third.revision] == ["1", "2", "3"]
    assert [(e["revision"], e["text"]) for e in env.memories.past("alice")] == [(2, "B"), (1, "A")]


def test_checking_a_reference(env):
    entry = env.memories.add("likes tea", owner="alice")
    seen = ItemRef("memory", entry["id"], memory_version("likes tea", "fact"))
    states = lambda owner: [c.state for c in env.memories.check([seen, ItemRef("memory", "nope"), ItemRef("note", "n")], owner)]

    assert states("alice") == [ItemState.SAME, ItemState.GONE, ItemState.GONE]
    assert states("bob")[0] is ItemState.GONE
    env.memories.set_pinned(entry["id"], True, owner="alice")
    env.memories.increment_uses([entry["id"], entry["id"], "nope"])
    assert states("alice")[0] is ItemState.SAME and env.memories.load("alice")[0]["uses"] == 1
    env.memories.edit(entry["id"], owner="alice", category="preference")
    assert states("alice")[0] is ItemState.CHANGED
    env.engine.dispose()
    broken = MemoryManager(lambda: env.factory(bind=__import__("sqlalchemy").create_engine("sqlite://")))
    assert broken.check([seen], "alice")[0].state is ItemState.UNAVAILABLE


def test_an_edit_claims_nothing_about_the_world_unless_somebody_says_so(env):
    m = env.memories
    entry = m.add("works at Acme", owner="alice")
    m.edit(entry["id"], owner="alice", text="works at ACME")
    assert "true_from" not in m.load("alice")[0]
    m.edit(entry["id"], owner="alice", text="works at Initech", kind=HistoryKind.TRANSITION, since="2025-03")
    assert m.load("alice")[0]["true_from"] == "2025-03"
    m.edit(entry["id"], owner="alice", text="works at Initrode", kind="correction")
    assert m.load("alice")[0]["true_from"] == "2025-03"

    with env.factory() as db:
        kept = [(v.kind, v.text, v.true_from, v.true_until) for v in db.query(MemoryVersion).order_by(MemoryVersion.revision)]
    assert kept == [
        ("revision", "works at Acme", None, None),
        ("transition", "works at ACME", None, "2025-03"),
        ("correction", "works at Initech", "2025-03", None),
    ]


@pytest.mark.parametrize("change", [
    {"text": "x", "since": "2025"}, {"text": " "}, {"text": "x", "kind": "observation"},
    {"text": "x", "kind": "transition", "since": "last week"}, {"text": "x", "kind": "guess"},
])
def test_a_change_that_makes_no_sense_is_refused(env, change):
    entry = env.memories.add("likes tea", owner="alice")
    with pytest.raises(ValueError):
        env.memories.edit(entry["id"], owner="alice", **change)
    assert rows(env, MemoryVersion) == 0


def test_saving_the_same_text_is_no_revision(env):
    entry = env.memories.add("likes tea", owner="alice")
    assert env.memories.edit(entry["id"], owner="alice", text=" likes tea ")["revision"] == 1
    assert env.memories.past("alice") == []


def test_software_by_itself_never_changes_what_a_person_said(env):
    said = env.memories.add("name is Felix", owner="alice")
    guessed = env.memories.add("name is Fel", owner="alice", source="auto")
    change = dict(owner="alice", text="name is Felix Kjellberg", origin=Origin.MODEL, automatic=True)
    assert env.memories.edit(said["id"], **change) is None
    assert env.memories.edit(guessed["id"], **change)["text"] == "name is Felix Kjellberg"
    # Once a person has worded it, it is theirs.
    env.memories.edit(guessed["id"], owner="alice", text="name is Felix K")
    assert env.memories.edit(guessed["id"], **change) is None


def test_a_deleted_memory_leaves_no_text_anywhere(env):
    env.backup.write_text(json.dumps([{"id": "m1", "text": "allergic to walnuts"}, {"id": "m2", "text": "stays"}]))
    env.memories.add_many([{"id": "m1", "text": "allergic to walnuts"}], owner="alice")
    env.memories.edit("m1", owner="alice", text="allergic to all walnuts")

    assert env.memories.delete("m1", owner="alice")["text"] == "allergic to all walnuts"

    assert rows(env, MemoryItem) == rows(env, MemoryVersion) == 0
    assert [e["id"] for e in json.loads(env.backup.read_text())] == ["m2"]
    with env.engine.connect() as conn:
        log = conn.exec_driver_sql("SELECT * FROM information_changes").all()
    assert log[-1][1:3] == ("memory", "m1") and log[-1][4] == "deleted"
    assert "walnuts" not in repr(log)


def test_nothing_is_deleted_when_the_old_file_cannot_be_cleaned(env):
    env.backup.write_text("not json")
    entry = env.memories.add("likes tea", owner="alice")
    with pytest.raises(RuntimeError):
        env.memories.delete(entry["id"], owner="alice")
    assert texts(env.memories.load("alice")) == ["likes tea"]


# ---- Tidying ----

def test_tidying_erases_nothing_and_all_of_it_can_be_brought_back(env):
    m = env.memories
    tea, also, city = (m.add(t, owner="alice") for t in ("likes tea", "tea is liked", "lives in utrecht"))
    m.tidy("alice", m.load("alice"), {city["id"]: ("Lives in Utrecht", "fact")}, {also["id"]: tea["id"]})
    assert texts(m.load("alice")) == ["likes tea", "Lives in Utrecht"]
    past = {e["text"]: e for e in m.past("alice")}
    assert past.keys() == {"tea is liked", "lives in utrecht"} and past["lives in utrecht"]["revision"] == 1

    assert m.bring_back(also["id"], owner="alice")["text"] == "tea is liked"
    assert m.bring_back(city["id"], owner="alice", revision=1)["text"] == "lives in utrecht"
    assert texts(m.load("alice")) == ["likes tea", "tea is liked", "lives in utrecht"]

    # The next tidy does not undo what a person just did.
    m.tidy("alice", m.load("alice"), {city["id"]: ("Lives in Utrecht", "fact")}, {also["id"]: tea["id"]})
    assert texts(m.load("alice")) == ["likes tea", "tea is liked", "lives in utrecht"]


def test_a_memory_put_away_can_still_be_deleted_for_good(env):
    m = env.memories
    entry = m.add("likes tea", owner="alice")
    m.tidy("alice", m.load("alice"), {}, {entry["id"]: None})
    assert m.edit(entry["id"], owner="alice", text="x") is None
    assert m.delete(entry["id"], owner="alice") and m.past("alice") == []


@pytest.mark.parametrize("meanwhile", ["edit", "add", "delete", "pin"])
def test_a_tidy_of_memories_that_changed_does_nothing(env, meanwhile):
    m = env.memories
    entry = m.add("likes tea", owner="alice")
    other = m.add("tea is liked", owner="alice")
    before = m.load("alice")
    if meanwhile == "edit":
        m.edit(other["id"], owner="alice", text="hates tea")
    elif meanwhile == "add":
        m.add("new", owner="alice")
    elif meanwhile == "delete":
        m.delete(other["id"], owner="alice")
    else:
        m.set_pinned(entry["id"], True, owner="alice")
    now = m.load("alice")
    with pytest.raises(MemoriesChanged):
        m.tidy("alice", before, {}, {entry["id"]: other["id"]})
    assert m.load("alice") == now


def test_what_does_not_concern_a_tidy_does_not_stop_it(env):
    m = env.memories
    entry = m.add("likes tea", owner="alice")
    before = m.load("alice")
    m.increment_uses([entry["id"]])
    m.add("other", owner="bob")
    m.tidy("alice", before, {}, {entry["id"]: None})
    assert m.load("alice") == [] and texts(m.load("bob")) == ["other"]


# ---- Limits on history ----

def limit(monkeypatch, **values):
    get = settings.get_setting
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: values.get(key, get(key, default)))


def test_history_is_kept_unless_a_limit_is_set(env, monkeypatch):
    m = env.memories
    entry = m.add("v0", owner="alice")
    for n in range(1, 6):
        m.edit(entry["id"], owner="alice", text=f"v{n}")
    m.prune_history()
    assert len(m.past("alice")) == 5

    limit(monkeypatch, memory_history_keep=2)
    m.prune_history()
    assert texts(m.past("alice")) == ["v4", "v3"]
    m.edit(entry["id"], owner="alice", text="v6")
    assert texts(m.past("alice")) == ["v5", "v4"]
    assert texts(m.load("alice")) == ["v6"]


def test_a_limit_forgets_the_oldest_of_both_kinds_and_only_history(env, monkeypatch):
    m = env.memories
    env.backup.write_text(json.dumps([{"id": "old", "text": "put away"}]))
    m.add_many([{"id": "old", "text": "put away"}], owner="alice")
    m.tidy("alice", m.load("alice"), {}, {"old": None})
    current = m.add("a", owner="alice")
    m.edit(current["id"], owner="alice", text="b")
    with env.factory() as db:
        db.get(MemoryItem, "old").replaced_at -= 10 * 86400
        db.commit()

    limit(monkeypatch, memory_history_days=5)
    m.prune_history()

    assert texts(m.past("alice")) == ["a"] and texts(m.load("alice")) == ["b"]
    assert json.loads(env.backup.read_text()) == []


def test_a_persons_own_limit_wins(env, monkeypatch):
    m = env.memories
    monkeypatch.setattr("routes.prefs_routes._load_for_user",
                        lambda name: {"memory_history_keep": 1} if name == "alice" else {})
    for name in ("alice", "bob"):
        entry = m.add("v0", owner=name)
        for n in range(1, 4):
            m.edit(entry["id"], owner=name, text=f"v{n}")
    assert len(m.past("alice")) == 1 and len(m.past("bob")) == 3


# ---- Accounts and failures ----

def test_removing_an_account_removes_all_of_it_and_nothing_else(env):
    m = env.memories
    for name in ("alice", "bob"):
        entry = m.add("v0", owner=name)
        m.edit(entry["id"], owner=name, text="v1")
        gone = m.add("tidied", owner=name)
        m.tidy(name, m.load(name), {}, {gone["id"]: None})
        m.set_tidy_mark(name, "x")
    with env.factory() as db:
        db.add(MemoryItem(id="u", unclaimed_name="alice", text="older", timestamp=1, added_at=1.0))
        db.commit()

    assert m.purge_account("alice") == 3

    assert m.unassigned() == [] and m.past("alice") == []
    assert (rows(env, MemoryItem), rows(env, MemoryVersion), rows(env, MemoryTidyMark)) == (2, 1, 1)
    assert texts(m.load("bob")) == ["v1"]


def test_a_store_that_fails_says_so(env):
    env.memories.add("likes tea", owner="alice")
    env.engine.dispose()
    with env.engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE memory_items RENAME TO hidden")
    for call in (
        lambda: env.memories.load("alice"), lambda: env.memories.past("alice"),
        lambda: env.memories.add("x", owner="alice"), lambda: env.memories.delete("x", owner="alice"),
    ):
        with pytest.raises(MemoryStoreUnreadable):
            call()


def test_writers_at_the_same_time_lose_nothing(env):
    entry = env.memories.add("counted", owner="alice")
    failed = []

    def work(name, n):
        try:
            mine = MemoryManager()
            for i in range(10):
                mine.add(f"{name}-{n}-{i}", owner=name)
                mine.increment_uses([entry["id"]])
        except Exception as e:
            failed.append(e)

    threads = [threading.Thread(target=work, args=(name, n)) for name in ("alice", "bob") for n in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert not failed
    assert len(env.memories.load("alice")) == 31 and len(env.memories.load("bob")) == 30
    assert env.memories.get(entry["id"], "alice")["uses"] == 60


def test_importing_keeps_what_an_export_says(env):
    old = {"id": "m1", "text": "likes tea", "timestamp": 1700000000, "source": "auto", "category": "preference",
           "uses": 4, "pinned": True, "owner": "someone", "metadata": {"a": 1}, "revision": 9, "keep": True}
    new, clash = env.memories.add_many([old, {**old, "text": "same id"}], owner="alice", learned=False)
    assert new["id"] == "m1" != clash["id"]
    assert {k: new[k] for k in ("timestamp", "source", "category", "uses", "pinned", "owner", "metadata", "revision")} == {
        "timestamp": 1700000000, "source": "auto", "category": "preference", "uses": 4, "pinned": True,
        "owner": "alice", "metadata": {"a": 1}, "revision": 1}
    assert "keep" not in new
