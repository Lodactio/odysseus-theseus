"""Library uploads live in a folder named by the permanent account ID.

Files, listings and accounts are real. Only ChromaDB is replaced, by an
in-memory client that implements the calls the move makes.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.auth import AuthManager
from src import chroma_client, constants, index_purge, library_folders
from src.library_folders import library_folder, purge_library, record_old_folders, settle, shown_names
from src.personal_docs import PersonalDocsManager


class Collection:
    name = "odysseus_rag_fastembed"

    def __init__(self):
        self.rows = {}

    def get(self, include=()):
        return {"ids": list(self.rows), "metadatas": [dict(m) for m in self.rows.values()]}

    def update(self, ids, metadatas):
        for row_id, change in zip(ids, metadatas):
            self.rows[row_id].update(change)

    def delete(self, ids):
        for row_id in ids:
            self.rows.pop(row_id, None)


@pytest.fixture
def lib(tmp_path, monkeypatch):
    uploads = tmp_path / "personal_uploads"
    for folder in (uploads, tmp_path / "personal_docs"):
        folder.mkdir()
    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(constants, "PERSONAL_UPLOADS_DIR", str(uploads))
    monkeypatch.setattr(index_purge, "PENDING_FILE", str(tmp_path / "library_index_purges.json"))
    monkeypatch.setattr("core.auth._hash_password", lambda password: f"hash:{password}")
    index = Collection()
    client = SimpleNamespace(list_collections=lambda: [index], get_collection=lambda _name: index)
    monkeypatch.setattr(chroma_client, "_client", client)
    monkeypatch.setattr(chroma_client, "_ever_connected", True)
    auth = AuthManager(str(tmp_path / "auth.json"))
    assert auth.create_user("admin", "a-long-password", is_admin=True)

    class Library:
        data, rows = tmp_path, index.rows

        @property
        def auth(self):
            return auth

        def account(self, name):
            assert auth.create_user(name, "a-long-password")
            return self.id(name)

        def id(self, name):
            return auth.account_for_username(name).id

        def old_file(self, folder, name, *owners, text="words", source=None):
            """A file from before, with one passage for each owner."""
            path = uploads / folder / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
            source = Path(source or path)
            for owner in owners:
                index.rows[f"{owner}:{folder}/{name}"] = {
                    "owner": owner, "source": str(source), "directory": str(source.parent),
                    "stored_filename": source.name, "chunk_id": 0,
                }
            return path

        def docs(self):
            return PersonalDocsManager(str(tmp_path / "personal_docs"))

        def settle(self, docs=None):
            return settle(client, auth.accounts(), docs)

        def record(self):
            record_old_folders(auth.accounts())

        def purge(self, name, docs=None):
            purge_library(name, auth.accounts(), docs)

        def delete(self, name, docs=None):
            assert auth.delete_user(name, "admin")
            self.purge(name, docs)
            assert auth.finish_delete_user(name) is not False

        def rename(self, old, new):
            assert auth.rename_user(old, new, "admin")
            for meta in index.rows.values():
                if meta["owner"] == old:
                    meta["owner"] = new

        def index_down(self, down=True):
            monkeypatch.setattr(chroma_client, "_client", None if down else client)
            monkeypatch.setattr(chroma_client, "_ever_connected", False)
            monkeypatch.setattr(chroma_client, "_port_open", lambda *a, **k: False)

        def files(self):
            return {str(p.relative_to(uploads)): p.read_text(encoding="utf-8")
                    for p in uploads.rglob("*") if p.is_file()}

        def check_index(self):
            for meta in index.rows.values():
                assert os.path.isfile(meta["source"]), meta
                assert meta["directory"] == os.path.dirname(meta["source"])

    return Library()


# ---- Telling files apart ----

@pytest.mark.parametrize("names, folder", [(("josé", "jose"), "jose"), (("李", "王"), "unnamed")])
def test_accounts_that_shared_a_folder_each_get_their_own_files(lib, names, folder):
    first, second = (lib.account(name) for name in names)
    for number, name in enumerate(names):
        lib.old_file(folder, f"notes-000000000{number}.txt", name, text=name)
    lib.old_file(folder, "scan-0000000002.pdf", text="no passages")

    assert lib.settle() == 0

    assert lib.files() == {
        f"{first}/notes-0000000000.txt": names[0],
        f"{second}/notes-0000000001.txt": names[1],
        f"{folder}/scan-0000000002.pdf": "no passages",
    }
    lib.check_index()


def test_a_folder_of_one_account_moves_whole(lib):
    bob = lib.account("bob")
    lib.old_file("bob", "a-0000000000.txt", "bob")
    lib.old_file("bob", "scan-0000000001.pdf")

    lib.settle()

    assert set(lib.files()) == {f"{bob}/a-0000000000.txt", f"{bob}/scan-0000000001.pdf"}
    assert not (lib.data / "personal_uploads" / "bob").exists()
    assert not (lib.data / "library_folders.json").exists()


def test_a_file_that_an_earlier_rename_took_along_goes_back(lib):
    """Renaming josé to maria moved jose's files too, but not their passages."""
    jose, maria = lib.account("jose"), lib.account("maria")
    old_place = lib.data / "personal_uploads" / "jose" / "tax-0000000000.txt"
    lib.old_file("maria", "tax-0000000000.txt", "jose", source=old_place)
    lib.old_file("maria", "poem-0000000001.txt", "maria")
    lib.old_file("maria", "scan-0000000002.pdf")

    lib.settle()

    # The scan can be either account's.
    assert set(lib.files()) == {
        f"{jose}/tax-0000000000.txt", f"{maria}/poem-0000000001.txt", "maria/scan-0000000002.pdf"}
    lib.check_index()


