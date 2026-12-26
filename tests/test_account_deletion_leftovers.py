"""A deleted account leaves nothing that a new account with its name can reach.

Every test goes through the real delete, create and rename routes, with real
files and a temporary database. Only ChromaDB is replaced, by an in-memory
client that implements the calls the purge makes.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.database as cdb
from core import account_operations
from core.auth import AuthManager
from core.database import Document, EmailAccount, GalleryImage, Session
from routes import auth_routes, personal_routes
from services.memory.skills import SkillsManager
from src import chroma_client, constants, index_purge
from src.execution.job import Claim
from src.job_store import ClaimLost
from src.memory import MemoryManager, MemoryOwnerUnknown
from src.personal_docs import PersonalDocsManager
from src.research_handler import ResearchHandler
from src.run_status import RunPhase
from src.upload_handler import secure_filename
from tests.helpers.database import disposable_database

PASSWORD = "a-long-password-1"
LIBRARY = "odysseus_rag_fastembed"
MEMORIES = "odysseus_memories_fastembed"


class FakeCollection:
    def __init__(self, name):
        self.name, self.rows = name, {}

    def get(self, include=()):
        return {"ids": list(self.rows), "metadatas": [dict(m) for m in self.rows.values()]}

    def update(self, ids, metadatas):
        for row_id, change in zip(ids, metadatas):
            self.rows[row_id].update(change)

    def delete(self, ids=(), where=None):
        for key, wanted in (where or {}).items():
            wanted = wanted["$in"] if isinstance(wanted, dict) else [wanted]
            ids = [*ids, *(i for i, meta in self.rows.items() if meta.get(key) in wanted)]
        for row_id in ids:
            self.rows.pop(row_id, None)


class FakeChroma:
    def __init__(self, *names):
        self.collections = {n: FakeCollection(n) for n in names}
        self.down = False

    def list_collections(self):
        if self.down:
            raise ConnectionError("ChromaDB is gone")
        return list(self.collections.values())

    def get_collection(self, name):
        return self.collections[name]


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    for name in ("personal_docs", "personal_uploads", "skills", "deep_research", "generated_images"):
        (data / name).mkdir(parents=True)
    monkeypatch.setattr(constants, "DATA_DIR", str(data))
    monkeypatch.setattr(constants, "MAIL_ATTACHMENTS_DIR", str(data / "mail-attachments"))
    monkeypatch.setattr(constants, "EMAIL_URGENCY_CACHE_DIR", str(data / "email_urgency_cache"))
    monkeypatch.setattr("src.session_image_cleanup.GENERATED_IMAGES_DIR", str(data / "generated_images"))
    monkeypatch.setattr("routes.email.email_helpers.SCHEDULED_DB", data / "scheduled_emails.db")
    monkeypatch.setattr(constants, "SCHEDULED_EMAILS_DB", str(data / "scheduled_emails.db"))
    monkeypatch.setattr("routes.prefs_routes.PREFS_FILE", str(data / "user_prefs.json"))
    monkeypatch.setattr("src.research_handler.RESEARCH_DATA_DIR", data / "deep_research")
    monkeypatch.setattr("src.constants.MEMORY_FILE", str(data / "memory.json"))
    monkeypatch.setattr(auth_routes, "SKILLS_DIR", str(data / "skills"))
    monkeypatch.setattr(auth_routes, "DEEP_RESEARCH_DIR", str(data / "deep_research"))
    monkeypatch.setattr(constants, "PERSONAL_UPLOADS_DIR", str(data / "personal_uploads"))
    monkeypatch.setattr(index_purge, "PENDING_FILE", str(data / "library_index_purges.json"))

    chroma = FakeChroma("odysseus_rag", LIBRARY, "odysseus_rag_custom", MEMORIES, "odysseus_memories")
    monkeypatch.setattr(chroma_client, "_client", chroma)
    monkeypatch.setattr(chroma_client, "_ever_connected", True)

    mgr = AuthManager(auth_path=str(data / "auth.json"))
    for name in ("admin", "alice", "bob"):
        assert mgr.create_user(name, PASSWORD, is_admin=name == "admin")
    monkeypatch.setattr("core.auth._DEFAULT_AUTH_MANAGER", mgr)

    with disposable_database(tmp_path) as factory:
        monkeypatch.setattr(cdb, "SessionLocal", factory)
        app = FastAPI()
        app.include_router(auth_routes.setup_auth_routes(mgr))
        app.state.personal_docs_manager = PersonalDocsManager(str(data / "personal_docs"))
        app.state.research_handler = ResearchHandler()
        with TestClient(app) as client:
            client.cookies.set(auth_routes.SESSION_COOKIE, mgr.create_session("admin", PASSWORD))
            yield SimpleNamespace(
                data=data, chroma=chroma, mgr=mgr, factory=factory, app=app, client=client,
                docs=app.state.personal_docs_manager, skills=SkillsManager(str(data)),
                memories=MemoryManager(),
                delete=lambda name: client.request("DELETE", "/api/auth/users", json={"username": name}),
                create=lambda name: client.post(
                    "/api/auth/users", json={"username": name, "password": PASSWORD}),
            )


def library_path(env, owner):
    """The account's folder, or for a name without an account the old one."""
    account = env.mgr.account_for_username(owner)
    return env.data / "personal_uploads" / (account.id if account else secure_filename(owner))


