"""Host probe checks with a disposable repository and a stand-in listener."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

RUNNER = Path(__file__).resolve().parents[2] / "scripts" / "run_c10_live.sh"


@pytest.mark.skipif(sys.platform != "linux", reason="The host runner uses Linux process information")
@pytest.mark.parametrize("case", ["successful", "evaluator_failed", "other_listener", "untagged_server", "wrong_revision"])
def test_host_probe_isolates_run_and_only_exports_completed_result(tmp_path, case):
    checkout = tmp_path / "checkout"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    runner = scripts / RUNNER.name
    shutil.copyfile(RUNNER, runner)
    (scripts / "evaluate_c10_suite.py").write_text(
        "import json, os, sys\n"
        "assert 'DATABASE_URL' not in os.environ\n"
        "assert 'HTTP_PROXY' not in os.environ\n"
        "assert os.environ['HOME'] == os.environ['XDG_CONFIG_HOME']\n"
        "if 'synthetic-failure' in sys.argv:\n"
        "    print('synthetic failure', file=sys.stderr)\n"
        "    sys.exit(13)\n"
        "print(json.dumps({'args': sys.argv[1:]}))\n",
        encoding="utf-8",
    )

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=checkout, text=True).strip()

    git("init", "--quiet")
    git("add", "scripts")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    git("checkout", "--detach", "--quiet")
    sha = git("rev-parse", "HEAD")
    results = tmp_path / "results"
    results.mkdir()
    server = tmp_path / "server"
    server.mkdir(mode=0o700)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ss = bin_dir / "ss"
    ss.write_text(
        '#!/bin/sh\nprintf \'LISTEN 0 5 127.0.0.1:64511 0.0.0.0:* users:( ("stub",pid=%s,fd=3))\n\' "$LISTENER_PID"\n',
        encoding="utf-8",
    )
    ss.chmod(0o700)

    server_env = {"HOME": str(server), "PATH": os.defpath}
    if case != "untagged_server":
        server_env["THESEUS_C10_SERVER_DIR"] = str(server)
    with subprocess.Popen(["cat"], cwd=server, env=server_env, stdin=subprocess.PIPE) as stub:
        command = [
            "bash", str(runner), "--commit", "0" * 40 if case == "wrong_revision" else sha,
            "--port", "64511", "--pid", str(stub.pid), "--server-dir", str(server),
            "--model", "synthetic-failure" if case == "evaluator_failed" else "synthetic-model",
            "--timeout", "20", "--output-dir", str(results),
        ]
        result = subprocess.run(
            command, text=True, capture_output=True, check=False, timeout=10,
            env={
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                "LISTENER_PID": str(stub.pid + 1 if case == "other_listener" else stub.pid),
                "DATABASE_URL": "private-db-sentinel",
                "HTTP_PROXY": "private-proxy-sentinel",
            },
        )

    rejection_messages = {
        "other_listener": "supplied PID",
        "untagged_server": "Launch the tagged C10 server",
        "wrong_revision": "does not match",
    }
    if case in rejection_messages:
        assert result.returncode == 2, result.stderr
        assert rejection_messages[case] in result.stderr
        assert list(results.iterdir()) == []
    elif case == "evaluator_failed":
        assert result.returncode == 13, result.stderr
        assert not result.stdout
        assert list(results.glob("*/report.json")) == []
        diagnostic, = results.glob("*/probe.stderr")
        assert diagnostic.read_text(encoding="utf-8") == "synthetic failure\n"
    else:
        assert result.returncode == 0, result.stderr
        report_directory, = (tmp_path / "results").iterdir()
        report = report_directory / "report.json"
        assert result.stdout.strip() == str(report)
        assert report.stat().st_mode & 0o777 == 0o600
        assert report.parent.stat().st_mode & 0o777 == 0o700
        assert json.loads(report.read_text(encoding="utf-8"))["args"] == [
            "--local-only", "--url", "http://127.0.0.1:64511/v1/chat/completions",
            "--model", "synthetic-model", "--timeout", "20",
        ]
