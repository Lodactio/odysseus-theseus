import os
import tempfile
from pathlib import Path

import pytest

_tmp_data = Path(tempfile.mkdtemp(prefix="odysseus-email-imap-test-"))
os.environ.setdefault("DATA_DIR", str(_tmp_data))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_tmp_data / 'app.db'}")

from src.email_limits import coerce_connection_timeout, imap_timeout_seconds
from src.mail.server.connections import dial_imap


class _FakeSock:
    def __init__(self):
        self.timeout = None

    def settimeout(self, timeout):
        self.timeout = timeout


class _FakeIMAP:
    calls = []

    def __init__(self, host, port, timeout=None, **_policy):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = _FakeSock()
        self.starttls_called = False
        _FakeIMAP.calls.append(("connect", self.__class__.__name__, host, port, timeout))

    def starttls(self, ssl_context=None):
        self.starttls_called = True
        self.starttls_ssl_context = ssl_context
        _FakeIMAP.calls.append(("starttls", self.host, self.port))

    def login(self, user, password):
        _FakeIMAP.calls.append(("login", user, password))

    def logout(self):
        _FakeIMAP.calls.append(("logout", self.host, self.port))


class _FakeIMAPSSL(_FakeIMAP):
    pass


def test_imap_timeout_defaults_and_clamps():
    assert coerce_connection_timeout(None) == 30
    assert coerce_connection_timeout("nonsense") == 30
    assert coerce_connection_timeout("2") == 5
    assert coerce_connection_timeout("999") == 300


def test_a_connection_uses_shared_timeout_for_implicit_ssl(monkeypatch):
    import src.email_imap as email_imap

    _FakeIMAP.calls = []
    monkeypatch.setattr(email_imap, "PolicyIMAP4", _FakeIMAP)
    monkeypatch.setattr(email_imap, "PolicyIMAP4_SSL", _FakeIMAPSSL)

    conn = dial_imap("imap.one.com", 993, starttls=False)

    assert _FakeIMAP.calls == [
        ("connect", "_FakeIMAPSSL", "imap.one.com", 993, imap_timeout_seconds())
    ]
    assert conn.sock.timeout == imap_timeout_seconds()


def test_a_connection_supports_starttls(monkeypatch):
    import src.email_imap as email_imap

    _FakeIMAP.calls = []
    monkeypatch.setattr(email_imap, "PolicyIMAP4", _FakeIMAP)
    monkeypatch.setattr(email_imap, "PolicyIMAP4_SSL", _FakeIMAPSSL)

    dial_imap("imap.local", 143, starttls=True)

    assert _FakeIMAP.calls == [
        ("connect", "_FakeIMAP", "imap.local", 143, imap_timeout_seconds()),
        ("starttls", "imap.local", 143),
    ]


@pytest.mark.asyncio
async def test_account_config_uses_shared_imap_timeout(monkeypatch):
    import routes.email_routes as email_routes

    captured = {}

    class _Conn:
        def login(self, user, password):
            captured["login"] = (user, password)

        def logout(self):
            captured["logout"] = True

    def fake_open(host, port, *, starttls, timeout, **_policy):
        captured["open"] = (host, port, starttls, timeout)
        return _Conn()

    class _Req:
        headers, state = {}, None

        async def json(self):
            return {
                "imap_host": "imap.one.com",
                "imap_port": 993,
                "imap_user": "user@example.com",
                "imap_password": "pw",
                "imap_starttls": False,
            }

    monkeypatch.setattr("src.mail.server.connections.dial_imap", fake_open)

    router = email_routes.setup_email_routes()
    endpoint = next(route.endpoint for route in router.routes if route.path == "/api/email/accounts/test")

    result = await endpoint(_Req(), owner="alice")

    assert result["imap"] == {"ok": True}
    assert captured["open"] == ("imap.one.com", 993, False, imap_timeout_seconds())
    assert captured["login"] == ("user@example.com", "pw")
    assert captured["logout"] is True