def test_loose_files_of_the_first_versions(lib):
    alice, _bob = lib.account("alice"), lib.account("bob")
    lib.old_file("", "alice.txt", "alice")
    lib.old_file("", "overwritten.txt", "alice", "bob")
    lib.old_file("", "unknown.txt")

    lib.settle()

    assert set(lib.files()) == {f"{alice}/alice.txt", "overwritten.txt", "unknown.txt"}


def test_an_equal_name_elsewhere_says_nothing_about_a_file(lib):
    lib.account("alice"), lib.account("josé"), lib.account("jose")
    lib.old_file("jose", "notes.txt")
    lib.rows["other"] = {"owner": "alice", "source": "/srv/docs/notes.txt", "directory": "/srv/docs"}

    lib.settle()

    assert set(lib.files()) == {"jose/notes.txt"}


def test_the_library_without_accounts_stays(lib):
    lib.old_file("local", "mine-0000000000.txt")
    lib.settle()
    assert set(lib.files()) == {"local/mine-0000000000.txt"}

    named_local = lib.account("local")
    lib.old_file("local", "theirs-0000000001.txt", "local")
    lib.settle()
    assert set(lib.files()) == {"local/mine-0000000000.txt", f"{named_local}/theirs-0000000001.txt"}
    lib.delete("local")
    assert set(lib.files()) == {"local/mine-0000000000.txt"}


def test_a_link_is_not_followed(lib, tmp_path):
    lib.account("bob")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x", encoding="utf-8")
    lib.old_file("bob", "a-0000000000.txt", "bob")
    os.symlink(outside, lib.data / "personal_uploads" / "bob" / "linked")
    os.symlink(outside, lib.data / "personal_uploads" / "elsewhere")

    lib.settle()

    assert (outside / "keep.txt").exists()
    assert (lib.data / "personal_uploads" / "bob" / "linked").is_symlink()


# ---- Interruptions ----

def _mixed_library(lib):
    for name in ("josé", "jose", "bob"):
        lib.account(name)
    for number, (folder, owner) in enumerate([("jose", "josé"), ("jose", "jose"), ("bob", "bob"), ("jose", None)]):
        lib.old_file(folder, f"f-000000000{number}.txt", *([owner] if owner else []), text=str(owner))
    docs = lib.docs()
    for folder in ("jose", "bob"):
        docs.add_directory(str(lib.data / "personal_uploads" / folder), index=False)
    docs.exclude_file(str(lib.data / "personal_uploads" / "bob" / "f-0000000002.txt"))