def add_library_file(env, owner, text="same words", *, stamp=True):
    folder = library_path(env, owner)
    folder.mkdir(exist_ok=True)
    path = folder / f"{len(list(folder.iterdir()))}-{'-'.join(owner.encode().hex(' ').split())}.txt"
    path.write_text(text, encoding="utf-8")
    meta = {"source": str(path), **({"owner": owner} if stamp else {})}
    env.chroma.collections[LIBRARY].rows[f"{owner}:{path.name}"] = meta
    env.docs.add_directory(str(folder), index=False)
    env.docs.refresh_index()
    return path


def add_memory(env, owner, text):
    """A memory with its index entry; for a name without an account, one it left behind."""
    if env.mgr.account_for_username(owner):
        entry = env.memories.add(text, owner=owner)
    else:
        with env.factory() as db:
            db.add(cdb.MemoryItem(id=f"m-{owner}", unclaimed_name=owner, text=text, source="user", category="fact", timestamp=1, added_at=1.0))
            db.commit()
        entry = {"id": f"m-{owner}"}
    account = env.mgr.account_for_username(owner)
    env.chroma.collections[MEMORIES].rows[f"{entry['id']}:0:0"] = {
        "item_id": entry["id"], "account_id": account.id if account else ""}
    return entry


def library_owners(env):
    return {m.get("owner") for c in env.chroma.collections.values() for m in c.rows.values()}


# ---- What a deletion removes ----

def test_library_files_and_passages_are_removed(env):
    mine = add_library_file(env, "alice")
    unstamped = add_library_file(env, "alice", stamp=False)
    theirs = add_library_file(env, "bob")
    # Collections of lanes that are not active still hold passages.
    for name in ("odysseus_rag", "odysseus_rag_custom"):
        env.chroma.collections[name].rows["old"] = {"owner": " Alice ", "source": str(mine)}

    assert env.delete("alice").status_code == 200

    assert not mine.exists() and not unstamped.exists() and not mine.parent.exists()
    assert theirs.read_text(encoding="utf-8") == "same words", "identical content of another account was deleted"
    assert list(env.chroma.collections[LIBRARY].rows) == [f"bob:{theirs.name}"]
    assert not env.chroma.collections["odysseus_rag"].rows
    assert not env.chroma.collections["odysseus_rag_custom"].rows
    listed = {f["path"] for f in env.docs.index}
    assert str(theirs) in listed and str(mine) not in listed
    assert env.docs.indexed_directories == [str(theirs.parent)]


def test_accounts_with_similar_names_keep_their_own_files(env):
    assert env.mgr.create_user("josé", PASSWORD) and env.mgr.create_user("jose", PASSWORD)
    mine, theirs = add_library_file(env, "josé"), add_library_file(env, "jose")
    assert mine.parent != theirs.parent

    assert env.delete("josé").status_code == 200

    assert not mine.exists()
    assert theirs.exists()
    assert library_owners(env) == {"jose"}
    assert env.docs.indexed_directories == [str(theirs.parent)]


def test_skills_are_removed_with_their_usage(env):
    for owner in ("alice", "bob"):
        env.skills.add_skill(name=f"{owner}-skill", description=f"{owner} payroll", source="user", owner=owner)
        env.skills.record_use(f"{owner}-skill", owner=owner)
    broken = env.data / "skills" / "general" / "broken"
    broken.mkdir()
    (broken / "SKILL.md").write_text("---\nname: [\nowner: alice\n---\n", encoding="utf-8")

    assert env.delete("alice").status_code == 200

    assert [s["name"] for s in env.skills.load_all()] == ["bob-skill"]
    assert not broken.exists()
    usage = json.loads((env.data / "skills" / "_usage.json").read_text(encoding="utf-8"))
    assert set(usage) == {"bob::bob-skill"}


