"""The poller in Theseus and ``odysseus-mail poll-scheduled`` may run at the same
time on the same database. A message that both find due is sent by one of them."""

import sqlite3
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from routes.email import email_pollers
from tests.helpers.fake_imap_server import FakeImapServer
from tests.helpers.mail_accounts import account_row, install, queue_row
from tests.helpers.smtp_server import SmtpServer


@pytest.fixture
def servers():
    imap, smtp = FakeImapServer(), SmtpServer()
    imap.add_folder("Sent", flags=("\\Sent",))
    yield imap, smtp
    imap.close()
    smtp.close()


def _status(database, entry_id):
    with sqlite3.connect(database) as db:
        return db.execute("SELECT status FROM scheduled_emails WHERE id=?", (entry_id,)).fetchone()[0]


def test_concurrent_pollers_do_not_double_send(tmp_path, monkeypatch, servers):
    imap, smtp = servers
    database = install(monkeypatch, tmp_path, account_row(imap, **smtp.account))
    queue_row(database, "s1")
    smtp.gate = threading.Event()  # keep the first one busy while the second looks
    barrier, results = threading.Barrier(2), []

    def poll():
        barrier.wait()
        results.append(email_pollers._scheduled_poll_once())

    threads = [threading.Thread(target=poll) for _ in range(2)]
    for thread in threads:
        thread.start()
    assert smtp.receiving.wait(10)
    while threading.active_count() and not results:  # the loser has nothing to wait for
        time.sleep(0.01)
    smtp.gate.set()
    for thread in threads:
        thread.join(10)

    assert sorted(result["sent"] for result in results) == [[], ["s1"]]
    assert len(smtp.messages) == 1
    assert _status(database, "s1") == "sent"
    assert len(imap.uids("Sent")) == 1


def test_two_processes_do_not_double_send(tmp_path, monkeypatch, servers):
    _imap, smtp = servers
    row = account_row(**smtp.account)
    database = install(monkeypatch, tmp_path, row)
    for number in range(8):
        queue_row(database, f"s{number}")
    program = textwrap.dedent(f"""
        import sys
        from src import constants
        constants.SCHEDULED_EMAILS_DB = {str(database)!r}
        from src.mail import interface
        from src.mail.server import accounts
        accounts.enabled_rows = lambda: [{row!r}]
        print("ready", flush=True)
        sys.stdin.readline()
        print(len(interface.deliver_due().sent))
    """)
    pollers = [subprocess.Popen([sys.executable, "-c", program], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True) for _ in range(2)]
    for poller in pollers:
        assert poller.stdout.readline() == "ready\n"
    for poller in pollers:
        poller.stdin.write("\n")
        poller.stdin.flush()
    sent = [int(poller.communicate(timeout=60)[0]) for poller in pollers]

    assert sum(sent) == 8
    assert len(smtp.messages) == 8
    assert {_status(database, f"s{number}") for number in range(8)} == {"sent"}
