"""The memory search index follows the store: src/memory_vector.py.

Also passes against a real server; see install_memory_index.
"""
import json
import threading

import pytest
from sqlalchemy import text

from core.database import IndexState, InformationChange
from src import index_state
from src.memory_vector import MemoryIndexUnavailable, MemoryVectorStore
from tests.helpers.embedding_lanes import WordEmbedder
from tests.helpers.memory_store import install_memory_index, install_memory_store

COLLECTION = "odysseus_memories_fastembed"


@pytest.fixture
def env(tmp_path, monkeypatch):
    env = install_memory_store(tmp_path, monkeypatch)
    env.client, env.embedder = install_memory_index(monkeypatch)
    env.index = MemoryVectorStore(env.memories)
    env.index.catch_up()
    return env


def entries(env):
    return env.client.get_collection(COLLECTION).get(include=["metadatas", "documents"])


def indexed(env):
    return sorted(meta["item_id"] for meta in entries(env)["metadatas"])


def ids(hits):
    return [hit["memory_id"] for hit in hits]


def test_a_search_finds_a_persons_memories_among_many_closer_ones_of_others(env):
    """#135: the owner is part of the search, not a filter on its results."""
    for number in range(60):
        env.memories.add(f"favourite tea {number}", owner="bob")
    mine = env.memories.add("the favourite tea at home is green", owner="alice")
    env.index.catch_up()

    assert ids(env.index.search("favourite tea", 5, "alice")) == [mine["id"]]
    assert len(env.index.search("favourite tea", 5, "bob")) == 5


def test_a_search_among_given_memories_looks_past_closer_ones(env):
    pinned = [env.memories.add(f"favourite tea {n}", owner="alice")["id"] for n in range(40)]
    other = env.memories.add("the favourite tea at home is green", owner="alice")["id"]
    env.index.catch_up()

    assert other not in ids(env.index.search("favourite tea", 5, "alice"))
    assert ids(env.index.search("favourite tea", 5, "alice", only={other})) == [other]
    assert set(ids(env.index.search("favourite tea", 40, "alice"))) <= {*pinned, other}


def test_an_edit_that_nobody_reported_reaches_the_index(env):
    """#144: also a change made with plain SQL, by a process that then stopped."""
    entry = env.memories.add("lives in Utrecht", owner="alice")
    env.index.catch_up()
    with env.engine.begin() as conn:
        conn.execute(text("UPDATE memory_items SET text = 'lives in Lisbon' WHERE id = :id"), {"id": entry["id"]})

    env.index.catch_up()

    assert ids(env.index.search("Lisbon", 1, "alice")) == [entry["id"]]
    assert env.index.search("Lisbon", 1, "alice")[0]["score"] > 0.5
    assert indexed(env) == [entry["id"]]


def test_an_edit_reaches_the_index_after_a_restart(env):
    entry = env.memories.add("lives in Utrecht", owner="alice")
    env.memories.edit(entry["id"], owner="alice", text="lives in Lisbon")

    restarted = MemoryVectorStore(env.memories)
    restarted.catch_up()

    assert ids(restarted.search("Lisbon", 1, "alice")) == [entry["id"]]


def test_the_index_stopping_halfway_loses_nothing(env, monkeypatch):
    made = [env.memories.add(f"memory number {n}", owner="alice")["id"] for n in range(5)]
    advance = index_state.advance

    def crash(*args):
        raise SystemExit

    monkeypatch.setattr(index_state, "advance", crash)
    with pytest.raises(SystemExit):
        env.index.catch_up()
    monkeypatch.setattr(index_state, "advance", advance)
    env.embedder.embedded.clear()

    env.index.catch_up()

    assert indexed(env) == sorted(made)
    assert env.embedder.embedded == [], "what was already written is not embedded again"


def test_entries_hold_no_text_and_say_whose_they_are(env):
    entry = env.memories.add("allergic to walnuts", owner="alice", source="auto")
    env.index.catch_up()

    found = entries(env)
    meta = found["metadatas"][0]
    assert found["documents"] in ([None], None)
    assert "walnuts" not in json.dumps(meta) and found["ids"] != [entry["id"]]
    assert (meta["item_id"], meta["account_id"], meta["origin"], meta["untrusted"]) == (
        entry["id"], env.account("alice"), "model", False)


