"""A real memory store with real accounts, on a database of its own."""
import os
from types import SimpleNamespace

from tests.helpers.account_lifecycle import install_account_lifecycle


def install_memory_store(tmp_path, monkeypatch, *, users=("alice", "bob"), sign_in=True):
    """Every ``MemoryManager()`` uses it until the test ends.

    The administrator is ``admin``. With ``sign_in`` off there is one person,
    who needs no name.
    """
    import core.auth
    from src import constants
    from src.memory import MemoryManager

    tmp_path.mkdir(exist_ok=True)
    env = install_account_lifecycle(tmp_path, monkeypatch, users=users)
    if not sign_in:
        monkeypatch.setenv("AUTH_ENABLED", "false")
        empty = tmp_path / "no-accounts.json"
        monkeypatch.setattr(core.auth, "_DEFAULT_AUTH_MANAGER", core.auth.AuthManager(str(empty)))
    monkeypatch.setattr(constants, "MEMORY_FILE", str(tmp_path / "memory.json"))
    monkeypatch.setattr(constants, "AUTH_FILE", str(tmp_path / "auth.json"))

    def leave_behind(memory_id, name, text="left behind"):
        """A memory saved under a name that no account has, or under none."""
        from core.database import MemoryItem

        with env.factory() as db:
            db.add(MemoryItem(id=memory_id, unclaimed_name=name, text=text, source="user",
                              category="fact", timestamp=1, added_at=1.0))
            db.commit()

    return SimpleNamespace(
        **vars(env), memories=MemoryManager(), backup=tmp_path / "memory.json", leave_behind=leave_behind,
        account=lambda name: env.manager.account_for_username(name).id,
    )


def install_memory_index(monkeypatch, *, embedder=None):
    """A ChromaDB for the memory index and an embedder that compares words.

    Uses a real server when ODYSSEUS_TEST_CHROMA_PORT names one, with every
    collection on it deleted first. Returns ``(client, embedder)``.
    """
    import src.chroma_client
    import src.embedding_lanes
    from tests.helpers.embedding_lanes import FakeChroma, RankingCollection, WordEmbedder

    port = os.environ.get("ODYSSEUS_TEST_CHROMA_PORT")
    if port:
        import chromadb

        client = chromadb.HttpClient(host="127.0.0.1", port=int(port))
        for collection in client.list_collections():
            client.delete_collection(collection.name)
    else:
        client = FakeChroma(RankingCollection)
    embedder = embedder or WordEmbedder()

    def no_endpoint():
        raise RuntimeError("no embedding endpoint")

    monkeypatch.setattr(src.chroma_client, "_client", client)
    monkeypatch.setattr(src.chroma_client, "_ever_connected", True)
    monkeypatch.setattr(src.embedding_lanes, "_build_custom_client", no_endpoint)
    monkeypatch.setattr(src.embedding_lanes, "_build_fastembed_client", lambda: embedder)
    return client, embedder
