#!/usr/bin/env python3
"""
migrate_faiss_to_chroma.py

One-time migration of existing FAISS data to ChromaDB.

Migrates the RAG vectors in data/rag/ to the odysseus_rag collection. The app
builds its memory index by itself.

Usage:
    python scripts/migrate_faiss_to_chroma.py

Requires: faiss-cpu, chromadb-client, and the embedding endpoint to be running.
"""

import json
import os
import sys
import logging

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("migrate")


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def _rag_docstore(data):
    if not isinstance(data, dict):
        return [], [], []
    ids = data.get("ids", [])
    documents = data.get("documents", [])
    metadatas = data.get("metadatas", [])
    if not isinstance(ids, list) or not isinstance(documents, list) or not isinstance(metadatas, list):
        return [], [], []
    count = min(len(ids), len(documents), len(metadatas))
    return ids[:count], documents[:count], metadatas[:count]


def migrate_rag():
    """Migrate RAG documents from FAISS DocStore to ChromaDB."""
    from src.chroma_client import get_chroma_client
    from src.embeddings import get_embedding_client

    docs_path = os.path.join("data", "rag", "docs.json")
    if not os.path.exists(docs_path):
        logger.info("No RAG DocStore found, skipping RAG migration")
        return

    ids, documents, metadatas = _rag_docstore(_load_json(docs_path, {}))

    if not ids:
        logger.info("RAG DocStore is empty, skipping")
        return

    embed = get_embedding_client()
    if not embed:
        logger.error("No embedding client available")
        return

    client = get_chroma_client()
    collection = client.get_or_create_collection(
        name="odysseus_rag",
        metadata={"hnsw:space": "cosine"},
    )

    for i in range(0, len(ids), 100):
        batch_ids = ids[i:i+100]
        batch_docs = documents[i:i+100]
        batch_metas = metadatas[i:i+100]
        vecs = embed.encode(batch_docs, normalize_embeddings=True).tolist()
        collection.add(
            ids=batch_ids,
            embeddings=vecs,
            documents=batch_docs,
            metadatas=batch_metas,
        )

    logger.info(f"Migrated {len(ids)} RAG chunks to ChromaDB")


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()

    logger.info("Starting FAISS -> ChromaDB migration")
    migrate_rag()
    logger.info("Migration complete")