@pytest.mark.parametrize("step", ["first move", "second move", "index", "listing", "state"])
def test_an_interrupted_move_is_finished_by_the_next_start(lib, monkeypatch, step):
    _mixed_library(lib)
    calls = {"n": 0}

    def fail_at(real, nth):
        def wrapped(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == nth:
                raise KeyboardInterrupt
            return real(*args, **kwargs)
        return wrapped

    with monkeypatch.context() as patch:
        if step.endswith("move"):
            patch.setattr(library_folders.os, "rename", fail_at(os.rename, 1 if step == "first move" else 2))
        elif step == "index":
            patch.setattr(library_folders, "update_metadata", fail_at(None, 1))
        elif step == "listing":
            patch.setattr(PersonalDocsManager, "move_files", fail_at(None, 1))
        else:  # claims, the plan, then the end
            patch.setattr(library_folders, "_write_state", fail_at(library_folders._write_state, 3))
        with pytest.raises(KeyboardInterrupt):
            lib.settle(lib.docs())
    assert sorted(lib.files().values()) == ["None", "bob", "jose", "josé"]

    docs = lib.docs()
    assert lib.settle(docs) == 0

    ids = {name: lib.id(name) for name in ("josé", "jose", "bob")}
    assert lib.files() == {
        f"{ids['josé']}/f-0000000000.txt": "josé", f"{ids['jose']}/f-0000000001.txt": "jose",
        f"{ids['bob']}/f-0000000002.txt": "bob", "jose/f-0000000003.txt": "None",
    }
    lib.check_index()
    uploads = lib.data / "personal_uploads"
    assert set(docs.indexed_directories) == {str(uploads / f) for f in (*ids.values(), "jose")}
    assert docs.excluded_files == {str(uploads / ids["bob"] / "f-0000000002.txt")}
    assert "moves" not in json.loads((lib.data / "library_folders.json").read_text(encoding="utf-8"))


def test_a_file_that_cannot_be_moved_is_tried_again(lib, monkeypatch):
    bob = lib.account("bob")
    path = lib.old_file("bob", "a-0000000000.txt", "bob")

    def refuse(*_args):
        raise PermissionError("read-only")

    with monkeypatch.context() as patch:
        patch.setattr(library_folders.os, "rename", refuse)
        assert lib.settle() == 1
    assert path.exists() and lib.rows["bob:bob/a-0000000000.txt"]["source"] == str(path)

    assert lib.settle() == 0
    assert set(lib.files()) == {f"{bob}/a-0000000000.txt"}
    lib.check_index()


def test_nothing_is_read_from_the_index_once_all_is_settled(lib):
    _mixed_library(lib)
    lib.settle()
    assert settle(None, [], None) == 0


# ---- Accounts that change ----

def test_a_rename_before_the_move_does_not_change_whose_files_they_are(lib):
    """The index is out of reach at first, so the files wait in the old folder."""
    alice = lib.account("alice")
    lib.old_file("alice", "a-0000000000.txt", "alice")
    lib.old_file("alice", "scan-0000000001.pdf")
    lib.record()
    lib.index_down()
    lib.rename("alice", "alice2")

    # A new account takes the old name. What is left under it is cleared first.
    lib.purge("alice")
    lib.account("alice")
    assert len(lib.files()) == 2

    lib.index_down(False)
    lib.settle()
    assert set(lib.files()) == {f"{alice}/a-0000000000.txt", f"{alice}/scan-0000000001.pdf"}


def test_deleting_an_account_removes_only_its_files(lib):
    _mixed_library(lib)
    jose, bob = lib.id("jose"), lib.id("bob")
    docs = lib.docs()

    lib.delete("josé", docs)

    left = {f"{jose}/f-0000000001.txt": "jose", f"{bob}/f-0000000002.txt": "bob", "jose/f-0000000003.txt": "None"}
    assert lib.files() == left
    assert {m["owner"] for m in lib.rows.values()} == {"jose", "bob"}

    # Another account of the same name inherits nothing and claims nothing.
    lib.account("josé")
    lib.settle(docs)
    assert lib.files() == left

    # With the last account it can belong to, the unassigned file goes too.
    lib.delete("jose", docs)
    assert lib.files() == {f"{bob}/f-0000000002.txt": "bob"}
    assert not (lib.data / "library_folders.json").exists()


def test_a_deletion_without_the_index_keeps_the_files_of_others(lib):
    _mixed_library(lib)
    lib.record()
    jose, bob = lib.id("jose"), lib.id("bob")
    lib.index_down()

    lib.delete("josé")
    lib.delete("bob")
    assert sorted(lib.files().values()) == ["None", "jose", "josé"], "a shared folder waits for the index"

    lib.index_down(False)
    lib.settle()
    assert lib.files() == {f"{jose}/f-0000000001.txt": "jose", "jose/f-0000000003.txt": "None"}
    assert {m["owner"] for m in lib.rows.values()} == {"jose"}
    assert not os.path.exists(library_folder(bob))


def test_a_deletion_stops_when_a_file_cannot_be_moved(lib, monkeypatch):
    _mixed_library(lib)

    def refuse(*_args):
        raise PermissionError("read-only")

    monkeypatch.setattr(library_folders.os, "rename", refuse)
    with pytest.raises(RuntimeError):
        lib.purge("josé")
    assert len(lib.files()) == 4 and len(lib.rows) == 3


def test_an_account_restored_from_a_backup_gets_its_files(lib):
    lib.old_file("carol", "a-0000000000.txt", "carol")
    lib.old_file("carol", "scan-0000000001.pdf")
    lib.settle()
    assert len(lib.files()) == 2, "no account has the name, so nothing moves"

    carol = lib.account("carol")
    lib.settle()
    assert set(lib.files()) == {f"{carol}/a-0000000000.txt", f"{carol}/scan-0000000001.pdf"}


def test_nothing_is_decided_while_there_are_no_accounts(lib):
    lib.old_file("carol", "a-0000000000.txt", "carol")
    assert not library_folders.unsettled([])
    assert not (lib.data / "library_folders.json").exists()


# ---- Folders and names ----

def test_callers_without_an_account(lib):
    bob = lib.account("bob")
    folders = [library_folder(bob, "bob"), library_folder("", ""), library_folder("", "internal-tool")]
    assert [os.path.basename(f) for f in folders] == [bob, "local", "internal-tool"]


def test_shown_names(lib):
    from core.auth import Account

    _mixed_library(lib)
    lib.settle()
    uploads = lib.data / "personal_uploads"
    paths = [str(uploads / f) for f in lib.files()] + ["/srv/docs/a.txt"]
    accounts = [Account(lib.id(n), n, True) for n in ("josé", "jose", "bob")]
    assert set(shown_names(paths, accounts).values()) == {
        "josé/f-0000000000.txt", "jose/f-0000000001.txt", "bob/f-0000000002.txt",
        "unassigned/jose/f-0000000003.txt"}


def test_an_upload_first_moves_files_that_waited_for_the_index(lib, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core import account_operations
    from routes import personal_routes

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr("core.auth._DEFAULT_AUTH_MANAGER", lib.auth)
    _mixed_library(lib)
    admin, docs = lib.id("admin"), lib.docs()
    rag = SimpleNamespace(_split_into_chunks=lambda text, chunk_size: [text], add_documents_batch=lambda docs: {"stored_count": len(docs)})
    monkeypatch.setattr(personal_routes, "get_rag_manager", lambda: rag)
    app = FastAPI()
    app.state.auth_manager = lib.auth
    app.include_router(personal_routes.setup_personal_routes(docs, rag, True))

    @app.middleware("http")
    async def sign_in(request, call_next):
        request.state.current_user, request.state.account_id = "admin", admin
        return await call_next(request)

    def upload():
        return client.post("/api/personal/upload", files={"files": ("new.txt", b"new")}).json()

    with TestClient(app) as client:
        # An account that is being renamed or deleted postpones the move only.
        with account_operations.draining_account("bob", timeout=0):
            assert upload()["uploaded"] == ["new.txt"]
        assert "bob/f-0000000002.txt" in lib.files()

        assert upload()["uploaded"] == ["new.txt"]
        listed = client.get("/api/personal").json()["files"]

    names = {f["name"].split("/new-")[0] for f in listed}
    assert {"josé/f-0000000000.txt", "jose/f-0000000001.txt", "unassigned/jose/f-0000000003.txt", "admin"} <= names
    assert len([f for f in lib.files() if f.startswith(f"{admin}/new-")]) == 2
    lib.check_index()