def test_a_pin_or_a_use_changes_nothing_in_the_index(env):
    entry = env.memories.add("likes tea", owner="alice")
    env.index.catch_up()
    before = entries(env)
    env.embedder.embedded.clear()

    env.memories.set_pinned(entry["id"], True, owner="alice")
    env.memories.increment_uses([entry["id"]])
    env.index.catch_up()
    assert (env.embedder.embedded, entries(env)) == ([], before)

    # A category is part of the version, but not of what is embedded.
    env.memories.edit(entry["id"], owner="alice", category="preference")
    env.index.catch_up()
    assert env.embedder.embedded == [] and entries(env)["ids"] == before["ids"]
    assert entries(env)["metadatas"][0]["version"] != before["metadatas"][0]["version"]


def test_deleting_or_tidying_away_removes_the_entry_and_bringing_back_restores_it(env):
    gone = env.memories.add("allergic to walnuts", owner="alice")
    tidied = env.memories.add("likes tea", owner="alice")
    env.index.catch_up()

    env.memories.delete(gone["id"], owner="alice")
    env.memories.tidy("alice", env.memories.load("alice"), {}, {tidied["id"]: None})
    # Not even while the index is behind.
    assert env.index.search("walnuts tea", 5, "alice") == []
    env.index.catch_up()
    assert indexed(env) == []

    env.memories.bring_back(tidied["id"], owner="alice")
    env.index.catch_up()
    assert ids(env.index.search("tea", 5, "alice")) == [tidied["id"]]


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_a_late_job_cannot_bring_back_old_text(env, change):
    """A worker that embeds the old text while the memory changes."""
    entry = env.memories.add("lives in Utrecht", owner="alice")
    encode = env.embedder.encode

    def slow(texts, **kwargs):
        env.embedder.encode = encode
        if change == "edit":
            env.memories.edit(entry["id"], owner="alice", text="lives in Lisbon")
        else:
            env.memories.delete(entry["id"], owner="alice")
        return encode(texts, **kwargs)

    env.embedder.encode = slow
    env.index.catch_up()

    assert env.index.search("Utrecht", 5, "alice") == [] or change == "edit"
    if change == "edit":
        assert env.index.search("lives in Utrecht", 1, "alice")[0]["score"] < 0.99
        assert indexed(env) == [entry["id"]]
    else:
        assert indexed(env) == []


def test_an_entry_written_beside_a_newer_one_is_never_shown_and_goes_at_the_next_comparison(env):
    entry = env.memories.add("lives in Utrecht", owner="alice")
    env.index.catch_up()
    collection = env.client.get_collection(COLLECTION)
    old = collection.get(include=["metadatas", "embeddings"])
    env.memories.edit(entry["id"], owner="alice", text="moved to Lisbon")
    env.index.catch_up()

    # What a worker whose claim ran out during the write would still do.
    collection.upsert(ids=old["ids"], embeddings=old["embeddings"], metadatas=old["metadatas"])
    assert env.index.search("lives in Utrecht", 5, "alice")[0]["score"] < 0.9
    assert len(entries(env)["ids"]) == 2

    MemoryVectorStore(env.memories).catch_up()
    assert len(entries(env)["ids"]) == 1


def test_a_worker_whose_claim_ran_out_stops(env):
    env.memories.add("likes tea", owner="alice")
    encode = env.embedder.encode

    def slow(texts, **kwargs):
        env.embedder.encode = encode
        with env.factory() as db:
            state = db.query(IndexState).one()
            state.claim_expires_at = 0
            db.commit()
        MemoryVectorStore(env.memories).catch_up()
        return encode(texts, **kwargs)

    env.embedder.encode = slow
    env.index.catch_up()        # the claim is taken, which is no error
    assert len(entries(env)["ids"]) == 1
    with env.factory() as db:
        newest = db.query(InformationChange.number).order_by(InformationChange.number.desc()).first()[0]
        assert db.query(IndexState).one().position == newest


def test_two_workers_do_not_follow_at_once(env):
    env.memories.add("likes tea", owner="alice")
    name = env.index._state_name(env.index._lanes[0])
    with env.memories.session(write=True) as db:
        held = index_state.claim(db, name)
    env.index.catch_up()
    assert indexed(env) == []
    with env.memories.session(write=True) as db:
        index_state.release(db, held)
    env.index.catch_up()
    assert len(indexed(env)) == 1


