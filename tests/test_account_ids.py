"""Every account has a permanent ID that a rename keeps and nothing reuses."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import bcrypt
import pytest
from fastapi import HTTPException

import core.auth as auth_module
from core.auth import Account, AuthManager
from src.auth_helpers import request_account_id

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "a-long-password-1"
HASH = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
ID_A = "0b7ab1f8-5a7c-4c6e-9d0e-3f2f1f0f7a11"


@pytest.fixture
def path(tmp_path):
    return tmp_path / "auth.json"


@pytest.fixture
def mgr(path):
    manager = AuthManager(str(path))
    assert manager.create_user("admin", PASSWORD, is_admin=True)
    assert manager.create_user("alice", PASSWORD)
    return manager


def _id(manager, name):
    return manager.account_for_username(name).id


def _write(path, users, **extra):
    path.write_text(json.dumps({"users": users, **extra}))


def _record(**extra):
    return {"password_hash": HASH, "created": 1.0, "is_admin": False, **extra}


# --- identity through an account's life ------------------------------------

def test_lookups_agree_and_are_saved(mgr, path):
    alice = mgr.account_for_username(" Alice ")
    assert alice == Account(id=alice.id, username="alice", active=True)
    assert mgr.account_for_id(alice.id) == alice
    assert _id(mgr, "admin") != alice.id
    assert AuthManager(str(path)).account_for_username("alice") == alice
    for unknown in ("", None, "nobody"):
        assert mgr.account_for_username(unknown) is None
        assert mgr.account_for_id(unknown) is None


def test_rename_keeps_the_id_and_the_old_name_gets_another(mgr):
    original = _id(mgr, "alice")
    assert mgr.rename_user("alice", "bob", "admin")
    assert mgr.account_for_id(original).username == "bob"
    assert mgr.account_for_username("alice") is None
    assert mgr.create_user("alice", PASSWORD)
    assert _id(mgr, "alice") != original


def test_recreated_account_gets_another_id(mgr):
    original = _id(mgr, "alice")
    assert mgr.delete_user("alice", "admin", db=_NoTokens())
    assert mgr.account_for_username("alice") == Account(original, "alice", active=False)
    assert mgr.account_for_id(original).active is False
    assert mgr.finish_delete_user("alice")
    assert mgr.account_for_id(original) is None
    assert mgr.create_user("alice", PASSWORD)
    assert _id(mgr, "alice") != original


@pytest.mark.parametrize("backup", ["none", "whole", "without id"])
def test_restoring_after_a_failed_deletion_keeps_the_id(mgr, path, backup):
    original = mgr.account_for_username("alice")
    record = dict(mgr.users["alice"])
    if backup == "without id":
        record.pop("id")
    assert mgr.delete_user("alice", "admin", db=_NoTokens())
    assert mgr.restore_user("alice", None if backup == "none" else record)
    assert mgr.account_for_username("alice") == original
    assert AuthManager(str(path)).account_for_username("alice") == original


class _NoTokens:
    def query(self, *_):
        return self

    filter = query

    def all(self):
        return []

    def delete(self, **_):
        return 0

    def commit(self):
        pass


# --- existing accounts -----------------------------------------------------

def test_existing_accounts_get_an_id_once_and_keep_everything_else(path):
    users = {"admin": _record(is_admin=True), "alice": _record()}
    _write(path, users, deleting={"gone": _record()}, signup_enabled=True)
    first = AuthManager(str(path))
    ids = [_id(first, name) for name in ("admin", "alice", "gone")]
    assert len(set(ids)) == 3
    saved = json.loads(path.read_text())
    assert [r.pop("id") for r in (*saved["users"].values(), *saved["deleting"].values())] == ids
    assert saved == {"users": users, "deleting": {"gone": _record()}, "signup_enabled": True}
    before = path.read_bytes()
    assert [_id(AuthManager(str(path)), name) for name in ("admin", "alice", "gone")] == ids
    assert path.read_bytes() == before


def test_record_written_by_an_older_process_gets_an_id_on_lookup(mgr, path):
    raw = json.loads(path.read_text())
    raw["users"]["carol"] = _record()
    path.write_text(json.dumps(raw))
    carol = _id(mgr, "carol")
    assert json.loads(path.read_text())["users"]["carol"]["id"] == carol


@pytest.mark.parametrize("legacy", [False, True])
def test_processes_starting_together_agree(path, legacy):
    if legacy:
        path.write_text(json.dumps({"username": "admin", "password_hash": HASH}))
    else:
        _write(path, {"admin": _record(role="admin", is_admin=True), "alice": _record()})
    probe = textwrap.dedent("""
        import sys
        from core.auth import AuthManager
        print("ready", flush=True)
        sys.stdin.readline()
        print(AuthManager(sys.argv[1]).account_for_username("admin").id)
    """)
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", probe, str(path)], cwd=ROOT, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        for _ in range(4)
    ]
    for proc in procs:
        assert proc.stdout.readline() == "ready\n"
    for proc in procs:
        proc.stdin.write("\n")
        proc.stdin.flush()
    seen = {proc.communicate(timeout=60)[0].strip() for proc in procs}
    assert seen == {json.loads(path.read_text())["users"]["admin"]["id"]}


def test_single_user_file_migrated_by_another_process_is_not_migrated_again(path, monkeypatch):
    path.write_text(json.dumps({"username": "admin", "password_hash": HASH}))
    migrate = AuthManager._migrate_single_user
    other = []

    def _after_the_other_process(self):
        monkeypatch.setattr(AuthManager, "_migrate_single_user", migrate)
        other.append(_id(AuthManager(str(path)), "admin"))
        migrate(self)

    monkeypatch.setattr(AuthManager, "_migrate_single_user", _after_the_other_process)
    assert _id(AuthManager(str(path)), "admin") == other[0]


# --- a store that cannot be read or saved ----------------------------------

@pytest.mark.parametrize("broken", [
    "{",
    json.dumps({"users": {"alice": _record(id="not-an-id")}}),
    json.dumps({"users": {"alice": _record(id=ID_A), "bob": _record(id=ID_A)}}),
    json.dumps({"users": {"alice": _record(id=ID_A)}, "deleting": {"bob": _record(id=ID_A)}}),
])
def test_a_broken_file_is_refused_and_left_alone(mgr, path, broken):
    good, alice = path.read_text(), _id(mgr, "alice")
    path.write_text(broken)
    for manager in (mgr, AuthManager(str(path))):
        with pytest.raises(RuntimeError):
            manager.account_for_username("alice")
        with pytest.raises(RuntimeError):
            manager.account_for_id(alice)
    assert path.read_text() == broken
    path.write_text(good)
    assert _id(mgr, "alice") == alice


def test_an_id_that_could_not_be_saved_is_not_used(path, monkeypatch):
    _write(path, {"admin": _record(is_admin=True)})
    before = path.read_bytes()
    write = auth_module._atomic_write_json

    def _full_disk(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(auth_module, "_atomic_write_json", _full_disk)
    stuck = AuthManager(str(path))
    with pytest.raises(OSError):
        stuck.account_for_username("admin")
    # Signing in does not depend on the ID.
    assert stuck.signed_in_account_id("admin", 1.0) is None
    assert stuck.verify_password("admin", PASSWORD)
    assert path.read_bytes() == before

    monkeypatch.setattr(auth_module, "_atomic_write_json", write)
    assert _id(AuthManager(str(path)), "admin") == _id(stuck, "admin")


def test_a_slow_password_change_does_not_bring_a_deleted_account_back(mgr, path, monkeypatch):
    """Hashing takes long enough for another process to replace the account."""
    original = _id(mgr, "alice")
    hash_password = auth_module._hash_password
    other = AuthManager(str(path))

    def _hash_while_the_account_is_replaced(password):
        monkeypatch.setattr(auth_module, "_hash_password", hash_password)
        assert other.delete_user("alice", "admin", db=_NoTokens())
        assert other.finish_delete_user("alice")
        assert other.create_user("alice", "another-password-1")
        return hash_password(password)

    monkeypatch.setattr(auth_module, "_hash_password", _hash_while_the_account_is_replaced)
    assert mgr.change_password("alice", PASSWORD, "new-password-1") is False
    assert _id(mgr, "alice") == _id(other, "alice") != original
    assert mgr.verify_password("alice", "another-password-1")


@pytest.mark.skipif(os.name == "nt", reason="the file lock is POSIX only")
@pytest.mark.parametrize("change", [
    lambda m: m.reset_user_password("alice", "new-password-1", "admin"),
    lambda m: m.change_password("alice", PASSWORD, "new-password-1"),
    lambda m: m.set_privileges("alice", {}),
    lambda m: m.set_admin("alice", True, "admin"),
    lambda m: m.totp_generate_secret("alice"),
    lambda m: m.totp_disable("alice", PASSWORD),
], ids=["reset", "password", "privileges", "admin", "totp secret", "totp off"])
def test_every_account_change_is_saved_under_the_file_lock(mgr, path, monkeypatch, change):
    """Otherwise a process saves over an ID that another one just assigned."""
    import fcntl

    write, saves = auth_module._atomic_write_json, []

    def _write_locked(target, *args, **kwargs):
        if target == str(path):
            with open(f"{path}.lock", "a+b") as handle, pytest.raises(BlockingIOError):
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            saves.append(target)
        return write(target, *args, **kwargs)

    monkeypatch.setattr(auth_module, "_atomic_write_json", _write_locked)
    original = _id(mgr, "alice")
    assert change(mgr)
    assert saves and _id(mgr, "alice") == original


# --- the signed-in request -------------------------------------------------

def test_id_is_only_given_to_the_account_that_signed_in(mgr):
    created = mgr.get_user_created_stamp("alice")
    alice = _id(mgr, "alice")
    assert mgr.signed_in_account_id("alice", created) == alice
    assert mgr.signed_in_account_id("alice") == alice
    assert mgr.signed_in_account_id("alice", created - 1) is None
    assert mgr.signed_in_account_id("nobody") is None
    assert mgr.delete_user("alice", "admin", db=_NoTokens())
    assert mgr.signed_in_account_id("alice") is None


def _request(**state):
    return SimpleNamespace(state=SimpleNamespace(**state))


def test_request_account_id(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    assert request_account_id(_request(current_user="alice", account_id=ID_A)) == ID_A
    assert request_account_id(_request(
        current_user="api", api_token=True, api_token_owner="alice", account_id=ID_A)) == ID_A
    assert request_account_id(_request()) == ""
    assert request_account_id(_request(current_user="internal-tool")) == ""
    with pytest.raises(HTTPException) as refused:
        request_account_id(_request(current_user="alice", account_id=None))
    assert refused.value.status_code == 503
    monkeypatch.setenv("AUTH_ENABLED", "false")
    assert request_account_id(_request()) == ""


def test_the_app_puts_the_id_on_every_kind_of_signed_in_request(tmp_path):
    env = {
        **os.environ,
        "AUTH_ENABLED": "true", "LOCALHOST_BYPASS": "false", "ODYSSEUS_DISABLE_MCP": "1",
        "ODYSSEUS_DATA_DIR": str(tmp_path), "DATABASE_URL": f"sqlite:///{tmp_path / 'app.db'}",
        "CHROMADB_CONNECT_TIMEOUT": "0.01", "CHROMADB_HOST": "127.0.0.1", "CHROMADB_PORT": "9",
        "OPENAI_API_KEY": "", "PYTHONPATH": str(ROOT), "PYTHON_DOTENV_DISABLED": "1",
    }
    probe = textwrap.dedent("""
        import json
        import secrets
        import bcrypt
        from fastapi import Request
        from fastapi.testclient import TestClient
        import app as app_module
        from core.database import ApiToken, SessionLocal, init_db
        from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
        from routes.auth_routes import SESSION_COOKIE
        from src.auth_helpers import request_account_id

        init_db()
        mgr = app_module.auth_manager
        assert mgr.create_user("admin", "a-long-password-1", is_admin=True)
        assert mgr.create_user("alice", "a-long-password-1")
        raw = "ody_" + secrets.token_urlsafe(32)
        with SessionLocal() as db:
            db.add(ApiToken(id="t1", owner="admin", name="t", token_prefix=raw[:8], scopes="chat",
                            token_hash=bcrypt.hashpw(raw.encode(), bcrypt.gensalt(4)).decode()))
            db.commit()

        async def whoami(request: Request):
            return {"id": request_account_id(request)}

        app_module.app.add_api_route("/api/account-id-probe", whoami)
        # Ahead of any catch-all route.
        app_module.app.router.routes.insert(0, app_module.app.router.routes.pop())
        client = TestClient(app_module.app, client=("127.0.0.1", 5000))

        def ask(**headers):
            r = client.get("/api/account-id-probe", headers=headers)
            return r.json().get("id") if r.status_code == 200 else r.status_code

        cookie = mgr.create_session("alice", "a-long-password-1")
        internal = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}
        out = {
            "ids": {n: mgr.account_for_username(n).id for n in ("admin", "alice")},
            "nobody": ask(),
            "cookie": ask(cookie=f"{SESSION_COOKIE}={cookie}"),
            "token": ask(authorization="Bearer " + raw),
            "tool": ask(**internal),
            "tool_for_alice": ask(**internal, **{"X-Odysseus-Owner": "alice"}),
        }
        assert mgr.rename_user("alice", "bob", "admin")
        out["cookie_after_rename"] = ask(cookie=f"{SESSION_COOKIE}={cookie}")
        print("RESULT " + json.dumps(out))
    """)
    done = subprocess.run(
        [sys.executable, "-c", probe], cwd=tmp_path, env=env, text=True, capture_output=True, timeout=180,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(next(line for line in done.stdout.splitlines() if line.startswith("RESULT "))[7:])
    ids = out.pop("ids")
    assert out == {
        "nobody": 401, "cookie": ids["alice"], "token": ids["admin"], "tool": "",
        "tool_for_alice": ids["alice"], "cookie_after_rename": ids["alice"],
    }