def test_a_misplaced_skill_file_does_not_take_other_skills_with_it(env):
    env.skills.add_skill(name="bob-skill", description="bob payroll", source="user", owner="bob")
    stray = env.data / "skills" / "SKILL.md"
    stray.write_text("---\nname: stray\ndescription: x\nowner: alice\n---\n", encoding="utf-8")

    assert env.delete("alice").status_code == 200

    assert not stray.exists()
    assert [s["name"] for s in env.skills.load_all()] == ["bob-skill"]


def test_memories_and_their_vectors_are_removed(env):
    gone, kept = add_memory(env, "alice", "allergic to walnuts"), add_memory(env, "bob", "allergic to walnuts")
    env.memories.edit(gone["id"], owner="alice", text="allergic to nuts")
    account = env.mgr.account_for_username("alice").id
    # Keyed as before the memories moved, and one whose memory went earlier.
    env.chroma.collections["odysseus_memories"].rows[gone["id"]] = {}
    env.chroma.collections[MEMORIES].rows["earlier:0:0"] = {"item_id": "earlier", "account_id": account}
    env.memories.set_tidy_mark("alice", "mark")

    assert env.delete("alice").status_code == 200

    assert [m["id"] for m in env.memories.load_all()] == [kept["id"]]
    assert list(env.chroma.collections[MEMORIES].rows) == [f"{kept['id']}:0:0"]
    assert not env.chroma.collections["odysseus_memories"].rows
    with env.factory() as db:
        assert db.query(cdb.MemoryVersion).filter_by(memory_id=gone["id"]).count() == 0
        assert db.query(cdb.MemoryTidyMark).count() == 0


def test_the_file_the_memories_moved_from_forgets_a_deleted_account(env):
    gone, kept = add_memory(env, "alice", "allergic to walnuts"), add_memory(env, "bob", "likes tea")
    backup = env.data / "memory.json"
    backup.write_text(json.dumps([{"id": gone["id"], "text": "allergic to walnuts", "owner": "alice"},
                                  {"id": kept["id"], "text": "likes tea", "owner": "bob"}]), encoding="utf-8")

    assert env.delete("alice").status_code == 200

    assert [row["id"] for row in json.loads(backup.read_text(encoding="utf-8"))] == [kept["id"]]


def test_a_writer_cannot_add_a_memory_once_the_deletion_began(env):
    entry = add_memory(env, "alice", "allergic to walnuts")
    whose = env.memories.scope("alice")

    assert env.delete("alice").status_code == 200

    with pytest.raises(MemoryOwnerUnknown):
        env.memories.add("allergic to walnuts", owner=whose)
    with pytest.raises(MemoryOwnerUnknown):
        env.memories.add("allergic to walnuts", owner="alice")
    assert env.memories.edit(entry["id"], owner=whose, text="allergic") is None
    assert env.memories.load_all() == []


def test_mail_and_reminder_files_are_removed(env, monkeypatch):
    from routes.email import email_helpers
    from src.mail_attachment_paths import attachment_scope_dir
    from tests.helpers.mail_accounts import prepare_tables

    email_helpers._init_scheduled_db()
    prepare_tables(email_helpers.SCHEDULED_DB)
    root = env.data / "mail-attachments"
    folders = {}
    with sqlite3.connect(email_helpers.SCHEDULED_DB) as conn:
        for owner in ("alice", "bob"):
            conn.execute(
                "INSERT INTO email_attachment_metadata_cache (owner, account_key, folder, uid, attachments_json, updated_at)"
                " VALUES (?, ?, 'INBOX', '7', '[]', '')", (owner, f"box-{owner}"))
            for account in (f"box-{owner}", ""):
                folder = attachment_scope_dir(root, "INBOX", "7", owner=owner, account_id=account)
                folder.mkdir(parents=True)
                (folder / "invoice.pdf").write_bytes(b"x")
                folders.setdefault(owner, []).append(folder)
    with env.factory() as db:
        for owner in ("alice", "bob"):
            db.add(EmailAccount(id=f"box-{owner}", owner=owner, name=owner))
        db.commit()
    cache = env.data / "email_urgency_cache"
    cache.mkdir()
    for owner in ("alice", "bob"):
        (cache / f"box-{owner}.json").write_text("{}")
        (env.data / f"note_pings_{owner}.json").write_text("{}")
        (env.data / f"email_urgency_state_{owner}.json").write_text("{}")
    blocked = env.data / "email_blocked_senders.json"
    blocked.write_text(json.dumps({"owners": {"alice": [{"email": "x@y"}], "bob": [{"email": "z@y"}]}}))

    assert env.delete("alice").status_code == 200

    with sqlite3.connect(email_helpers.SCHEDULED_DB) as conn:
        assert conn.execute("SELECT owner FROM email_attachment_metadata_cache").fetchall() == [("bob",)]
    with env.factory() as db:
        assert [row.owner for row in db.query(EmailAccount)] == ["bob"]
    assert not any(f.exists() for f in folders["alice"])
    assert all(f.exists() for f in folders["bob"])
    assert sorted(p.name for p in cache.iterdir()) == ["box-bob.json"]
    assert not list(env.data.glob("*_alice.json"))
    assert len(list(env.data.glob("*_bob.json"))) == 2
    assert set(json.loads(blocked.read_text())["owners"]) == {"bob"}


