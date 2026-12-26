"""Indexing a folder again leaves only what its files hold now (#141)."""
import pytest

from src.embedding_lanes import EmbeddingLane, LANE_CUSTOM, LANE_FASTEMBED
from src.rag_vector import VectorRAG
from tests.helpers.embedding_lanes import (
    FailingEmbedder, FakeChroma, FakeEmbedder, patch_chroma,
)


@pytest.fixture
def chroma(monkeypatch):
    fake = FakeChroma()
    patch_chroma(monkeypatch, fake)
    return fake


@pytest.fixture
def rag(chroma):
    lane = EmbeddingLane(
        name=LANE_FASTEMBED,
        client=FakeEmbedder(384, "mini", "local://fastembed"),
        collection=chroma.get_or_create_collection("odysseus_rag_fastembed"),
        collection_name="odysseus_rag_fastembed",
        model="mini",
        url="local://fastembed",
        dimension=384,
        fingerprint="fast",
    )
    rag = VectorRAG.__new__(VectorRAG)  # skip the Chroma connection
    rag._lanes = [lane]
    rag._collection = lane.collection
    rag._healthy = True
    return rag


def _stored(chroma, name="odysseus_rag_fastembed"):
    return sorted(row["document"] for row in chroma.collections[name].rows.values())


@pytest.mark.parametrize("owner", ["alice", None])
def test_edited_text_replaces_the_old_passage(rag, chroma, tmp_path, owner):
    note = tmp_path / "rent.md"
    note.write_text("The rent is 900 euros.")
    rag.index_personal_documents(str(tmp_path), owner=owner)
    note.write_text("The rent is 1100 euros.")

    result = rag.index_personal_documents(str(tmp_path), owner=owner)

    assert result["removed_count"] == 1
    assert _stored(chroma) == ["The rent is 1100 euros."]


def test_deleted_and_emptied_files_lose_their_passages(rag, chroma, tmp_path):
    (tmp_path / "sub").mkdir()
    gone = tmp_path / "sub" / "gone.md"
    emptied = tmp_path / "emptied.md"
    gone.write_text("deleted later")
    emptied.write_text("emptied later")
    (tmp_path / "kept.md").write_text("kept")
    rag.index_personal_documents(str(tmp_path), owner="alice")
    gone.unlink()
    (tmp_path / "sub").rmdir()
    emptied.write_text("")

    rag.index_personal_documents(str(tmp_path), owner="alice")

    assert _stored(chroma) == ["kept"]


def test_passages_in_every_collection_are_removed(rag, chroma, tmp_path):
    note = tmp_path / "rent.md"
    note.write_text("new text")
    legacy = chroma.get_or_create_collection("odysseus_rag")
    legacy.add(
        ids=["old"], embeddings=[[0.0] * 384], documents=["old text"],
        metadatas=[{"source": str(note)}],
    )

    rag.index_personal_documents(str(tmp_path), owner="alice")

    assert _stored(chroma, "odysseus_rag") == []


def _add_lane(rag, chroma, name="odysseus_rag_custom"):
    lane = EmbeddingLane(
        name=LANE_CUSTOM,
        client=FakeEmbedder(768, "nomic", "http://embeddings/v1"),
        collection=chroma.get_or_create_collection(name),
        collection_name=name,
        model="nomic",
        url="http://embeddings/v1",
        dimension=768,
        fingerprint="custom",
    )
    rag._lanes = [lane, *rag._lanes]
    return lane


def test_a_lane_that_fails_to_store_keeps_its_old_passages(rag, chroma, tmp_path):
    custom = _add_lane(rag, chroma)
    legacy = chroma.get_or_create_collection("odysseus_rag")
    note = tmp_path / "note.md"
    note.write_text("first")
    rag.index_personal_documents(str(tmp_path), owner="alice")
    legacy.add(ids=["old"], embeddings=[[0.0] * 384], documents=["first"],
               metadatas=[{"source": str(note), "owner": "alice"}])
    note.write_text("second")
    working = custom.client
    custom.client = FailingEmbedder(768, "nomic", "http://embeddings/v1")

    result = rag.index_personal_documents(str(tmp_path), owner="alice")

    assert result["incomplete_count"] == 1
    assert _stored(chroma, "odysseus_rag_custom") == ["first"]
    assert _stored(chroma) == ["second"]
    assert _stored(chroma, "odysseus_rag") == ["first"]

    custom.client = working
    result = rag.index_personal_documents(str(tmp_path), owner="alice")

    assert result["incomplete_count"] == 0
    assert _stored(chroma, "odysseus_rag_custom") == ["second"]
    assert _stored(chroma, "odysseus_rag") == []


