"""What chat is given when the vector query fails (issue #134)."""

from types import SimpleNamespace

from src.chat_processor import ChatProcessor
from src.rag_vector import VectorRAG


class _Collection:
    def __init__(self, docs):
        self.docs = docs

    def count(self):
        return len(self.docs)

    def query(self, **_kwargs):
        raise RuntimeError("vector index down")

    def get(self, include=None):
        return {
            "ids": [str(i) for i in range(len(self.docs))],
            "documents": self.docs,
            "metadatas": [{"owner": "alice", "filename": f"{i}.txt"} for i in range(len(self.docs))],
        }


def _rag(*docs):
    collection = _Collection(list(docs))
    lane = SimpleNamespace(
        name="fastembed", collection=collection, collection_name="c",
        count=collection.count, encode=lambda texts: [[0.0]] * len(texts),
    )
    rag = VectorRAG.__new__(VectorRAG)
    rag._lanes, rag._collection, rag._healthy = [lane], collection, True
    return rag


def test_only_matching_documents_reach_chat(tmp_path):
    rag = _rag("The contract deadline is Friday.", "An unrelated recipe in the oven.")
    processor = ChatProcessor(
        memory_manager=None, personal_docs_manager=SimpleNamespace(rag_manager=rag))

    preface, sources, _web = processor.build_context_preface(
        message="what is the deadline in my contract",
        session=SimpleNamespace(endpoint_url="", model=""),
        use_web=False, use_memory=False, owner="alice",
    )

    assert [source["filename"] for source in sources] == ["0.txt"]
    assert "recipe" not in str(preface)