def test_records_of_model_requests_are_removed(env, monkeypatch):
    from src import context_records
    store = context_records.RecordStore(str(env.data / "context_records.db"))
    monkeypatch.setattr(context_records, "store", store)
    for owner in ("alice", "bob"):
        store.save(context_records.SavedRecord(
            id=owner, owner=owner, chat_id=f"chat-{owner}", run_id="run", run_started_at=1.0,
            sent_at=time.time(), manifest={}, trace={}))
    assert env.delete("alice").status_code == 200
    assert store.load("alice", "alice") is None
    assert store.load("bob", "bob") is not None
    store.close()


def test_gallery_files_without_a_chat_are_removed(env):
    images = env.data / "generated_images"
    for name in ("aaaaaaaa.png", "bbbbbbbb.png"):
        (images / name).write_bytes(b"png")
    with env.factory() as db:
        db.add(GalleryImage(id="g1", owner="alice", filename="aaaaaaaa.png", prompt="p"))
        db.add(GalleryImage(id="g2", owner="bob", filename="bbbbbbbb.png", prompt="p"))
        db.commit()

    assert env.delete("alice").status_code == 200

    assert sorted(p.name for p in images.iterdir()) == ["bbbbbbbb.png"]


# ---- Failure and an index that cannot be reached ----

def test_a_lost_index_keeps_the_name_reserved_until_the_retry(env):
    path = add_library_file(env, "alice")
    env.chroma.down = True

    response = env.delete("alice")

    assert response.status_code == 500 and "library" in response.json()["detail"]
    assert path.exists(), "files must survive until their passages are gone"
    assert env.create("alice").status_code == 409

    env.chroma.down = False
    assert env.delete("alice").status_code == 200
    assert not path.exists() and library_owners(env) == set()
    assert env.create("alice").status_code == 200


def test_an_index_never_reached_is_purged_before_it_serves_anything(env, monkeypatch):
    from src import rag_vector

    add_library_file(env, "alice")
    kept = add_library_file(env, "bob")
    monkeypatch.setattr(chroma_client, "_client", None)
    monkeypatch.setattr(chroma_client, "_ever_connected", False)
    monkeypatch.setattr(chroma_client, "_port_open", lambda *a, **k: False)

    assert env.delete("alice").status_code == 200
    assert env.create("alice").status_code == 200
    assert library_owners(env) == {"alice", "bob"}

    # The index comes back. A failed purge must leave the store closed.
    monkeypatch.setattr(chroma_client, "_client", env.chroma)
    lanes_built = []
    monkeypatch.setattr(rag_vector, "build_embedding_lanes", lambda name: lanes_built.append(name) or [])
    env.chroma.down = True
    assert not rag_vector.VectorRAG(str(env.data / "rag")).healthy
    assert lanes_built == []

    env.chroma.down = False
    rag_vector.VectorRAG(str(env.data / "rag"))
    assert lanes_built and list(env.chroma.collections[LIBRARY].rows) == [f"bob:{kept.name}"]
    assert index_purge.apply_pending_library_purges(env.chroma) == 0


# ---- Data left by deletions before this purge existed ----

def seed_leftovers(env, name):
    add_library_file(env, name)
    add_memory(env, name, "allergic to walnuts")
    env.skills.add_skill(name=f"{name}-skill", description="payroll", source="user", owner=name)
    with env.factory() as db:
        db.add(Session(id=f"chat-{name}", owner=name, name="old chat", endpoint_url="", model="m"))
        db.add(Document(id=f"doc-{name}", owner=name, title="old doc"))
        db.commit()


