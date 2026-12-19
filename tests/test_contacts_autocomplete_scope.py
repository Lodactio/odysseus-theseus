"""Owner-scoped, ranked compose autocomplete (GET /api/contacts/search).

Collected recipients come from the mail send paths and are private to their
owner. The shared address book is visible to admins (and auth-off mode), and
to other users only when ``contacts_shared_book_for_users`` is on. Every
mutating and config contacts route stays admin-only.
"""
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as db_mod
import routes.contacts_routes as cr
from src import contact_usage

BOOK = [
    {"uid": "b1", "name": "Alice Book", "emails": ["alice@book.example"], "phones": [], "address": ""},
    {"uid": "b2", "name": "Shared Person", "emails": ["shared@book.example"], "phones": [], "address": ""},
]


class _AuthMgr:
    is_configured = True

    @staticmethod
    def is_admin(user):
        return user == "admin"


@pytest.fixture
def usage_db(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    db_mod.ContactUsage.__table__.create(bind=engine)
    monkeypatch.setattr(db_mod, "SessionLocal", sessionmaker(bind=engine))
    yield engine
    engine.dispose()


@pytest.fixture
def settings(monkeypatch):
    values = {}
    from src import settings as settings_mod

    def _get(key, default=None):
        if key in values:
            return values[key]
        return settings_mod.DEFAULT_SETTINGS.get(key, default)

    monkeypatch.setattr(settings_mod, "get_setting", _get)
    return values


@pytest.fixture
def client(monkeypatch, usage_db, settings):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(cr, "_fetch_contacts", lambda *a, **k: [dict(c) for c in BOOK])
    monkeypatch.setattr(cr, "_carddav_configured", lambda *a, **k: True)
    app = FastAPI()
    app.state.auth_manager = _AuthMgr()

    @app.middleware("http")
    async def _fake_auth(request, call_next):
        request.state.current_user = request.headers.get("x-test-user") or None
        return await call_next(request)

    app.include_router(cr.setup_contacts_routes())
    return TestClient(app)


def _search(client, user, q, **params):
    r = client.get("/api/contacts/search", params={"q": q, **params}, headers={"x-test-user": user})
    assert r.status_code == 200, r.text
    return r.json()


def _emails(data):
    return [c["emails"][0] for c in data["results"]]


def test_user_never_sees_another_users_recipients(client):
    contact_usage.record_recipients("alice", '"Bob Private" <bob@private.example>')
    contact_usage.record_recipients("carol", "bobby@carol.example")

    alice = _search(client, "alice", "bob")
    carol = _search(client, "carol", "bob")

    assert _emails(alice) == ["bob@private.example"]
    assert alice["results"][0]["collected"] is True
    assert alice["results"][0]["name"] == "Bob Private"
    assert _emails(carol) == ["bobby@carol.example"]
    # Admin sees the book and only their own (empty) recipients.
    assert _emails(_search(client, "admin", "bob")) == []


def test_non_admin_gets_no_shared_book_by_default(client):
    contact_usage.record_recipients("alice", "alice.friend@x.example")
    data = _search(client, "alice", "alice")
    assert _emails(data) == ["alice.friend@x.example"]
    assert data["sync"]["state"] == "ready"
    assert _emails(_search(client, "admin", "alice")) == ["alice@book.example"]


def test_shared_book_setting_opens_book_to_users(client, settings):
    settings["contacts_shared_book_for_users"] = True
    assert _emails(_search(client, "alice", "shared")) == ["shared@book.example"]


def test_auth_off_behaves_like_admin(client, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    contact_usage.record_recipients("", "solo@local.example")
    data = _search(client, "", "s")
    assert set(_emails(data)) == {"shared@book.example", "solo@local.example"}


def test_unauthenticated_search_is_refused(client):
    r = client.get("/api/contacts/search", params={"q": "a"})
    assert r.status_code == 401


def test_ranking_tiers_then_frecency(client):
    now = datetime.utcnow()
    old = now - timedelta(days=365)
    # Substring only ("dan" inside "jordan").
    contact_usage.record_recipients("alice", "jordan@x.example", now=now)
    # Word prefix of the name, sent once long ago.
    contact_usage.record_recipients("alice", '"Dana Old" <old@x.example>', now=old)
    # Word prefix of the name, sent often and recently.
    for _ in range(3):
        contact_usage.record_recipients("alice", '"Dan Busy" <busy@x.example>', now=now)
    # Local-part word prefix ("dan" in "m.dan").
    contact_usage.record_recipients("alice", "m.dan@x.example", now=now - timedelta(days=10))
    # Exact address beats everything.
    contact_usage.record_recipients("alice", "dan", now=old)  # not an address; ignored
    contact_usage.record_recipients("alice", "dan@exact.example", now=old)

    assert _emails(_search(client, "alice", "dan@exact.example")) == ["dan@exact.example"]
    order = _emails(_search(client, "alice", "dan"))
    assert order == [
        "busy@x.example",
        "m.dan@x.example",
        "dan@exact.example",
        "old@x.example",
        "jordan@x.example",
    ]


def test_accents_and_case_are_folded(client):
    contact_usage.record_recipients("alice", '"José Núñez" <jn@x.example>')
    assert _emails(_search(client, "alice", "NUN")) == ["jn@x.example"]


def test_limit_setting_and_request_parameter(client, settings):
    for i in range(5):
        contact_usage.record_recipients("alice", f"user{i}@x.example")
    settings["contacts_autocomplete_limit"] = 3
    assert len(_search(client, "alice", "user")["results"]) == 3
    assert len(_search(client, "alice", "user", limit=2)["results"]) == 2
    assert len(_search(client, "alice", "user", limit=500)["results"]) == 5


def test_collected_address_on_a_book_contact_is_merged(client):
    contact_usage.record_recipients("admin", "shared@book.example")
    data = _search(client, "admin", "shared")
    assert len(data["results"]) == 1
    assert data["results"][0]["uid"] == "b2"
    assert data["results"][0]["source"] == "contacts"


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("get", "/api/contacts/list", None),
        ("post", "/api/contacts/add", {"name": "X", "email": "x@y.example"}),
        ("put", "/api/contacts/b1", {"name": "X"}),
        ("delete", "/api/contacts/b1", None),
        ("post", "/api/contacts/import", {"vcf": "BEGIN:VCARD\nEND:VCARD"}),
        ("get", "/api/contacts/export", None),
        ("get", "/api/contacts/config", None),
        ("put", "/api/contacts/config", {"url": "https://dav.example"}),
        ("delete", "/api/contacts/clear", None),
    ],
)
def test_admin_gate_still_blocks_non_admins(client, method, path, body):
    kwargs = {"headers": {"x-test-user": "alice"}}
    if body is not None:
        kwargs["json"] = body
    r = getattr(client, method)(path, **kwargs)
    assert r.status_code == 403


