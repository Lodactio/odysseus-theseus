from tests.helpers.embedding_lanes import (
    FakeChroma,
    FakeEmbedder,
    FailingEmbedder,
    patch_chroma,
)


def _store():
    """What the stores that keep their texts in the index do at startup."""
    from src.embedding_lanes import build_embedding_lanes, migrate_legacy_collection

    built = build_embedding_lanes("odysseus_tool_index")
    migrate_legacy_collection("odysseus_tool_index", built)
    return built


def test_legacy_collection_backfills_fastembed_lane(monkeypatch):
    fake = FakeChroma()
    legacy = fake.get_or_create_collection("odysseus_tool_index", metadata={"hnsw:space": "cosine"})
    legacy.add(
        ids=["legacy-row"],
        embeddings=[[0.0] * 384],
        documents=["legacy row"],
        metadatas=[{"source": "x"}],
    )
    patch_chroma(monkeypatch, fake)

    import src.embedding_lanes as lanes

    monkeypatch.setattr(lanes, "_build_custom_client", lambda: None)
    monkeypatch.setattr(lanes, "_build_fastembed_client", lambda: FakeEmbedder(384, "mini", "local://fastembed"))

    built = _store()

    assert lanes.lane_count(built) == 1
    assert fake.collections["odysseus_tool_index"].count() == 1
    assert fake.collections["odysseus_tool_index_fastembed"].count() == 1


def test_legacy_collection_backfills_custom_only_lane(monkeypatch):
    fake = FakeChroma()
    legacy = fake.get_or_create_collection("odysseus_tool_index", metadata={"hnsw:space": "cosine"})
    legacy.add(
        ids=["legacy-row"],
        embeddings=[[0.0] * 384],
        documents=["legacy row"],
        metadatas=[{"source": "x"}],
    )
    patch_chroma(monkeypatch, fake)

    import src.embedding_lanes as lanes

    monkeypatch.setattr(lanes, "_build_custom_client", lambda: FakeEmbedder(768, "nomic", "http://embeddings/v1"))

    def fail_fastembed():
        raise RuntimeError("fastembed missing")

    monkeypatch.setattr(lanes, "_build_fastembed_client", fail_fastembed)

    built = _store()

    assert lanes.lane_count(built) == 1
    assert "odysseus_tool_index_fastembed" not in fake.collections
    assert fake.collections["odysseus_tool_index_custom"].count() == 1
    assert len(fake.collections["odysseus_tool_index_custom"].rows["legacy-row"]["embedding"]) == 768


def test_legacy_migration_continues_when_custom_backfill_fails(monkeypatch):
    fake = FakeChroma()
    legacy = fake.get_or_create_collection("odysseus_tool_index", metadata={"hnsw:space": "cosine"})
    legacy.add(
        ids=["legacy-row"],
        embeddings=[[0.0] * 384],
        documents=["legacy row"],
        metadatas=[{"source": "x"}],
    )
    patch_chroma(monkeypatch, fake)

    import src.embedding_lanes as lanes

    monkeypatch.setattr(lanes, "_build_custom_client", lambda: FailingEmbedder(768, "nomic", "http://embeddings/v1"))
    monkeypatch.setattr(lanes, "_build_fastembed_client", lambda: FakeEmbedder(384, "mini", "local://fastembed"))

    built = _store()

    assert built
    assert fake.collections["odysseus_tool_index_custom"].count() == 0
    assert fake.collections["odysseus_tool_index_fastembed"].count() == 1


def test_legacy_migration_resumes_partial_lane_backfill(monkeypatch):
    fake = FakeChroma()
    legacy = fake.get_or_create_collection("odysseus_tool_index", metadata={"hnsw:space": "cosine"})
    legacy.add(
        ids=["legacy-1", "legacy-2"],
        embeddings=[[0.0] * 384, [0.0] * 384],
        documents=["legacy one", "legacy two"],
        metadatas=[{"source": "x"}, {"source": "x"}],
    )
    partial = fake.get_or_create_collection("odysseus_tool_index_fastembed", metadata={"embedding_lane": "fastembed"})
    partial.add(
        ids=["legacy-1"],
        embeddings=[[0.0] * 384],
        documents=["legacy one"],
        metadatas=[{"source": "x"}],
    )
    patch_chroma(monkeypatch, fake)

    import src.embedding_lanes as lanes

    monkeypatch.setattr(lanes, "_build_custom_client", lambda: None)
    monkeypatch.setattr(lanes, "_build_fastembed_client", lambda: FakeEmbedder(384, "mini", "local://fastembed"))

    built = _store()

    assert lanes.lane_count(built) == 2
    assert set(fake.collections["odysseus_tool_index_fastembed"].get()["ids"]) == {"legacy-1", "legacy-2"}
