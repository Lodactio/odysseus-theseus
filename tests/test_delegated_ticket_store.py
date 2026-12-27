"""Cross-process, concurrency, and adversarial tamper tests for DelegatedTicketStore (#261).

Uses real isolated subprocesses sharing one SQLite database and ``.app_key`` under
``ODYSSEUS_DATA_DIR`` (zero ``sleep`` calls).
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.database import DelegatedAuthorityTicket
from src.agent_runtime.authority import OperationGrant, RequestAuthority
from src.delegated_ticket_store import DEFAULT_MAX_DELEGATED_TICKETS, DelegatedTicketStore
from src.secret_storage import reset_cached_key

_REPO_ROOT = str(Path(__file__).resolve().parents[1])


def _make_isolated_store(tmp_path: Path, *, max_tickets: int = DEFAULT_MAX_DELEGATED_TICKETS):
    db_file = tmp_path / "tickets.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 30.0},
    )
    factory = sessionmaker(bind=engine)
    store = DelegatedTicketStore(factory, max_tickets=max_tickets)
    return store, db_file, engine


def _grant_authority(owner: str = "alice", session_id: str = "s1", tools: tuple[str, ...] = ("web_search",)) -> RequestAuthority:
    return RequestAuthority(
        request_id="req-sqlite-test",
        owner=owner,
        session_id=session_id,
        workspace="",
        grants=tuple(OperationGrant(t) for t in tools),
        denied=frozenset({"bash"}),
        block_all=False,
        disable_mcp=True,
        inherited=True,
        owner_created=123.5,
    )


def _subproc_env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["ODYSSEUS_DATA_DIR"] = str(data_dir)
    env["DATABASE_URL"] = f"sqlite:///{data_dir / 'app.db'}"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def test_round_trip_fidelity_and_no_plaintext_token_in_sqlite(tmp_path: Path):
    store, db_file, engine = _make_isolated_store(tmp_path)
    try:
        origin = _grant_authority(tools=("web_search",))
        ticket = store.issue(origin, owner="alice", session_id="s1", ttl_seconds=60.0)

        con = sqlite3.connect(str(db_file))
        try:
            row = con.execute(
                "SELECT ticket_hash, owner, session_id, expires_at_ms, payload FROM delegated_authority_tickets"
            ).fetchone()
        finally:
            con.close()

        assert row is not None
        assert ticket not in " ".join(str(x) for x in row)
        assert row[4].startswith("enc:")
        assert row[1] == "alice"
        assert row[2] == "s1"

        consumed = store.consume(
            ticket,
            owner="alice",
            session_id="s1",
            owner_created_lookup=lambda _o: 123.5,
        )
        assert consumed is not None
        assert consumed.inherited is True
        assert consumed.owner == "alice"
        assert consumed.session_id == "s1"
        assert consumed.disable_mcp is True
        assert consumed.denied == frozenset({"bash"})
        assert [g.tool for g in consumed.grants] == ["web_search"]
        assert consumed.owner_created == 123.5
        assert store.count() == 0
    finally:
        engine.dispose()


def test_cross_process_issue_consume_replay_and_revoke(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    env = _subproc_env(data_dir)

    issue_code = (
        "import json\n"
        "from unittest.mock import patch\n"
        "from src.agent_runtime.authority import OperationGrant, RequestAuthority, issue_delegated_authority_ticket\n"
        "auth = RequestAuthority(request_id='xp-1', owner='alice', session_id='', workspace='', "
        "grants=(OperationGrant('web_search'),), owner_created=50.0)\n"
        "with patch('src.agent_runtime.authority._owner_created', return_value=50.0):\n"
        "    t1 = issue_delegated_authority_ticket(auth, target_session_id='s-xp')\n"
        "    t2 = issue_delegated_authority_ticket(auth, target_session_id='s-xp')\n"
        "print(json.dumps({'t1': t1, 't2': t2}))\n"
    )
    p_issue = subprocess.run([sys.executable, "-c", issue_code], cwd=_REPO_ROOT, env=env, capture_output=True, text=True, timeout=15.0)
    assert p_issue.returncode == 0, f"stderr={p_issue.stderr}"
    issued = json.loads(p_issue.stdout.strip())

    # Process B consumes t1 successfully and revokes t2 idempotently.
    consume_code = (
        "import json, sys\n"
        "from unittest.mock import patch\n"
        "from src.agent_runtime.authority import consume_delegated_authority_ticket, revoke_delegated_authority_ticket\n"
        "t1, t2 = sys.argv[1], sys.argv[2]\n"
        "with patch('src.agent_runtime.authority._owner_created', return_value=50.0):\n"
        "    got = consume_delegated_authority_ticket(t1, owner='alice', session_id='s-xp')\n"
        "    rev1 = revoke_delegated_authority_ticket(t2)\n"
        "    rev2 = revoke_delegated_authority_ticket(t2)\n"
        "print(json.dumps({'ok': got is not None and got.inherited and [g.tool for g in got.grants] == ['web_search'], 'rev1': rev1, 'rev2': rev2}))\n"
    )
    p_consume = subprocess.run(
        [sys.executable, "-c", consume_code, issued["t1"], issued["t2"]],
        cwd=_REPO_ROOT, env=env, capture_output=True, text=True, timeout=15.0,
    )
    assert p_consume.returncode == 0, f"stderr={p_consume.stderr}"
    res_b = json.loads(p_consume.stdout.strip())
    assert res_b == {"ok": True, "rev1": True, "rev2": False}

    # Process C attempts replay of both t1 and t2 — both fail closed.
    replay_code = (
        "import json, sys\n"
        "from unittest.mock import patch\n"
        "from src.agent_runtime.authority import consume_delegated_authority_ticket, count_delegated_authority_tickets\n"
        "t1, t2 = sys.argv[1], sys.argv[2]\n"
        "with patch('src.agent_runtime.authority._owner_created', return_value=50.0):\n"
        "    r1 = consume_delegated_authority_ticket(t1, owner='alice', session_id='s-xp')\n"
        "    r2 = consume_delegated_authority_ticket(t2, owner='alice', session_id='s-xp')\n"
        "print(json.dumps({'r1': r1 is not None, 'r2': r2 is not None, 'count': count_delegated_authority_tickets()}))\n"
    )
    p_replay = subprocess.run(
        [sys.executable, "-c", replay_code, issued["t1"], issued["t2"]],
        cwd=_REPO_ROOT, env=env, capture_output=True, text=True, timeout=15.0,
    )
    assert p_replay.returncode == 0, f"stderr={p_replay.stderr}"
    assert json.loads(p_replay.stdout.strip()) == {"r1": False, "r2": False, "count": 0}


def test_cross_process_concurrent_consume_allows_exactly_one_winner(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    env = _subproc_env(data_dir)

    issue_code = (
        "from src.agent_runtime.authority import OperationGrant, RequestAuthority, issue_delegated_authority_ticket\n"
        "auth = RequestAuthority(request_id='xp-race', owner='alice', session_id='', workspace='', "
        "grants=(OperationGrant('web_search'),), owner_created=77.0)\n"
        "print(issue_delegated_authority_ticket(auth, target_session_id='s-race'))\n"
    )
    p_issue = subprocess.run([sys.executable, "-c", issue_code], cwd=_REPO_ROOT, env=env, capture_output=True, text=True, timeout=15.0)
    assert p_issue.returncode == 0, f"stderr={p_issue.stderr}"
    ticket = p_issue.stdout.strip()

    # Spawn 8 concurrent processes synchronized via a pipe release byte so they contend simultaneously.
    worker_code = (
        "import json, sys\n"
        "from unittest.mock import patch\n"
        "from src.agent_runtime.authority import consume_delegated_authority_ticket\n"
        "ticket = sys.argv[1]\n"
        "sys.stdout.write('R\\n'); sys.stdout.flush()\n"
        "sys.stdin.readline()\n"
        "with patch('src.agent_runtime.authority._owner_created', return_value=77.0):\n"
        "    got = consume_delegated_authority_ticket(ticket, owner='alice', session_id='s-race')\n"
        "sys.stdout.write(json.dumps({'won': got is not None}) + '\\n'); sys.stdout.flush()\n"
    )
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", worker_code, ticket],
            cwd=_REPO_ROOT, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for _ in range(8)
    ]
    try:
        for w in workers:
            assert w.stdout is not None
            ready = w.stdout.readline().strip()
            assert ready == "R", f"worker failed to ready: {w.stderr.read() if w.stderr else ''}"
        # Release all 8 workers together.
        for w in workers:
            assert w.stdin is not None
            w.stdin.write("GO\n")
            w.stdin.flush()
        results = []
        for w in workers:
            out, err = w.communicate(timeout=15.0)
            assert w.returncode == 0, f"worker stderr={err}"
            results.append(json.loads(out.strip()))
    finally:
        for w in workers:
            if w.poll() is None:
                w.kill()

    assert sum(1 for r in results if r["won"]) == 1, f"expected 1 winner, got {results}"


def test_adversarial_sqlite_row_tampering_fails_closed_and_deletes_row(tmp_path: Path):
    store, db_file, engine = _make_isolated_store(tmp_path)
    try:
        def _tamper(sql: str, params: tuple = ()) -> None:
            con = sqlite3.connect(str(db_file))
            try:
                con.execute(sql, params)
                con.commit()
            finally:
                con.close()

        origin = _grant_authority()

        # 1. Mutate owner column
        t_owner = store.issue(origin, owner="alice", session_id="s1")
        _tamper("UPDATE delegated_authority_tickets SET owner = 'bob'")
        assert store.consume(t_owner, owner="bob", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None
        assert store.count() == 0

        # 2. Mutate session_id column
        t_sess = store.issue(origin, owner="alice", session_id="s1")
        _tamper("UPDATE delegated_authority_tickets SET session_id = 's-other'")
        assert store.consume(t_sess, owner="alice", session_id="s-other", owner_created_lookup=lambda _o: 123.5) is None
        assert store.count() == 0

        # 3. Extend expires_at_ms column past real expiry (envelope mismatch!)
        t_exp = store.issue(origin, owner="alice", session_id="s1", ttl_seconds=1.0)
        future_ms = int((time.time() + 3600) * 1000)
        _tamper("UPDATE delegated_authority_tickets SET expires_at_ms = ?", (future_ms,))
        assert store.consume(t_exp, owner="alice", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None
        assert store.count() == 0

        # 4. Flip a byte in ciphertext payload
        t_flip = store.issue(origin, owner="alice", session_id="s1")
        con = sqlite3.connect(str(db_file))
        raw_payload = con.execute("SELECT payload FROM delegated_authority_tickets").fetchone()[0]
        con.close()
        flipped = raw_payload[:-2] + ("A" if raw_payload[-2] != "A" else "B") + raw_payload[-1]
        _tamper("UPDATE delegated_authority_tickets SET payload = ?", (flipped,))
        assert store.consume(t_flip, owner="alice", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None
        assert store.count() == 0

        # 5. Swap payload from ticket A into ticket B's row (ticket_hash mismatch!)
        from src.delegated_ticket_store import _hash_ticket
        t_a = store.issue(origin, owner="alice", session_id="s1")
        t_b = store.issue(origin, owner="alice", session_id="s1")
        con = sqlite3.connect(str(db_file))
        payload_a = con.execute(
            "SELECT payload FROM delegated_authority_tickets WHERE ticket_hash = ?",
            (_hash_ticket(t_a),),
        ).fetchone()[0]
        con.close()
        _tamper(
            "UPDATE delegated_authority_tickets SET payload = ? WHERE ticket_hash = ?",
            (payload_a, _hash_ticket(t_b)),
        )
        assert store.consume(t_a, owner="alice", session_id="s1", owner_created_lookup=lambda _o: 123.5) is not None
        assert store.consume(t_b, owner="alice", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None
        assert store.count() == 0

        # 6. Raw plaintext JSON with ALL matching envelope fields + escalated bash grant (must reject!)
        t_plain = store.issue(origin, owner="alice", session_id="s1")
        plain_hash = _hash_ticket(t_plain)
        con = sqlite3.connect(str(db_file))
        plain_exp = con.execute(
            "SELECT expires_at_ms FROM delegated_authority_tickets WHERE ticket_hash = ?",
            (plain_hash,),
        ).fetchone()[0]
        con.close()
        escalated = RequestAuthority(
            request_id="req-escalated",
            owner="alice",
            session_id="s1",
            workspace="",
            grants=(OperationGrant("bash"),),
            inherited=True,
            owner_created=123.5,
        )
        fake_json = json.dumps({
            "v": 1,
            "ticket_hash": plain_hash,
            "owner": "alice",
            "session_id": "s1",
            "expires_at_ms": plain_exp,
            "authority": escalated.to_dict(),
        })
        _tamper(
            "UPDATE delegated_authority_tickets SET payload = ? WHERE ticket_hash = ?",
            (fake_json, plain_hash),
        )
        assert store.consume(t_plain, owner="alice", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None
        assert store.count() == 0

        # 7. Validly sealed envelope with inherited=False must fail closed and delete row
        from src.secret_storage import encrypt_json
        t_inh = store.issue(origin, owner="alice", session_id="s1")
        inh_hash = _hash_ticket(t_inh)
        con = sqlite3.connect(str(db_file))
        inh_exp = con.execute(
            "SELECT expires_at_ms FROM delegated_authority_tickets WHERE ticket_hash = ?",
            (inh_hash,),
        ).fetchone()[0]
        con.close()
        non_inherited = RequestAuthority(
            request_id="req-non-inh",
            owner="alice",
            session_id="s1",
            workspace="",
            grants=(OperationGrant("web_search"),),
            inherited=False,
            owner_created=123.5,
        )
        sealed_bad = encrypt_json({
            "v": 1,
            "ticket_hash": inh_hash,
            "owner": "alice",
            "session_id": "s1",
            "expires_at_ms": inh_exp,
            "authority": non_inherited.to_dict(),
        })
        _tamper(
            "UPDATE delegated_authority_tickets SET payload = ? WHERE ticket_hash = ?",
            (sealed_bad, inh_hash),
        )
        assert store.consume(t_inh, owner="alice", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None
        assert store.count() == 0
    finally:
        engine.dispose()


def test_expires_at_ms_compiles_as_bigint_on_postgresql():
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateTable

    ddl = str(CreateTable(DelegatedAuthorityTicket.__table__).compile(dialect=postgresql.dialect()))
    assert "expires_at_ms BIGINT NOT NULL" in ddl


def test_missing_or_rotated_key_fails_closed_and_deletes_row(tmp_path: Path):
    data_a = tmp_path / "key_a"
    data_b = tmp_path / "key_b"
    data_a.mkdir()
    data_b.mkdir()
    env_a = _subproc_env(data_a)
    env_b = _subproc_env(data_b)
    # Point both processes at the same DB file but different .app_key dirs.
    shared_db = f"sqlite:///{tmp_path / 'shared.db'}"
    env_a["DATABASE_URL"] = shared_db
    env_b["DATABASE_URL"] = shared_db

    issue_code = (
        "from src.agent_runtime.authority import OperationGrant, RequestAuthority, issue_delegated_authority_ticket\n"
        "auth = RequestAuthority(request_id='k1', owner='alice', session_id='', workspace='', "
        "grants=(OperationGrant('web_search'),), owner_created=1.0)\n"
        "print(issue_delegated_authority_ticket(auth, target_session_id='s1'))\n"
    )
    p1 = subprocess.run([sys.executable, "-c", issue_code], cwd=_REPO_ROOT, env=env_a, capture_output=True, text=True, timeout=15.0)
    assert p1.returncode == 0, f"stderr={p1.stderr}"
    ticket = p1.stdout.strip()

    # Different/missing key must fail closed and delete the row.
    consume_code = (
        "import json, sys\n"
        "from unittest.mock import patch\n"
        "from src.agent_runtime.authority import consume_delegated_authority_ticket, count_delegated_authority_tickets\n"
        "with patch('src.agent_runtime.authority._owner_created', return_value=1.0):\n"
        "    got = consume_delegated_authority_ticket(sys.argv[1], owner='alice', session_id='s1')\n"
        "print(json.dumps({'got_is_none': got is None, 'count': count_delegated_authority_tickets()}))\n"
    )
    p2 = subprocess.run([sys.executable, "-c", consume_code, ticket], cwd=_REPO_ROOT, env=env_b, capture_output=True, text=True, timeout=15.0)
    assert p2.returncode == 0, f"stderr={p2.stderr}"
    assert json.loads(p2.stdout.strip()) == {"got_is_none": True, "count": 0}


def test_cross_process_concurrent_issue_enforces_capacity_strictly(tmp_path: Path):
    data_dir = tmp_path / "cap_data"
    data_dir.mkdir()
    env = _subproc_env(data_dir)
    # Pre-initialize DB + .app_key so all 8 workers race purely on issue().
    init_code = "from src.agent_runtime.authority import count_delegated_authority_tickets; print(count_delegated_authority_tickets())"
    p_init = subprocess.run([sys.executable, "-c", init_code], cwd=_REPO_ROOT, env=env, capture_output=True, text=True, timeout=15.0)
    assert p_init.returncode == 0, f"stderr={p_init.stderr}"

    worker_code = (
        "import json, sys\n"
        "from src.agent_runtime.authority import OperationGrant, RequestAuthority\n"
        "from src.delegated_ticket_store import DelegatedTicketStore\n"
        "store = DelegatedTicketStore(max_tickets=2)\n"
        "auth = RequestAuthority(request_id='cap-race', owner='alice', session_id='s1', workspace='', "
        "grants=(OperationGrant('web_search'),), inherited=True, owner_created=1.0)\n"
        "sys.stdout.write('R\\n'); sys.stdout.flush()\n"
        "sys.stdin.readline()\n"
        "try:\n"
        "    store.issue(auth, owner='alice', session_id='s1', ttl_seconds=60.0)\n"
        "    sys.stdout.write(json.dumps({'ok': True}) + '\\n')\n"
        "except RuntimeError:\n"
        "    sys.stdout.write(json.dumps({'ok': False}) + '\\n')\n"
        "sys.stdout.flush()\n"
    )
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", worker_code],
            cwd=_REPO_ROOT, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for _ in range(8)
    ]
    try:
        for w in workers:
            assert w.stdout is not None and w.stdout.readline().strip() == "R"
        for w in workers:
            assert w.stdin is not None
            w.stdin.write("GO\n")
            w.stdin.flush()
        results = []
        for w in workers:
            out, err = w.communicate(timeout=15.0)
            assert w.returncode == 0, f"stderr={err}"
            results.append(json.loads(out.strip()))
    finally:
        for w in workers:
            if w.poll() is None:
                w.kill()

    assert sum(1 for r in results if r["ok"]) == 2, f"expected 2 winners, got {results}"


def test_fail_closed_and_destructive_mismatch_and_capacity_pruning(tmp_path: Path):
    store, db_file, engine = _make_isolated_store(tmp_path, max_tickets=5)
    try:
        origin = _grant_authority()

        # Missing / blank / unknown
        assert store.consume("", owner="alice", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None
        assert store.consume("does-not-exist", owner="alice", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None

        # Wrong owner destructively consumes ticket so valid follow-up fails too
        t_mismatch = store.issue(origin, owner="alice", session_id="s1")
        assert store.consume(t_mismatch, owner="bob", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None
        assert store.consume(t_mismatch, owner="alice", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None

        # Revoked / rotated account generation fails closed
        t_rev = store.issue(origin, owner="alice", session_id="s1")
        assert store.consume(t_rev, owner="alice", session_id="s1", owner_created_lookup=lambda _o: 999.0) is None
        t_none = store.issue(origin, owner="alice", session_id="s1")
        assert store.consume(t_none, owner="alice", session_id="s1", owner_created_lookup=lambda _o: None) is None

        # Wall-clock expiry via time.time()
        t_ttl = store.issue(origin, owner="alice", session_id="s1", ttl_seconds=1.0)
        with patch("src.delegated_ticket_store.time.time", return_value=time.time() + 10.0):
            assert store.consume(t_ttl, owner="alice", session_id="s1", owner_created_lookup=lambda _o: 123.5) is None

        # Capacity bound (max_tickets=5) + expired purge before rejection
        for _ in range(5):
            store.issue(origin, owner="alice", session_id="s1", ttl_seconds=60.0)
        with pytest.raises(RuntimeError, match="capacity exceeded"):
            store.issue(origin, owner="alice", session_id="s1", ttl_seconds=60.0)

        # Expire exactly 1 row in SQLite and verify the next issue() purges it and succeeds.
        con = sqlite3.connect(str(db_file))
        try:
            one_hash = con.execute("SELECT ticket_hash FROM delegated_authority_tickets LIMIT 1").fetchone()[0]
            con.execute(
                "UPDATE delegated_authority_tickets SET expires_at_ms = ? WHERE ticket_hash = ?",
                (int((time.time() - 5) * 1000), one_hash),
            )
            con.commit()
        finally:
            con.close()

        minted = store.issue(origin, owner="alice", session_id="s1", ttl_seconds=60.0)
        assert minted
        assert store.count() == 5
    finally:
        engine.dispose()