def leftovers(env, name):
    with env.factory() as db:
        rows = [db.get(Session, f"chat-{name}"), db.get(Document, f"doc-{name}"), db.get(cdb.MemoryItem, f"m-{name}")]
    return [
        *(r for r in rows if r is not None), *env.memories.load(owner=name),
        *(s for s in env.skills.load_all() if s.get("owner") == name),
        *(o for o in library_owners(env) if o == name),
        *library_path(env, name).glob("*"),
    ]


@pytest.mark.parametrize("claim", ["admin", "signup", "rename"])
def test_a_name_with_leftover_data_is_cleaned_before_it_is_given_out(env, claim):
    seed_leftovers(env, "carol")
    seed_leftovers(env, "bob")
    bobs = len(leftovers(env, "bob"))
    assert leftovers(env, "carol")

    if claim == "admin":
        response = env.create("carol")
    elif claim == "signup":
        env.mgr.signup_enabled = True
        response = env.client.post("/api/auth/signup", json={"username": "carol", "password": PASSWORD})
    else:
        response = env.client.put("/api/auth/users/alice/rename", json={"username": "carol"})

    assert response.status_code == 200, response.text
    assert env.mgr.is_user_active("carol")
    assert leftovers(env, "carol") == []
    assert len(leftovers(env, "bob")) == bobs


def test_creating_an_existing_or_reserved_name_never_deletes_its_data(env):
    seed_leftovers(env, "bob")
    before = len(leftovers(env, "bob"))
    assert env.create("bob").status_code == 409
    assert env.client.put("/api/auth/users/alice/rename", json={"username": "bob"}).status_code == 409
    assert len(leftovers(env, "bob")) == before


def test_creation_fails_when_leftovers_cannot_be_removed(env):
    add_library_file(env, "carol")
    env.chroma.down = True
    assert env.create("carol").status_code == 500
    assert not env.mgr.is_user_active("carol")


# ---- Work that is still running when the account goes ----

def test_queued_extraction_cannot_write_for_a_deleted_or_recreated_account(env):
    generation = account_operations.current_account_generation("alice")
    with account_operations.account_write("alice", generation):
        pass
    assert env.delete("alice").status_code == 200
    with pytest.raises(account_operations.AccountBusy):
        with account_operations.account_write("alice", generation):
            pytest.fail("wrote for a deleted account")
    assert env.create("alice").status_code == 200
    with pytest.raises(account_operations.AccountBusy):
        with account_operations.account_write("alice", generation):
            pytest.fail("wrote for a new account with the same name")


@pytest.mark.parametrize("kind", ["memory", "skill"])
def test_extraction_that_outlives_its_account_stores_nothing(env, monkeypatch, kind):
    from routes import chat_helpers
    from services.memory import memory_extractor, skill_extractor

    replies = {
        "memory": [{"text": "The user is allergic to walnuts", "category": "fact",
                    "evidence": "I am allergic to walnuts"}],
        "skill": {"title": "Run payroll", "problem": "p", "solution": "s", "steps": ["a", "b"], "confidence": 0.95},
    }

    async def model_call(*_args, **_kwargs):
        # The account is deleted and recreated while the model is thinking.
        if recreate:
            assert (await asyncio.to_thread(env.delete, "alice")).status_code == 200
            assert (await asyncio.to_thread(env.create, "alice")).status_code == 200
        return json.dumps(replies[kind])

    monkeypatch.setattr("src.llm_core.llm_call_async", model_call)
    monkeypatch.setattr("src.task_endpoint.resolve_task_endpoint", lambda *a, **k: ("http://m", "m", {}))
    monkeypatch.setattr(memory_extractor, "_has_user_fact_evidence", lambda *a: True)
    jobs = []
    monkeypatch.setattr(chat_helpers, "_spawn_bg", lambda coro: jobs.append(coro))
    history = [{"role": "user", "content": "I am allergic to walnuts"},
               {"role": "assistant", "content": "noted"}] * 4
    session = SimpleNamespace(
        history=history, owner="alice", name="chat", endpoint_url="http://m", model="m", headers={},
        get_context_messages=lambda: history)

    def run():
        jobs.clear()
        chat_helpers.run_post_response_tasks(
            session, None, "s1", "hi", "there", None,
            {"auto_memory": kind == "memory", "auto_skills": kind == "skill"},
            env.memories, None, None, skills_manager=env.skills, owner="alice",
            agent_rounds=20, agent_tool_calls=20)
        for job in jobs:
            asyncio.run(job)
        stored = env.memories.load(owner="alice") if kind == "memory" else env.skills.load(owner="alice")
        return [s for s in stored if s.get("owner") == "alice"]

    recreate = True
    assert run() == []
    recreate = False
    assert len(run()) == 1, "extraction must still work for an account that stays"


