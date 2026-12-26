"""Every file keeps its own passages, even when another has the same text (#142)."""

import pytest

from tests.helpers.embedding_lanes import FakeChroma, WordEmbedder, patch_chroma

CLAUSE = "Either party may end this agreement with thirty days notice."
LIBRARY = "odysseus_rag_fastembed"


@pytest.fixture
def library(monkeypatch, tmp_path):
    chroma = FakeChroma()
    patch_chroma(monkeypatch, chroma)

    import src.embedding_lanes as lanes

    monkeypatch.setattr(lanes, "_build_custom_client", lambda: None)
    monkeypatch.setattr(lanes, "_build_fastembed_client", lambda: WordEmbedder())

    from src.rag_vector import VectorRAG

    return VectorRAG(persist_directory=str(tmp_path / "rag")), chroma


def _meta(source, owner="alice"):
    return {"source": source, "owner": owner}


def _sources(chroma):
    return sorted(row["metadata"]["source"] for row in chroma.collections[LIBRARY].rows.values())


def _old_row(chroma, source, owner="alice", text=CLAUSE):
    """A row as stored before the ID included the file: keyed by owner and text."""
    from src.rag_vector import _generate_doc_id

    doc_id = _generate_doc_id(text, owner)
    chroma.collections[LIBRARY].add(
        ids=[doc_id], embeddings=WordEmbedder().encode([text]),
        documents=[text], metadatas=[_meta(source, owner)],
    )
    return doc_id


def test_deleting_one_file_keeps_the_same_passage_of_another(library):
    rag, chroma = library
    assert rag.add_document(CLAUSE, _meta("/lib/lease.txt"))
    assert rag.add_document(CLAUSE, _meta("/lib/contract.txt"))

    assert rag.delete_by_source("/lib/lease.txt") == 1

    assert _sources(chroma) == ["/lib/contract.txt"]
    assert [r["document"] for r in rag.search("notice", owner="alice")] == [CLAUSE]


def test_indexing_two_identical_files_stores_both(library, tmp_path):
    rag, chroma = library
    folder = tmp_path / "docs"
    folder.mkdir()
    for name in ("lease.txt", "contract.txt"):
        (folder / name).write_text(CLAUSE, encoding="utf-8")

    rag.index_personal_documents(str(folder), owner="alice")
    rag.index_personal_documents(str(folder), owner="alice")

    assert _sources(chroma) == sorted(str(folder / n) for n in ("contract.txt", "lease.txt"))


def test_batch_keeps_one_passage_for_each_file(library):
    rag, chroma = library
    batch = [(CLAUSE, _meta("/lib/a.txt")), (CLAUSE, _meta("/lib/a.txt")), (CLAUSE, _meta("/lib/b.txt"))]

    assert rag.add_documents_batch(batch)["added_count"] == 2
    assert rag.add_documents_batch(batch)["added_count"] == 0
    assert _sources(chroma) == ["/lib/a.txt", "/lib/b.txt"]


def test_identical_files_do_not_crowd_other_passages_out_of_search(library):
    rag, _ = library
    for i in range(30):
        rag.add_document(CLAUSE, _meta(f"/lib/copy-{i}.txt"))
    rag.add_document("Rent is due monthly.", _meta("/lib/rent.txt"))

    found = [r["document"] for r in rag.search("notice", k=2, owner="alice")]

    assert found == [CLAUSE, "Rent is due monthly."]


def test_keyword_fallback_shows_a_repeated_passage_once(library):
    rag, _ = library
    rag.add_document(CLAUSE, _meta("/lib/a.txt"))
    rag.add_document(CLAUSE, _meta("/lib/b.txt"))

    assert len(rag._keyword_search_fallback("notice", owner="alice")) == 1


def test_an_old_row_is_not_stored_again_for_its_file(library):
    rag, chroma = library
    old = _old_row(chroma, "/lib/lease.txt")

    assert rag.add_document(CLAUSE, _meta("/lib/lease.txt"))
    assert list(chroma.collections[LIBRARY].rows) == [old]

    # The other file that shared the old row gets its own when indexed again.
    assert rag.add_document(CLAUSE, _meta("/lib/contract.txt"))
    assert _sources(chroma) == ["/lib/contract.txt", "/lib/lease.txt"]


def test_a_row_whose_file_moved_does_not_hide_a_new_file_at_the_old_path(library):
    rag, chroma = library
    rag.add_document(CLAUSE, _meta("/lib/lease.txt"))
    rows = chroma.collections[LIBRARY].rows
    next(iter(rows.values()))["metadata"]["source"] = "/lib/moved.txt"

    for _ in range(2):
        assert rag.add_document(CLAUSE, _meta("/lib/lease.txt"))

    assert _sources(chroma) == ["/lib/lease.txt", "/lib/moved.txt"]