def test_an_index_from_before_the_move_is_built_again_without_texts(env, monkeypatch):
    entry = env.memories.add("likes tea", owner="alice")
    collection = env.client.get_collection(COLLECTION)
    collection.add(ids=[entry["id"], "deleted long ago"], embeddings=env.embedder.encode(["likes tea", "secret"]),
                   documents=["likes tea", "secret"], metadatas=[{"source": "memory"}] * 2)
    for name in ("odysseus_memories", "odysseus_memories_custom"):
        env.client.get_or_create_collection(name, metadata={"x": "y"}).add(
            ids=["a"], embeddings=[[1.0]], documents=["secret"], metadatas=[{"source": "memory"}])

    MemoryVectorStore(env.memories).catch_up()

    assert indexed(env) == [entry["id"]]
    assert [c.name for c in env.client.list_collections()] == [COLLECTION]


def test_a_new_embedding_model_starts_over_without_a_restart(env, monkeypatch):
    from src import embedding_lanes

    entry = env.memories.add("likes tea", owner="alice")
    env.index.catch_up()
    other = WordEmbedder(dim=64, model="other")
    monkeypatch.setattr(embedding_lanes, "_build_fastembed_client", lambda: other)
    embedding_lanes.reset_embedding_lane_state()
    monkeypatch.setattr("src.chroma_client._client", env.client)

    env.index.catch_up()

    assert ids(env.index.search("tea", 1, "alice")) == [entry["id"]]
    assert other.embedded and len(entries(env)["ids"]) == 1
    with env.factory() as db:
        assert db.query(IndexState).count() == 1


def test_an_index_that_was_emptied_is_filled_again(env):
    entry = env.memories.add("likes tea", owner="alice")
    env.index.catch_up()
    env.client.delete_collection(COLLECTION)

    with pytest.raises(MemoryIndexUnavailable):
        env.index.search("tea", 1, "alice")
    with pytest.raises(MemoryIndexUnavailable):
        env.memories.add("likes coffee", owner="alice")
        env.index.catch_up()
    env.index.catch_up()

    assert ids(env.index.search("likes tea", 1, "alice")) == [entry["id"]]
    assert env.index.count() == 2


def test_an_older_database_than_the_index_is_compared(env):
    """Restoring a backup of the database gives a log that ends earlier."""
    entry = env.memories.add("likes tea", owner="alice")
    env.index.catch_up()
    with env.engine.begin() as conn:
        conn.execute(text("UPDATE index_states SET position = 1000"))
        conn.execute(text("DROP TRIGGER memory_items_log_au"))
        conn.execute(text("UPDATE memory_items SET text = 'likes coffee'"))

    env.index.catch_up()
    assert env.index.search("likes coffee", 1, "alice")[0]["score"] > 0.99
    assert indexed(env) == [entry["id"]]


def test_out_of_reach_is_said_and_never_no_memories(tmp_path, monkeypatch):
    env = install_memory_store(tmp_path, monkeypatch)
    client, _ = install_memory_index(monkeypatch)
    monkeypatch.setattr("src.chroma_client._client", None)
    monkeypatch.setattr("src.chroma_client._port_open", lambda *a, **k: False)
    entry = env.memories.add("likes tea", owner="alice")
    index = MemoryVectorStore(env.memories)

    assert not index.healthy
    with pytest.raises(MemoryIndexUnavailable):
        index.search("tea", 5, "alice")
    with pytest.raises(MemoryIndexUnavailable):
        index.find_similar("tea", owner="alice")
    with pytest.raises(MemoryIndexUnavailable):
        index.catch_up()

    # ChromaDB comes back: no restart needed.
    monkeypatch.setattr("src.chroma_client._client", client)
    index.catch_up()
    assert index.healthy and ids(index.search("tea", 5, "alice")) == [entry["id"]]


def test_an_index_still_being_built_is_not_an_answer(env):
    env.memories.add("likes tea", owner="alice")
    with env.engine.begin() as conn:
        conn.execute(text("DELETE FROM index_states"))
    with pytest.raises(MemoryIndexUnavailable, match="built"):
        env.index.search("tea", 5, "alice")


