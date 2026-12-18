"""Per-turn workspace savepoints and change sets (src/agent_runtime/savepoints.py).

Every test runs against a throwaway git repository under tmp_path.
"""
import asyncio
import os
import shutil
import subprocess

import pytest

from src.agent_runtime import savepoints as sp

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

SESSION = "sess-1"


def _git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True,
        env={**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
             "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
             "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_NOSYSTEM": "1"},
    ).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / ".gitignore").write_text("ignored.txt\n")
    (root / "a.txt").write_text("one\ntwo\n")
    (root / "keep.txt").write_text("keep\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    settings = {}
    monkeypatch.setattr(sp, "_setting", lambda key, default: settings.get(key, default))
    monkeypatch.setattr(sp, "_ACTIVE", {})
    monkeypatch.setattr(sp, "_LAST_WORKSPACE", {})
    root_settings = settings
    return root, root_settings


def _user_state(root):
    return (
        _git(root, "rev-parse", "HEAD"),
        _git(root, "status", "--porcelain", "--untracked-files=all"),
        _git(root, "branch", "--list"),
        (root / ".git" / "index").read_bytes(),
    )


def _turn(root, turn_id, mutate):
    sp.record_savepoint(str(root), SESSION, turn_id, "start")
    mutate()
    sp.record_savepoint(str(root), SESSION, turn_id, "end")


def test_change_set_lists_added_modified_deleted_and_never_touches_user_state(repo):
    root, _ = repo
    (root / "untracked_before.txt").write_text("u\n")

    def mutate():
        (root / "a.txt").write_text("one\nTWO\nthree\n")
        (root / "keep.txt").unlink()
        (root / "new").mkdir()
        (root / "new" / "b.txt").write_text("b\n")
        (root / "ignored.txt").write_text("secret\n")

    sp.record_savepoint(str(root), SESSION, "t1", "start")
    mutate()
    before = _user_state(root)
    sp.record_savepoint(str(root), SESSION, "t1", "end")
    assert _user_state(root) == before

    cs = sp.changeset(str(root), SESSION, "t1")
    by_path = {f["path"]: f for f in cs["files"]}
    assert set(by_path) == {"a.txt", "keep.txt", "new/b.txt"}
    assert by_path["a.txt"]["status"] == "modified"
    assert (by_path["a.txt"]["additions"], by_path["a.txt"]["deletions"]) == (2, 1)
    assert by_path["keep.txt"]["status"] == "deleted"
    assert by_path["new/b.txt"]["status"] == "added"
    assert cs["summary"] == {"added": 1, "modified": 1, "deleted": 1, "additions": 3, "deletions": 2}
    assert cs["complete"] is True
    # Savepoints live on a private ref only.
    refs = _git(root, "for-each-ref", "--format=%(refname)")
    assert f"refs/odysseus/savepoints/{SESSION}/t1/start" in refs
    assert "refs/heads/main" in refs and len([r for r in refs.split() if r.startswith("refs/heads/")]) == 1
    # Untracked files are captured, ignored ones are not.
    tree = _git(root, "ls-tree", "-r", "--name-only", f"refs/odysseus/savepoints/{SESSION}/t1/start")
    assert "untracked_before.txt" in tree and "ignored.txt" not in tree
    assert "new/b.txt" in sp.changeset_text(cs)


def test_hooks_and_filters_are_disabled(repo, tmp_path):
    root, _ = repo
    marker = tmp_path / "hook-ran"
    hooks = root / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in ("pre-commit", "post-commit", "reference-transaction"):
        hook = hooks / name
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
    _git(root, "config", "filter.boom.clean", f"sh -c 'touch {marker}; cat'")
    (root / ".gitattributes").write_text("*.txt filter=boom\n")
    _turn(root, "t1", lambda: (root / "a.txt").write_text("changed\n"))
    assert not marker.exists()
    blob = _git(root, "rev-parse", f"refs/odysseus/savepoints/{SESSION}/t1/end:a.txt").strip()
    assert _git(root, "cat-file", "blob", blob) == "changed\n"


def test_size_caps_skip_files_and_report_gaps(repo):
    root, settings = repo
    settings["savepoint_max_file_mb"] = 0.01  # ~10 KB
    (root / "big.bin").write_bytes(b"x" * 20000)
    _turn(root, "t1", lambda: (root / "a.txt").write_text("x\n"))
    cs = sp.changeset(str(root), SESSION, "t1")
    assert [f["path"] for f in cs["files"]] == ["a.txt"]
    assert {"path": "big.bin", "reason": "larger than savepoint_max_file_mb"} in cs["unknown"]
    assert cs["complete"] is False
    assert any("not captured" in g["reason"] for g in cs["gaps"])


def test_total_cap_marks_savepoint_incomplete(repo):
    root, settings = repo
    settings["savepoint_max_total_mb"] = 1.0
    settings["savepoint_max_file_mb"] = 2.0
    (root / "huge1.bin").write_bytes(b"y" * 700_000)
    (root / "huge2.bin").write_bytes(b"z" * 700_000)
    info = sp.record_savepoint(str(root), SESSION, "t1", "start")
    assert any("savepoint_max_total_mb" in r for r in info["incomplete"])


def test_undo_and_reapply_round_trip(repo):
    root, _ = repo

    def mutate():
        (root / "a.txt").write_text("agent\n")
        (root / "keep.txt").unlink()
        (root / "made.txt").write_text("made\n")

    _turn(root, "t1", mutate)
    result = sp.undo_turn(str(root), SESSION, "t1")
    assert result["status"] == "applied"
    assert (root / "a.txt").read_text() == "one\ntwo\n"
    assert (root / "keep.txt").read_text() == "keep\n"
    assert not (root / "made.txt").exists()

    again = sp.undo_turn(str(root), SESSION, "t1")
    assert again["status"] == "noop" and len(again["already_in_place"]) == 3

    redo = sp.reapply_turn(str(root), SESSION, "t1")
    assert redo["status"] == "applied"
    assert (root / "a.txt").read_text() == "agent\n"
    assert not (root / "keep.txt").exists()
    assert (root / "made.txt").read_text() == "made\n"


def test_undo_never_overwrites_files_changed_since_and_reports_partial(repo):
    root, _ = repo

    def mutate():
        (root / "a.txt").write_text("agent\n")
        (root / "keep.txt").write_text("agent keep\n")

    _turn(root, "t1", mutate)
    (root / "a.txt").write_text("user edit after the turn\n")
    result = sp.undo_turn(str(root), SESSION, "t1")
    assert result["status"] == "partial"
    assert result["conflicts"] == [{"path": "a.txt", "reason": "file changed after this turn; not overwritten"}]
    assert (root / "a.txt").read_text() == "user edit after the turn\n"
    assert (root / "keep.txt").read_text() == "keep\n"


def test_undo_reports_failed_when_everything_conflicts(repo):
    root, _ = repo
    _turn(root, "t1", lambda: (root / "a.txt").write_text("agent\n"))
    (root / "a.txt").unlink()
    result = sp.undo_turn(str(root), SESSION, "t1")
    assert result["status"] == "failed"
    assert result["conflicts"][0]["path"] == "a.txt"


def test_refuses_during_merge_and_without_end_savepoint(repo):
    root, _ = repo
    sp.record_savepoint(str(root), SESSION, "t1", "start")
    with pytest.raises(sp.SavepointError, match="complete start and end"):
        sp.undo_turn(str(root), SESSION, "t1")
    cs = sp.changeset(str(root), SESSION, "t1")
    assert cs["complete"] is False
    assert any("did not record an end savepoint" in g["reason"] for g in cs["gaps"])
    (root / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n")
    with pytest.raises(sp.SavepointError, match="merge"):
        sp.record_savepoint(str(root), SESSION, "t1", "end")


def test_workspace_subfolder_scopes_capture(repo):
    root, _ = repo
    sub = root / "sub"
    sub.mkdir()
    (sub / "in.txt").write_text("in\n")

    def mutate():
        (sub / "in.txt").write_text("changed\n")
        (root / "a.txt").write_text("outside\n")

    sp.record_savepoint(str(sub), SESSION, "t1", "start")
    mutate()
    sp.record_savepoint(str(sub), SESSION, "t1", "end")
    cs = sp.changeset(str(sub), SESSION, "t1")
    assert [f["path"] for f in cs["files"]] == ["sub/in.txt"]
    assert cs["workspace_prefix"] == "sub"


def test_retention_keeps_newest_turns(repo):
    root, settings = repo
    settings["savepoint_keep_per_session"] = 2
    for turn in ("t1", "t2", "t3"):
        sp.record_savepoint(str(root), SESSION, turn, "start")
    assert [t["turn"] for t in sp.list_turns(str(root), SESSION)] == ["t2", "t3"]


def test_not_a_repo_and_invalid_ids(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(sp.SavepointError, match="not inside a git"):
        sp.record_savepoint(str(plain), SESSION, "t1", "start")
    with pytest.raises(sp.SavepointError, match="invalid turn id"):
        sp.turn_ref(SESSION, "../evil", "start")
    key = sp.session_key("a/b c")
    assert "/" not in key and " " not in key


def test_settings_are_clamped(monkeypatch):
    values = {"savepoint_max_file_mb": -5, "savepoint_keep_per_session": "nan",
              "savepoint_git_timeout_seconds": 1e9, "workspace_savepoints_enabled": "yes"}
    monkeypatch.setattr(sp, "_setting", lambda key, default: values.get(key, default))
    assert sp.max_file_bytes() == int(0.01 * 1024 * 1024)
    assert sp.keep_per_session() == sp.DEFAULT_KEEP_PER_SESSION
    assert sp.git_timeout_seconds() == 3600.0
    assert sp.savepoints_enabled() is True


def test_turn_hook_is_off_by_default_and_records_when_enabled(repo):
    root, settings = repo

    async def run_turn():
        handle = await sp.begin_agent_turn({"session_id": SESSION, "workspace": str(root)})
        if handle is not None:
            (root / "a.txt").write_text("hooked\n")
            assert "a.txt" in await sp.live_changeset_text_async(SESSION)
        future = sp.end_agent_turn(handle)
        if future is not None:
            future.result()
        return handle

    assert asyncio.run(run_turn()) is None
    assert sp.list_turns(str(root), SESSION) == []

    settings["workspace_savepoints_enabled"] = True
    handle = asyncio.run(run_turn())
    assert handle is not None
    turns = sp.list_turns(str(root), SESSION)
    assert turns == [{"turn": handle.turn_id, "has_start": True, "has_end": True}]
    assert sp.remembered_workspace(SESSION) == str(root)
    assert [f["path"] for f in sp.changeset(str(root), SESSION, handle.turn_id)["files"]] == ["a.txt"]


def test_turn_hook_skips_bridged_and_host_shell_turns(repo):
    root, settings = repo
    settings["workspace_savepoints_enabled"] = True
    kwargs = {"session_id": SESSION, "workspace": str(root)}
    assert asyncio.run(sp.begin_agent_turn(kwargs, bridged=True)) is None
    host = dict(kwargs, client_runtime_context={"host_shell_bridge": {"url": "http://127.0.0.1:1"}})
    assert asyncio.run(sp.begin_agent_turn(host)) is None
    assert sp.list_turns(str(root), SESSION) == []


def _routes(monkeypatch, session, *, privileged=True):
    from types import SimpleNamespace
    from fastapi import APIRouter
    import routes.session_routes as routes

    monkeypatch.setattr(routes, "_verify_session_owner", lambda *args: None)
    monkeypatch.setattr(routes, "effective_user", lambda request: "owner")
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda owner: privileged)
    monkeypatch.setattr("src.tool_execution.vet_workspace", lambda path: path)
    monkeypatch.setattr("src.agent_runs.is_active", lambda sid: False)
    monkeypatch.setattr(routes, "router", APIRouter(prefix="/api"))
    router = routes.setup_session_routes(SimpleNamespace(get_session=lambda sid: session), {})
    return {(sorted(r.methods)[0], r.path): r.endpoint for r in router.routes}


def test_routes_list_changes_and_undo_through_session_cwd(repo, monkeypatch):
    from types import SimpleNamespace

    root, _ = repo
    _turn(root, "t1", lambda: (root / "a.txt").write_text("agent\n"))
    endpoints = _routes(monkeypatch, SimpleNamespace(cwd=str(root)))
    request = SimpleNamespace()
    base = "/api/session/{session_id}/savepoints"

    listed = asyncio.run(endpoints[("GET", base)](request, SESSION, workspace=None))
    assert listed["turns"] == [{"turn": "t1", "has_start": True, "has_end": True}]
    cs = asyncio.run(endpoints[("GET", base + "/{turn_id}/changes")](request, SESSION, "t1", workspace=None))
    assert [f["path"] for f in cs["files"]] == ["a.txt"]
    undone = asyncio.run(endpoints[("POST", base + "/{turn_id}/undo")](request, SESSION, "t1", workspace=None))
    assert undone["status"] == "applied" and (root / "a.txt").read_text() == "one\ntwo\n"
    redone = asyncio.run(endpoints[("POST", base + "/{turn_id}/reapply")](request, SESSION, "t1", workspace=None))
    assert redone["status"] == "applied" and (root / "a.txt").read_text() == "agent\n"


def test_routes_require_privilege_and_map_errors(repo, monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException

    root, _ = repo
    base = "/api/session/{session_id}/savepoints"
    endpoints = _routes(monkeypatch, SimpleNamespace(cwd=str(root)), privileged=False)
    with pytest.raises(HTTPException) as denied:
        asyncio.run(endpoints[("GET", base)](SimpleNamespace(), SESSION, workspace=None))
    assert denied.value.status_code == 403

    endpoints = _routes(monkeypatch, SimpleNamespace(cwd=str(root)))
    with pytest.raises(HTTPException) as missing:
        asyncio.run(endpoints[("GET", base + "/{turn_id}/changes")](SimpleNamespace(), SESSION, "nope", workspace=None))
    assert missing.value.status_code == 409
