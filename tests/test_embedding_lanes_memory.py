"""The memory index with a configured embedding endpoint beside the built-in model."""
import pytest

from src import embedding_lanes
from src.embedding_lanes import LANE_CUSTOM, LANE_FASTEMBED
from src.memory_vector import MemoryIndexUnavailable, MemoryVectorStore
from tests.helpers.embedding_lanes import FailingEmbedder, WordEmbedder
from tests.helpers.memory_store import install_memory_index

CUSTOM, BUILT_IN = "odysseus_memories_custom", "odysseus_memories_fastembed"


@pytest.fixture
def env(memory_store, monkeypatch):
    memory_store.client, memory_store.embedder = install_memory_index(monkeypatch)
    memory_store.custom = WordEmbedder(128, "nomic", "http://embeddings/v1")
    monkeypatch.setattr(embedding_lanes, "_build_custom_client", lambda: memory_store.custom)
    return memory_store


def names(env):
    return {collection.name for collection in env.client.list_collections()}


def indexed(env, name):
    return sorted(meta["item_id"] for meta in env.client.get_collection(name).get(include=["metadatas"])["metadatas"])


def test_memories_go_to_both_lanes_and_the_configured_one_is_preferred(env):
    entry = env.memories.add("Nicholai likes direct memory systems", owner="alice")
    index = MemoryVectorStore(env.memories)
    index.catch_up()

    assert indexed(env, CUSTOM) == indexed(env, BUILT_IN) == [entry["id"]]
    hit, = index.search("direct memory", 5, "alice")
    assert (hit["memory_id"], hit["embedding_lane"]) == (entry["id"], LANE_CUSTOM)


def test_results_of_both_lanes_are_merged_before_the_limit(env, monkeypatch):
    near, far = env.memories.add("tea", owner="alice"), env.memories.add("coffee", owner="alice")
    index = MemoryVectorStore(env.memories)
    index.catch_up()
    # Each lane finds only one of them, and the built-in one finds the closer.
    wanted = {LANE_CUSTOM: far["id"], LANE_FASTEMBED: near["id"]}
    real = index._search_lane
    monkeypatch.setattr(index, "_search_lane", lambda lane, query, k, scope, only: real(
        lane, query, k, scope, {wanted[lane.name]}))

    assert [hit["memory_id"] for hit in index.search("tea", 2, "alice")] == [near["id"], far["id"]]
    assert [hit["memory_id"] for hit in index.search("tea", 1, "alice")] == [near["id"]]


def test_one_lane_failing_leaves_the_other_usable(env):
    env.custom = FailingEmbedder(128, "nomic", "http://embeddings/v1")
    entry = env.memories.add("likes tea", owner="alice")
    index = MemoryVectorStore(env.memories)
    with pytest.raises(MemoryIndexUnavailable, match="custom"):
        index.catch_up()

    assert indexed(env, CUSTOM) == [] and indexed(env, BUILT_IN) == [entry["id"]]
    hit, = index.search("tea", 5, "alice")
    assert hit["embedding_lane"] == LANE_FASTEMBED

    # It answers again: the same memory is added, without a restart.
    env.custom = index._lanes[0].client = WordEmbedder(128, "nomic", "http://embeddings/v1")
    index.catch_up()
    assert indexed(env, CUSTOM) == [entry["id"]]


def test_deleting_reaches_a_lane_whose_endpoint_is_out_of_reach(env, monkeypatch):
    gone, kept = env.memories.add("likes tea", owner="alice"), env.memories.add("likes coffee", owner="alice")
    MemoryVectorStore(env.memories).catch_up()
    monkeypatch.setattr("src.embeddings.configured_embedding_endpoint", lambda: {"url": "http://embeddings/v1"})
    monkeypatch.setattr(embedding_lanes, "_build_custom_client", lambda: None)
    index = MemoryVectorStore(env.memories)
    index.catch_up()
    assert indexed(env, CUSTOM) == sorted([gone["id"], kept["id"]]), "its endpoint is configured and may return"

    env.memories.delete(gone["id"], owner="alice")
    index.catch_up()

    assert indexed(env, CUSTOM) == indexed(env, BUILT_IN) == [kept["id"]]


def test_a_removed_endpoint_takes_its_collection_with_it(env, monkeypatch):
    env.memories.add("likes tea", owner="alice")
    MemoryVectorStore(env.memories).catch_up()
    assert names(env) == {CUSTOM, BUILT_IN}
    monkeypatch.setattr("src.embeddings.configured_embedding_endpoint", lambda: {"url": ""})
    monkeypatch.setattr(embedding_lanes, "_build_custom_client", lambda: None)

    MemoryVectorStore(env.memories).catch_up()

    assert names(env) == {BUILT_IN}
