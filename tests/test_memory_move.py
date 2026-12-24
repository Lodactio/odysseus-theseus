"""The one-time move of memories from memory.json into the database."""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from core import memory_move
from tests.helpers.memory_store import install_memory_store

ROOT = Path(__file__).resolve().parents[1]
ENTRIES = [
    {"id": "m1", "text": "Likes tea", "owner": "alice", "timestamp": 1700000000, "uses": 7, "pinned": True,
     "category": "preference", "source": "user", "session_id": "chat-1", "confidence": 0.9},
    {"id": "m2", "text": "Lives in Cairo", "owner": " Bob ", "timestamp": 1700000001, "source": "auto"},
    {"id": "m3", "text": "Nobody's"},
    {"id": "m4", "text": "Zed's", "owner": "zed"},
]


def move(env):
    with env.engine.begin() as conn:
        memory_move.move_memories(conn)


def write(env, entries):
    env.backup.write_text(json.dumps(entries), encoding="utf-8")


@pytest.fixture
def env(memory_store):
    write(memory_store, ENTRIES)
    return memory_store


def test_everything_a_memory_had_is_kept(env):
    move(env)

    m1 = env.memories.get("m1", "alice")
    assert {key: m1[key] for key in ENTRIES[0]} == ENTRIES[0]
    assert (m1["revision"], env.memories.past("alice")) == (1, [])
    m2 = env.memories.get("m2", "bob")
    assert (m2["owner"], m2["source"], m2["category"], m2["pinned"], m2["uses"]) == ("bob", "auto", "fact", False, 0)
    assert "true_from" not in m1 and "true_until" not in m1, "unknown dates stay unknown"
    assert env.memories.get("m3", "admin"), "without an owner it goes to the administrator, as before"
    assert [row["id"] for row in env.memories.load("alice")] == ["m1"]
    assert env.memories.unassigned() == [("zed", 1)]
    assert json.loads(env.backup.read_text(encoding="utf-8")) == ENTRIES, "the file stays as a backup"


def test_moving_twice_changes_nothing(env):
    move(env)
    env.memories.edit("m1", owner="alice", text="Likes coffee")
    env.memories.delete("m2", owner="bob")
    env.memories.assign("zed", "bob")
    before = env.memories.load_all()

    move(env)

    assert env.memories.load_all() == before


def test_entries_that_share_an_id_or_have_none_are_all_kept(env):
    write(env, [{"id": "x", "text": "one", "owner": "alice"}, {"id": "x", "text": "two", "owner": "bob"},
                {"text": "three", "owner": "alice"}, {"id": 5, "text": "four", "owner": "alice"},
                "not a memory", None, {"id": "e", "text": " "}, {"id": "n", "text": None}])
    move(env)
    rows = env.memories.load_all()
    assert sorted(row["text"] for row in rows) == ["four", "one", "three", "two"]
    assert len({row["id"] for row in rows}) == 4
    # The file names them the same way, so that a deletion reaches it too.
    for row in rows:
        env.memories.delete(row["id"], owner=env.memories.scope(row["owner"]))
    left = env.backup.read_text(encoding="utf-8")
    assert not any(word in left for word in ("one", "two", "three", "four"))


def test_odd_values_do_not_stop_the_move(env):
    write(env, [{"id": "a", "text": "nul \x00 and half \ud83d", "owner": "alice", "timestamp": "never",
                 "uses": None, "pinned": 1, "category": None, "source": 3, "session_id": 7}])
    move(env)
    row, = env.memories.load("alice")
    assert row["text"].startswith("nul  and half ")
    assert (row["uses"], row["pinned"], row["category"], row["session_id"]) == (0, True, "fact", "7")


def test_an_error_halfway_leaves_nothing_behind(env, monkeypatch):
    real, seen = memory_move.row_values, []

    def failing(entry, **kwargs):
        seen.append(entry)
        if len(seen) == 3:
            raise RuntimeError("disk full")
        return real(entry, **kwargs)

    monkeypatch.setattr(memory_move, "row_values", failing)
    with pytest.raises(RuntimeError, match="disk full"):
        move(env)
    assert env.memories.load_all() == []

    monkeypatch.setattr(memory_move, "row_values", real)
    move(env)
    assert len(env.memories.load_all()) == 4


def test_an_unused_table_and_the_old_tidy_marks_are_removed(env):
    marks = env.backup.with_name("memory_tidy_state.json")
    marks.write_text("{}")
    with env.engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE memories (id TEXT PRIMARY KEY, text TEXT)")
        conn.exec_driver_sql("INSERT INTO memories VALUES ('t', 'training row')")
    move(env)
    with env.engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE name = 'memories'").fetchall() == []
    assert not marks.exists()
    assert "training row" not in {row["text"] for row in env.memories.load_all()}


def test_without_sign_in_every_memory_is_the_one_persons(tmp_path, monkeypatch):
    env = install_memory_store(tmp_path / "solo", monkeypatch, sign_in=False)
    write(env, ENTRIES)
    move(env)
    assert {row["id"] for row in env.memories.load()} == {"m1", "m2", "m3", "m4"}


def test_an_app_killed_during_the_move_finishes_it_at_the_next_start(tmp_path):
    """The real startup, stopped the hard way after the rows were written."""
    (tmp_path / "memory.json").write_text(json.dumps(ENTRIES), encoding="utf-8")
    environment = {**os.environ, "ODYSSEUS_DATA_DIR": str(tmp_path), "PYTHONPATH": str(ROOT),
                   "DATABASE_URL": f"sqlite:///{tmp_path / 'app.db'}", "AUTH_ENABLED": "false"}
    kill = ("import os, core.memory_move as m\n"
            "real = m.move_memories\n"
            "def move(conn):\n    real(conn)\n    os._exit(9)\n"
            "m.move_memories = move\n"
            "import core.database\n")

    def start(code):
        return subprocess.run([sys.executable, "-c", code], env=environment, cwd=tmp_path,
                              capture_output=True, text=True, timeout=120)

    assert start(kill).returncode == 9

    def moved():
        with sqlite3.connect(tmp_path / "app.db") as conn:
            return [row[0] for row in conn.execute("SELECT id FROM memory_items ORDER BY id")]

    assert moved() == []
    for _ in range(2):
        finished = start("import core.database")
        assert finished.returncode == 0, finished.stderr
        assert moved() == ["m1", "m2", "m3", "m4"]
