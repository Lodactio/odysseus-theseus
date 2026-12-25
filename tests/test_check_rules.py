"""Behaviour of scripts/check_rules.py on small fixture repositories."""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

import pytest

from scripts import check_rules as cr


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")


def _files(findings: list[cr.Finding]) -> list[tuple[str, int]]:
    return sorted((f.file, f.line) for f in findings)


# --- test hygiene -----------------------------------------------------------


def test_real_sleep_counts_real_waits_and_skips_yields_and_markers(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_a.py", """\
        import time
        from time import sleep

        def test_x():
            time.sleep(0.5)
            sleep(1)
            time.sleep(0)
            # real-wait: exercises the OS timer
            time.sleep(0.1)
            asyncio.sleep(1)
        """)
    assert _files(cr.scan_real_sleep(tmp_path)) == [("tests/test_a.py", 5), ("tests/test_a.py", 6)]


def test_marker_without_reason_does_not_excuse(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_a.py", "import time\ntime.sleep(1)  # real-wait:\n")
    assert len(cr.scan_real_sleep(tmp_path)) == 1


def test_sys_modules_patch_counts_uncontrolled_writes_only(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_a.py", """\
        import sys
        from unittest.mock import patch

        sys.modules["x"] = object()
        del sys.modules["x"]
        sys.modules.pop("y", None)

        def test_ok(monkeypatch):
            monkeypatch.setitem(sys.modules, "z", object())
            with patch.dict(sys.modules, {"w": object()}):
                pass
            assert "x" not in sys.modules
        """)
    assert _files(cr.scan_sys_modules_patch(tmp_path)) == [
        ("tests/test_a.py", 4), ("tests/test_a.py", 5), ("tests/test_a.py", 6),
    ]


def test_source_read_follows_names_and_skips_temp_paths(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_a.py", """\
        import inspect
        from pathlib import Path

        ROOT = Path(__file__).parents[1]
        SRC = ROOT / "src" / "agent_loop.py"

        def test_reads(tmp_path):
            SRC.read_text()
            open("static/app.js").read()
            inspect.getsource(test_reads)
            (tmp_path / "src/x.py").read_text()
            Path("data.json").read_text()
            # source-read: licence header contract
            (ROOT / "static/lib/x.js").read_text()
        """)
    assert _files(cr.scan_source_read(tmp_path)) == [
        ("tests/test_a.py", 8), ("tests/test_a.py", 9), ("tests/test_a.py", 10),
    ]


def test_kill_by_name_is_strict(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_a.py", """\
        import subprocess
        subprocess.run(["p" "kill", "-f", "uvicorn"])
        subprocess.run("task" "kill /F /IM python.exe", shell=True)
        subprocess.run(["kill", "1234"])
        """)
    assert _files(cr.scan_kill_by_name(tmp_path)) == [("tests/test_a.py", 2), ("tests/test_a.py", 3)]


# --- route privilege ----------------------------------------------------------


ROUTES = """\
    from fastapi import APIRouter, Depends, Request

    router = APIRouter()
    admin_router = APIRouter(dependencies=[Depends(require_admin)])

    def _owned(request, item_id):
        user = get_current_user(request)
        return user

    @router.get("/open")
    def open_route():
        return {}

    @router.get("/dep")
    def dep_route(user=Depends(require_user)):
        return {}

    @router.post("/body")
    async def body_route(request: Request):
        require_privilege(request, "tools")

    @router.get("/helper/{item_id}")
    def helper_route(request: Request, item_id: str):
        return _owned(request, item_id)

    @router.get("/state")
    def state_route(request: Request):
        if not getattr(request.state, "api_token", False):
            raise ValueError

    @router.get("/decorator", dependencies=[Depends(require_admin)])
    def decorator_route():
        return {}

    @admin_router.delete("/all")
    def admin_route():
        return {}

    @router.get("/public")
    def public_route():
        return {}

    @router.get("/not-a-guard")
    def launch_route():
        require_launch()
    """


def test_route_privilege_detects_guards(tmp_path: Path) -> None:
    _write(tmp_path, "routes/x_routes.py", ROUTES)
    routes = {r.function: r.guarded for r in cr._collect_routes(tmp_path)}
    assert routes == {
        "open_route": False,
        "dep_route": True,
        "body_route": True,
        "helper_route": True,
        "state_route": True,
        "decorator_route": True,
        "admin_route": True,
        "public_route": False,
        "launch_route": False,
    }


def test_public_allowlist_excuses_route_and_rejects_stale_or_unjustified(tmp_path: Path) -> None:
    _write(tmp_path, "routes/x_routes.py", ROUTES)
    _write(tmp_path, cr.PUBLIC_ROUTES_PATH, json.dumps({"routes": [
        {"file": "routes/x_routes.py", "function": "public_route", "reason": "health probe"},
        {"file": "routes/x_routes.py", "function": "dep_route", "reason": "guarded anyway"},
        {"file": "routes/x_routes.py", "function": "open_route", "reason": ""},
    ]}))
    cr._ROUTE_CACHE.clear()
    flagged = {f.message.split("(")[1].split(")")[0] for f in cr.scan_route_privilege(tmp_path)}
    assert flagged == {"launch_route"}
    problems = [f.message for f in cr.scan_public_route_allowlist(tmp_path)]
    assert len(problems) == 2
    assert any("dep_route matches no unguarded route" in p for p in problems)
    assert any("open_route has no reason" in p for p in problems)


# --- mail boundary ------------------------------------------------------------


def test_direct_mail_finds_connections_tables_and_server_imports(tmp_path: Path) -> None:
    _write(tmp_path, "routes/a.py", """\
        import imaplib
        from src.mail import interface as mail
        from src.mail.server import connections
        import src.mail.server.accounts
        from core.database import EmailAccount, Note

        def f(db):
            db.query(database.EmailAccount)
            run(open_imap4, 1)
            db.execute(f"SELECT uid FROM email_message_index WHERE {x}")
            db.execute("DELETE FROM scheduled_emails")
            db.execute("SELECT summary FROM email_summaries")
            mail.list_folders(caller)
            return "scheduled_emails.db"
        """)
    _write(tmp_path, "scripts/tool", "#!/usr/bin/env python3\nfrom smtplib import SMTP_SSL\n")
    _write(tmp_path, "src/mail/interface.py", "from src.mail.server import connections\n")
    _write(tmp_path, "src/mail/server/connections.py", "import imaplib\nimaplib.IMAP4('host')\n")
    _write(tmp_path, "src/x.py", "from src.mail import server\n")
    assert _files(cr.scan_direct_mail(tmp_path)) == [
        ("routes/a.py", 1), ("routes/a.py", 3), ("routes/a.py", 4), ("routes/a.py", 5), ("routes/a.py", 8),
        ("routes/a.py", 9), ("routes/a.py", 10), ("routes/a.py", 11), ("scripts/tool", 2), ("src/x.py", 1),
    ]


def test_direct_mail_has_no_allowance(tmp_path: Path) -> None:
    _write(tmp_path, "routes/a.py", "import smtplib\n")
    assert cr.main(["--rule", "mail_direct_access"], root=tmp_path) == 1


def test_a_new_rule_takes_its_first_allowance_from_the_base_commit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wall = 'PROMPT = """' + "You are a careful assistant. Always answer in full sentences.\n" * 40 + '"""\n'
    _write(tmp_path, "src/a.py", wall)
    cr.write_baseline(tmp_path, {"test_real_sleep": {}})
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    args = ["--rule", "inline_prompt"]
    assert cr.main([*args, "--init-baseline"], root=tmp_path) == 0
    assert cr.main([*args, "--base-ref", "HEAD"], root=tmp_path) == 0
    _write(tmp_path, "src/a.py", wall + wall.replace("PROMPT", "PROMPT2"))
    _write(tmp_path, "src/b.py", wall)
    assert cr.main([*args, "--init-baseline"], root=tmp_path) == 0
    assert cr.main([*args, "--base-ref", "HEAD"], root=tmp_path) == 1
    out = capsys.readouterr().out
    assert "src/a.py: 2 > 1" in out and "src/b.py: 1 > 0" in out


# --- ratchet and baseline -----------------------------------------------------


def _sleep_rule() -> list[cr.Rule]:
    return [r for r in cr.RULES if r.id == "test_real_sleep"]


def _baseline(counts: dict[str, int]) -> cr.Baseline:
    return {"test_real_sleep": counts}


def test_ratchet_passes_at_baseline_and_fails_above(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_a.py", "import time\ntime.sleep(1)\ntime.sleep(2)\n")
    assert cr.evaluate(tmp_path, _sleep_rule(), _baseline({"tests/test_a.py": 2}), None).ok
    report = cr.evaluate(tmp_path, _sleep_rule(), _baseline({"tests/test_a.py": 1}), None)
    assert report.increases == [("test_real_sleep", "tests/test_a.py", 2, 1)]


def test_new_file_has_zero_allowance(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_new.py", "import time\ntime.sleep(1)\n")
    report = cr.evaluate(tmp_path, _sleep_rule(), _baseline({}), None)
    assert report.increases == [("test_real_sleep", "tests/test_new.py", 1, 0)]


def test_decrease_fails_until_baseline_is_tightened(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_a.py", "import time\ntime.sleep(1)\n")
    report = cr.evaluate(tmp_path, _sleep_rule(), _baseline({"tests/test_a.py": 3, "tests/gone.py": 1}), None)
    assert not report.ok
    assert sorted(report.decreases) == [
        ("test_real_sleep", "tests/gone.py", 0, 1),
        ("test_real_sleep", "tests/test_a.py", 1, 3),
    ]


def test_trusted_baseline_caps_a_raised_local_baseline(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_a.py", "import time\ntime.sleep(1)\ntime.sleep(2)\n")
    raised = _baseline({"tests/test_a.py": 2})
    trusted = _baseline({"tests/test_a.py": 1})
    report = cr.evaluate(tmp_path, _sleep_rule(), raised, trusted)
    assert report.increases == [("test_real_sleep", "tests/test_a.py", 2, 1)]


def test_update_baseline_lowers_and_refuses_increases(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, "tests/test_a.py", "import time\ntime.sleep(1)\n")
    cr.write_baseline(tmp_path, _baseline({"tests/test_a.py": 3}))
    assert cr.main(["--rule", "test_real_sleep", "--update-baseline"], root=tmp_path) == 0
    assert cr.load_local_baseline(tmp_path) == _baseline({"tests/test_a.py": 1})
    assert cr.main(["--rule", "test_real_sleep"], root=tmp_path) == 0

    _write(tmp_path, "tests/test_b.py", "import time\ntime.sleep(1)\n")
    assert cr.main(["--rule", "test_real_sleep", "--update-baseline"], root=tmp_path) == 1
    assert "refusing to update" in capsys.readouterr().out
    assert cr.load_local_baseline(tmp_path) == _baseline({"tests/test_a.py": 1})


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root, check=True, capture_output=True,
    )


def test_base_ref_reads_committed_baseline(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, "tests/test_a.py", "import time\ntime.sleep(1)\ntime.sleep(2)\n")
    cr.write_baseline(tmp_path, _baseline({"tests/test_a.py": 1}))
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    # The branch raises its own allowance in the working tree.
    cr.write_baseline(tmp_path, _baseline({"tests/test_a.py": 2}))
    assert cr.main(["--rule", "test_real_sleep"], root=tmp_path) == 0
    assert cr.main(["--rule", "test_real_sleep", "--base-ref", "HEAD"], root=tmp_path) == 1
    out = capsys.readouterr().out
    assert "trusted baseline from HEAD" in out
    assert "tests/test_a.py: 2 > 1" in out


def test_missing_base_baseline_falls_back_to_working_tree(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, "tests/test_a.py", "import time\ntime.sleep(1)\n")
    cr.write_baseline(tmp_path, _baseline({"tests/test_a.py": 1}))
    assert cr.main(["--rule", "test_real_sleep", "--base-ref", "no-such-ref"], root=tmp_path) == 0
    assert "using the working-tree baseline only" in capsys.readouterr().out


def test_strict_rule_fails_regardless_of_baseline(tmp_path: Path) -> None:
    # Built by concatenation so this file is not itself a finding.
    _write(tmp_path, "tests/test_a.py", 'import os\nos.system("kill' + 'all node")\n')
    rules = [r for r in cr.RULES if r.id == "test_kill_by_name"]
    report = cr.evaluate(tmp_path, rules, None, None)
    assert list(report.strict_failures) == ["test_kill_by_name"]