def test_record_recipients_parses_display_names_and_dedupes(usage_db):
    n = contact_usage.record_recipients(
        "alice", '"Smith, John" <John@Corp.example>, john@corp.example', "", "bcc@x.example",
    )
    assert n == 2
    rows = {r["address"]: r for r in contact_usage.load_recipients("alice")}
    assert rows["john@corp.example"]["display_name"] == "Smith, John"
    assert rows["john@corp.example"]["send_count"] == 1
    contact_usage.record_recipients("alice", "john@corp.example")
    rows = {r["address"]: r for r in contact_usage.load_recipients("alice")}
    assert rows["john@corp.example"]["send_count"] == 2
    assert rows["john@corp.example"]["display_name"] == "Smith, John"


def test_sentinel_owners_record_nothing(usage_db, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    assert contact_usage.record_recipients("internal-tool", "a@x.example") == 0
    assert contact_usage.record_recipients("", "a@x.example") == 0


def test_recording_failure_never_breaks_a_send(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")

    def _boom():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(db_mod, "SessionLocal", _boom)
    assert contact_usage.record_recipients("alice", "a@x.example") == 0

    from routes.email import email_routes

    def _raise(*_a, **_k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(contact_usage, "record_recipients", _raise)
    email_routes._record_sent_recipients("alice", "a@x.example")  # must not raise


def test_contacts_limits_read_settings(settings):
    assert cr._carddav_timeout_seconds() == 10
    assert cr._carddav_discovery_timeout_seconds() == 15
    assert cr._contact_cache_ttl_seconds() == 60
    assert cr._contact_failure_backoff_seconds() == 120
    t = cr._carddav_fetch_timeout()
    assert (t.read, t.connect) == (5.0, 2.0)
    assert cr._autocomplete_limit() == 10
    settings.update({
        "carddav_timeout_seconds": 99999,
        "contacts_cache_ttl_seconds": "bad",
        "carddav_connect_timeout_seconds": 3.5,
    })
    assert cr._carddav_timeout_seconds() == 600
    assert cr._contact_cache_ttl_seconds() == 60
    assert cr._carddav_fetch_timeout().connect == 3.5


def test_scheduled_delivery_records_recipients(tmp_path, monkeypatch, usage_db):
    import sqlite3

    import routes.email.email_pollers as pollers
    from routes.email import email_helpers as web

    monkeypatch.setenv("AUTH_ENABLED", "true")
    db_path = tmp_path / "scheduled_emails.db"
    monkeypatch.setattr(web, "SCHEDULED_DB", db_path)
    monkeypatch.setattr(pollers, "SCHEDULED_DB", db_path)
    web._init_scheduled_db()
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO scheduled_emails (id, to_addr, cc, bcc, subject, body, attachments, send_at,"
        " created_at, status, account_id, owner) VALUES (?,?,?,?,?,?,?,?,?,'pending',?,?)",
        ("s1", '"Smith, John" <john@corp.example>', "cc@x.example", "bcc@x.example", "Hi", "Body", "[]",
         "2000-01-01T00:00:00", "1999-12-31T00:00:00", "acct", "alice"),
    )
    conn.commit()
    conn.close()

    def no_imap(*a, **k):
        raise OSError("no IMAP in this test")

    monkeypatch.setattr(pollers, "_get_email_config", lambda *a, **k: {"from_address": "alice@example.com"})
    monkeypatch.setattr(pollers, "_send_smtp_message", lambda *a, **k: None)
    monkeypatch.setattr(pollers, "_imap_session", no_imap)
    monkeypatch.setattr(pollers, "_cleanup_compose_uploads", lambda attachments: None)

    pollers._scheduled_poll_once()

    rows = {r["address"]: r for r in contact_usage.load_recipients("alice")}
    assert set(rows) == {"john@corp.example", "cc@x.example", "bcc@x.example"}
    assert rows["john@corp.example"]["display_name"] == "Smith, John"
    assert contact_usage.load_recipients("bob") == []


def _send_client(monkeypatch, smtp):
    from routes.email import email_routes

    monkeypatch.setenv("AUTH_ENABLED", "true")
    cfg = {
        "from_address": "alice@example.com", "smtp_host": "smtp.example", "smtp_port": 587,
        "smtp_user": "alice", "smtp_password": "pw", "account_id": None,
    }
    monkeypatch.setattr(email_routes, "_resolve_send_config", lambda *a, **k: dict(cfg))
    monkeypatch.setattr(email_routes, "_send_smtp_message", smtp)

    def no_imap(*a, **k):
        raise OSError("no IMAP in this test")

    monkeypatch.setattr(email_routes, "_imap", no_imap)
    app = FastAPI()

    @app.middleware("http")
    async def _fake_auth(request, call_next):
        request.state.current_user = "alice"
        return await call_next(request)

    app.include_router(email_routes.setup_email_routes())
    return TestClient(app)


def _send(client, **extra):
    body = {"to": '"Smith, John" <john@corp.example>', "cc": "cc@x.example", "subject": "Hi",
            "body": "Hello", "wait_for_delivery": True, **extra}
    return client.post("/api/email/send", json=body).json()


def test_send_route_records_recipients_after_delivery(monkeypatch, usage_db):
    client = _send_client(monkeypatch, lambda *a, **k: None)
    assert _send(client)["success"] is True
    rows = {r["address"]: r for r in contact_usage.load_recipients("alice")}
    assert set(rows) == {"john@corp.example", "cc@x.example"}


def test_send_route_failed_delivery_records_nothing(monkeypatch, usage_db):
    def smtp_down(*a, **k):
        raise OSError("connection refused")

    client = _send_client(monkeypatch, smtp_down)
    assert _send(client)["success"] is False
    assert contact_usage.load_recipients("alice") == []


def test_send_route_succeeds_when_recording_fails(monkeypatch, usage_db):
    client = _send_client(monkeypatch, lambda *a, **k: None)

    def _boom():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(db_mod, "SessionLocal", _boom)
    assert _send(client)["success"] is True


@pytest.mark.asyncio
async def test_settings_route_validates_contacts_settings(monkeypatch):
    from fastapi import HTTPException
    from tests.test_retired_settings_interfaces import _AuthManager, _Request, _route

    import routes.auth_routes as auth_routes
    from src import settings as settings_mod

    store = dict(settings_mod.DEFAULT_SETTINGS)
    monkeypatch.setattr(auth_routes, "migrate_from_settings", lambda: None)
    monkeypatch.setattr(auth_routes, "_load_settings", lambda: dict(store))
    monkeypatch.setattr(auth_routes, "_save_settings", lambda updated: store.update(updated))
    set_settings = _route(auth_routes.setup_auth_routes(_AuthManager()), "/api/auth/settings", "POST")

    await set_settings(_Request({
        "contacts_autocomplete_limit": 1000,
        "carddav_timeout_seconds": 0,
        "carddav_read_timeout_seconds": "7.5",
        "contacts_shared_book_for_users": True,
    }, admin=True))
    assert store["contacts_autocomplete_limit"] == 100
    assert store["carddav_timeout_seconds"] == 1
    assert store["carddav_read_timeout_seconds"] == 7.5
    assert store["contacts_shared_book_for_users"] is True

    with pytest.raises(HTTPException) as exc:
        await set_settings(_Request({"contacts_shared_book_for_users": "false"}, admin=True))
    assert exc.value.status_code == 400
    assert store["contacts_shared_book_for_users"] is True
