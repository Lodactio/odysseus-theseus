"""Shared fakes for embedding-lane tests."""
import math
import uuid
import zlib


class FakeEmbedder:
    def __init__(self, dim, model, url):
        self.dim = dim
        self.model = model
        self.url = url

    def get_sentence_embedding_dimension(self):
        return self.dim

    def encode(self, texts, normalize_embeddings=True):
        return [[float(i + 1)] * self.dim for i, _ in enumerate(texts)]


class WordEmbedder(FakeEmbedder):
    """Texts are as similar as the words they share, so ranking can be tested."""

    def __init__(self, dim=256, model="words", url="local"):
        super().__init__(dim, model, url)
        self.embedded = []

    def encode(self, texts, normalize_embeddings=True):
        out = []
        for text in texts:
            self.embedded.append(text)
            vector = [0.0] * self.dim
            for word in text.lower().split():
                vector[zlib.crc32(word.encode()) % self.dim] += 1.0
            length = math.sqrt(sum(v * v for v in vector)) or 1.0
            out.append([v / length for v in vector])
        return out


def _matches(metadata, where):
    for key, wanted in (where or {}).items():
        value = metadata.get(key)
        if not (value in wanted["$in"] if isinstance(wanted, dict) else value == wanted):
            return False
    return True


class FailingEmbedder(FakeEmbedder):
    def encode(self, texts, normalize_embeddings=True):
        raise RuntimeError("embedding endpoint rate limited")


class FakeCollection:
    def __init__(self, name, metadata=None):
        self.name = name
        self.metadata = metadata or {}
        self.id = uuid.uuid4()
        self.rows = {}
        self.dim = None

    def count(self):
        return len(self.rows)

    def add(self, ids, embeddings, documents=None, metadatas=None):
        self._check_dim(embeddings)
        documents = documents or [None] * len(ids)
        metadatas = metadatas or [{}] * len(ids)
        for row_id, emb, doc, meta in zip(ids, embeddings, documents, metadatas):
            self.rows[row_id] = {"embedding": emb, "document": doc, "metadata": meta}

    def upsert(self, ids, embeddings, documents=None, metadatas=None):
        self.add(ids, embeddings, documents=documents, metadatas=metadatas)

    def get(self, ids=None, include=None, where=None, limit=None, offset=0):
        selected = list(self.rows.items())
        if ids is not None:
            id_set = set(ids)
            selected = [(row_id, row) for row_id, row in selected if row_id in id_set]
        if where:
            selected = [(row_id, row) for row_id, row in selected if _matches(row["metadata"], where)]
        selected = selected[offset:]
        if limit is not None:
            selected = selected[:limit]
        return {
            "ids": [row_id for row_id, _ in selected],
            "documents": [row["document"] for _, row in selected],
            "metadatas": [dict(row["metadata"]) for _, row in selected],
            "embeddings": [row["embedding"] for _, row in selected],
        }

    def query(self, query_embeddings, n_results, where=None, include=None):
        self._check_dim(query_embeddings)
        rows = self.get(where=where)
        ids = rows["ids"][:n_results]
        docs = rows["documents"][:n_results]
        metas = rows["metadatas"][:n_results]
        return {
            "ids": [ids],
            "documents": [docs],
            "metadatas": [metas],
            "distances": [[0.1 + i * 0.01 for i in range(len(ids))]],
        }

    def update(self, ids, metadatas):
        for row_id, meta in zip(ids, metadatas):
            self.rows[row_id]["metadata"].update(meta)

    def delete(self, ids=None, where=None):
        for row_id in list(self.rows) if ids is None else ids:
            if row_id in self.rows and _matches(self.rows[row_id]["metadata"], where):
                del self.rows[row_id]

    def _check_dim(self, embeddings):
        if not embeddings:
            return
        dim = len(embeddings[0])
        if self.dim is None:
            self.dim = dim
        elif self.dim != dim:
            raise RuntimeError(f"Collection expecting embedding with dimension of {self.dim}, got {dim}")


class RankingCollection(FakeCollection):
    """Answers a query by cosine distance, and fails once deleted, as ChromaDB does."""

    deleted = False

    def _check_dim(self, embeddings):
        if self.deleted:
            raise RuntimeError(f"Collection {self.name} does not exist")
        super()._check_dim(embeddings)

    def query(self, query_embeddings, n_results, where=None, include=None):
        self._check_dim(query_embeddings)
        rows = self.get(where=where)
        ranked = sorted(
            (1.0 - sum(a * b for a, b in zip(query_embeddings[0], embedding)), i)
            for i, embedding in enumerate(rows["embeddings"]))[:n_results]
        return {
            "ids": [[rows["ids"][i] for _, i in ranked]],
            "metadatas": [[rows["metadatas"][i] for _, i in ranked]],
            "distances": [[distance for distance, _ in ranked]],
        }


class FakeChroma:
    def __init__(self, collection_class=FakeCollection):
        self.collection_class = collection_class
        self.collections = {}
        self.deleted = []
        self.fail_next_add_for = {}

    def get_or_create_collection(self, name, metadata=None):
        if name not in self.collections:
            self.collections[name] = self.collection_class(name, metadata=metadata)
            if self.fail_next_add_for.get(name, 0) > 0:
                original_add = self.collections[name].add

                def fail_once(*args, **kwargs):
                    self.fail_next_add_for[name] -= 1
                    self.collections[name].add = original_add
                    raise RuntimeError("chroma write failed")

                self.collections[name].add = fail_once
        elif metadata is not None:
            self.collections[name].metadata = metadata
        return self.collections[name]

    def list_collections(self):
        return list(self.collections.values())

    def get_collection(self, name):
        if name not in self.collections:
            raise KeyError(name)
        return self.collections[name]

    def delete_collection(self, name):
        self.deleted.append(name)
        collection = self.collections.pop(name, None)
        if collection is not None:
            collection.deleted = True


def patch_chroma(monkeypatch, fake):
    import src.chroma_client as chroma_client

    monkeypatch.setattr(chroma_client, "get_chroma_client", lambda: fake)