def test_one_memory_that_a_model_refuses_does_not_hold_up_the_others(env):
    encode = env.embedder.encode

    def picky(texts, **kwargs):
        if any("too long" in t for t in texts):
            raise ValueError("input is too long")
        return encode(texts, **kwargs)

    env.embedder.encode = picky
    env.memories.add("this is too long", owner="alice")
    env.index.catch_up()
    fine = env.memories.add("likes tea", owner="alice")
    env.memories.add("also too long", owner="alice")
    env.index.catch_up()

    assert indexed(env) == [fine["id"]] and env.index.healthy


def test_an_embedder_that_is_down_is_tried_again(env):
    encode = env.embedder.encode
    entry = env.memories.add("likes tea", owner="alice")

    def down(texts, **kwargs):
        raise ConnectionError

    env.embedder.encode = down
    with pytest.raises(MemoryIndexUnavailable):
        env.index.catch_up()
    assert not env.index.healthy
    env.embedder.encode = encode
    env.index.catch_up()
    assert env.index.healthy and indexed(env) == [entry["id"]]


def test_assigning_and_renaming(env):
    entry = env.memories.add("likes tea")          # nobody's
    env.index.catch_up()
    assert env.index.search("tea", 5, "alice") == []

    env.memories.claim_ownerless("alice")
    env.index.catch_up()
    env.embedder.embedded.clear()
    before = entries(env)
    assert env.manager.rename_user("alice", "alicia", "admin")
    env.index.catch_up()

    assert ids(env.index.search("tea", 5, "alicia")) == [entry["id"]]
    assert env.embedder.embedded == ["tea"] and entries(env) == before


def test_deleting_an_account_takes_its_entries_at_once(env):
    env.memories.add("likes tea", owner="alice")
    kept = env.memories.add("likes tea", owner="bob")
    env.index.catch_up()
    # Written for a memory that is not in the store: a late job of this account.
    env.client.get_collection(COLLECTION).upsert(
        ids=["late"], embeddings=env.embedder.encode(["x"]),
        metadatas=[{"item_id": "gone", "account_id": env.account("alice"), "input": "x"}])

    env.memories.purge_account("alice")

    assert indexed(env) == [kept["id"]]


def test_the_log_is_kept_only_as_far_as_it_is_needed(env):
    for n in range(5):
        env.memories.add(f"memory {n}", owner="alice")
    env.index.catch_up()
    MemoryVectorStore(env.memories).catch_up()

    with env.factory() as db:
        numbers = [n for n, in db.query(InformationChange.number)]
    assert numbers == [5]
    env.memories.add("one more", owner="alice")
    env.index.catch_up()
    assert len(indexed(env)) == 6


def test_the_thread_follows_by_itself_and_stops(env):
    env.index.start()
    try:
        entry = env.memories.add("likes tea", owner="alice")
        for _ in range(100):
            if env.index.search("tea", 1, "alice"):
                break
            threading.Event().wait(0.05)
        assert ids(env.index.search("tea", 1, "alice")) == [entry["id"]]
    finally:
        env.index.stop()
    assert not env.index._thread.is_alive()


@pytest.mark.parametrize("mine", [1, 30, 250])
def test_what_the_index_leaves_out_is_found_by_comparing(env, monkeypatch, mine):
    """ChromaDB's search is approximate and can return none of a person's
    entries among many similar ones of others, without an error."""
    saved = [env.memories.add(f"tea {n}", owner="alice")["id"] for n in range(mine)]
    best = env.memories.add("tea with lemon", owner="alice")["id"]
    env.memories.add("tea with lemon", owner="bob")
    env.index.catch_up()
    collection = env.index._lanes[0].collection
    real = collection.query

    def forgetful(**kwargs):
        answer = real(**kwargs)
        keep = [i for i, meta in enumerate(answer["metadatas"][0]) if meta["item_id"] in saved[:2]]
        return {key: [[answer[key][0][i] for i in keep]] for key in ("metadatas", "distances")}

    monkeypatch.setattr(collection, "query", forgetful)
    hits = env.index.search("tea with lemon", 5, "alice")
    assert hits[0]["memory_id"] == best and hits[0]["score"] == 1.0
    assert len(hits) == min(5, mine + 1)
    assert ids(env.index.search("tea with lemon", 5, "alice", only={best})) == [best]