def test_a_file_that_is_partly_stored_keeps_its_old_passages(rag, chroma, tmp_path, monkeypatch):
    note = tmp_path / "note.md"
    note.write_text("first")
    rag.index_personal_documents(str(tmp_path), owner="alice")
    note.write_text("edited")
    monkeypatch.setattr(rag, "_split_into_chunks", lambda text: ["second", "third"])
    store = rag._store_passages
    rag._store_passages = lambda docs: store([d for d in docs if d[0] != "third"])

    result = rag.index_personal_documents(str(tmp_path), owner="alice")

    assert result["failed_count"] == 1
    assert _stored(chroma) == ["first", "second"]


def test_a_lane_whose_cleanup_fails_does_not_stop_the_others(rag, chroma, tmp_path):
    custom = _add_lane(rag, chroma)
    note = tmp_path / "note.md"
    note.write_text("first")
    rag.index_personal_documents(str(tmp_path), owner="alice")
    note.write_text("second")

    def broken(*args, **kwargs):
        raise RuntimeError("chroma write failed")

    custom.collection.delete = broken

    result = rag.index_personal_documents(str(tmp_path), owner="alice")

    assert result["success"]
    assert _stored(chroma, "odysseus_rag_custom") == ["first", "second"]
    assert _stored(chroma) == ["second"]


@pytest.mark.parametrize("runner", ["alice", None])
def test_a_missing_file_keeps_the_passages_of_other_accounts(rag, chroma, tmp_path, runner):
    note = tmp_path / "note.md"
    for owner in ("bob", "alice", None):
        note.write_text(f"seen by {owner}")
        rag.index_personal_documents(str(tmp_path), owner=owner)
    note.unlink()

    rag.index_personal_documents(str(tmp_path), owner=runner)

    kept = ["seen by bob"] if runner else ["seen by alice", "seen by bob"]
    assert _stored(chroma) == kept


def test_a_file_edited_during_the_run_keeps_its_passages(rag, chroma, tmp_path):
    note = tmp_path / "note.md"
    note.write_text("first")
    rag.index_personal_documents(str(tmp_path), owner="alice")
    note.write_text("second")
    store = rag._store_passages

    def edit_while_indexing(docs):
        note.write_text("third, written meanwhile")
        return store(docs)

    rag._store_passages = edit_while_indexing

    rag.index_personal_documents(str(tmp_path), owner="alice")

    assert _stored(chroma) == ["first", "second"]


def test_other_accounts_and_other_folders_keep_their_passages(rag, chroma, tmp_path):
    folder, sibling = tmp_path / "docs", tmp_path / "docs2"
    folder.mkdir()
    sibling.mkdir()
    (folder / "a.md").write_text("bob's version")
    rag.index_personal_documents(str(folder), owner="bob")
    (sibling / "b.md").write_text("next door")
    rag.index_personal_documents(str(sibling), owner="alice")
    (sibling / "b.md").unlink()
    (folder / "a.md").write_text("alice's version")

    rag.index_personal_documents(str(folder), owner="alice")

    assert _stored(chroma) == ["alice's version", "bob's version", "next door"]


def test_a_file_that_cannot_be_read_keeps_its_passages(rag, chroma, tmp_path):
    note = tmp_path / "note.md"
    note.write_text("readable")
    rag.index_personal_documents(str(tmp_path), owner="alice")
    note.write_bytes(b"\xff\xfe\x00 not utf-8")

    rag.index_personal_documents(str(tmp_path), owner="alice")

    assert _stored(chroma) == ["readable"]


def test_old_passages_stay_until_the_new_ones_are_stored(rag, chroma, tmp_path):
    note = tmp_path / "note.md"
    note.write_text("first")
    rag.index_personal_documents(str(tmp_path), owner="alice")
    note.write_text("second")
    rag._store_passages = lambda docs: {"fastembed": set()}

    result = rag.index_personal_documents(str(tmp_path), owner="alice")

    assert result["failed_count"] == 1
    assert _stored(chroma) == ["first"]


def test_a_missing_folder_removes_nothing(rag, chroma, tmp_path):
    folder = tmp_path / "drive"
    folder.mkdir()
    (folder / "a.md").write_text("on the drive")
    rag.index_personal_documents(str(folder), owner="alice")
    folder.rename(tmp_path / "unplugged")

    rag.index_personal_documents(str(folder), owner="alice")

    assert _stored(chroma) == ["on the drive"]