def test_running_research_is_removed_and_no_restart_resumes_it(env, monkeypatch):
    monkeypatch.setattr("src.research_handler.resolve_model_access", lambda job: ("http://m", "m", None))
    handler = env.app.state.research_handler
    resumed, claims = [], {}

    async def scenario():
        saved = {owner: asyncio.Event() for owner in ("alice", "bob")}

        async def research(*_args, checkpoint_callback, session_id, **_kwargs):
            owner = session_id.removeprefix("rp-")
            await checkpoint_callback({"round": 1, "report": f"secret of {owner}", "findings": [],
                                       "urls_fetched": [], "elapsed_seconds": 1.0})
            saved[owner].set()
            await asyncio.sleep(60)

        handler.call_research_service = research
        for owner in saved:
            handler.start_research(f"rp-{owner}", "q", "http://m", "m", owner=owner)
        running = handler._active_tasks["rp-alice"]["task"]
        for event in saved.values():
            await asyncio.wait_for(event.wait(), 10)
        with env.factory() as db:
            for job in db.query(cdb.ExecutionJob).all():
                claims[job.owner] = Claim(job.id, job.claim_number, job.claim_owner, datetime.now(timezone.utc))

        assert (await asyncio.to_thread(env.delete, "alice")).status_code == 200
        await asyncio.wait([running], timeout=10)
        assert running.done()
        assert list(handler._active_tasks) == ["rp-bob"]
        assert not handler._active_tasks["rp-bob"]["task"].done()
        await handler.shutdown()

        restarted = ResearchHandler()

        async def finish(*_args, session_id, resume_state, **_kwargs):
            resumed.append((session_id, resume_state["report"]))
            return "report"

        restarted.call_research_service = finish
        await restarted.recover()
        await asyncio.wait([e["task"] for e in restarted._active_tasks.values()], timeout=10)

    asyncio.run(scenario())
    assert resumed == [("rp-bob", "secret of bob")]
    with env.factory() as db:
        for table in (cdb.ExecutionTask, cdb.ExecutionJob, cdb.ExecutionArtifact):
            assert {row.owner for row in db.query(table).all()} == {"bob"}, table.__tablename__
        for table in (cdb.ExecutionAttempt, cdb.ExecutionEvent):
            assert {row.job_id for row in db.query(table).all()} <= {claims["bob"].job_id}, table.__tablename__

    # The run that belonged to the deleted account comes back late.
    path = env.data / "deep_research" / "rp-alice.json"
    with pytest.raises(ClaimLost):
        handler.jobs.finish(claims["alice"], RunPhase.SUCCEEDED, publish=lambda: path.write_text("{}"))
    assert [p.stem for p in (env.data / "deep_research").glob("*.json")] == ["rp-bob"]


def test_an_upload_refuses_to_store_for_an_account_that_is_gone(env, monkeypatch):
    stored = []
    rag = SimpleNamespace(
        _split_into_chunks=lambda text, chunk_size: [text],
        add_documents_batch=lambda docs: stored.extend(m["owner"] for _t, m in docs) or {"stored_count": len(docs)})
    monkeypatch.setattr(personal_routes, "get_rag_manager", lambda: rag)
    monkeypatch.setattr(personal_routes, "require_privilege", lambda request, name: "alice")
    monkeypatch.setattr(personal_routes, "request_account_id", lambda request: env.mgr.account_for_username("alice").id)
    app = FastAPI()
    app.include_router(personal_routes.setup_personal_routes(env.docs, rag, True))
    files = {"files": ("a.txt", b"tax records")}
    with TestClient(app) as client:
        assert client.post("/api/personal/upload", files=files).json()["indexed_count"] == 1
        real = personal_routes.current_account_generation

        def deleted_after_admission(owner):
            generation = real(owner)
            assert env.delete("alice").status_code == 200
            assert env.create("alice").status_code == 200
            return generation

        monkeypatch.setattr(personal_routes, "current_account_generation", deleted_after_admission)
        assert client.post("/api/personal/upload", files=files).status_code == 409
    assert stored == ["alice"]
    assert not list((env.data / "personal_uploads").iterdir())
