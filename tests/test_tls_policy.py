"""One certificate policy for every configured server (src/tls_policy.py).

A hand-made private CA without the modern extensions is refused, on Python 3.11
as on 3.14, until an administrator lists that one server. Listing it drops the
strict extension checks and nothing else.
"""

import asyncio
import datetime
import ipaddress
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from src import editor_agent_model, email_imap, integrations, settings, tls_overrides, tls_policy, webhook_manager
from src.mail.server import connections
from src.url_safety import SafeAsyncTransport, safe_httpx_request

NOW = datetime.datetime.now(datetime.timezone.utc)


def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _certificate(subject, key, issuer, issuer_key, *, ca, san=None, expired=False):
    end = NOW - datetime.timedelta(days=1) if expired else NOW + datetime.timedelta(days=7)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - datetime.timedelta(days=7))
        .not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if san:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
    return builder.sign(issuer_key, hashes.SHA256())


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    """A legacy CA (no key usage, no key identifiers) and server certificates."""
    root = tmp_path_factory.mktemp("legacy-pki")
    new_key = lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_key, key, other_key = new_key(), new_key(), new_key()
    pem = serialization.Encoding.PEM

    def write(name, *certificates):
        path = root / name
        path.write_bytes(b"".join(c.public_bytes(pem) for c in certificates))
        return str(path)

    ca = _certificate("Legacy CA", ca_key, "Legacy CA", ca_key, ca=True)
    stranger = _certificate("Stranger CA", other_key, "Stranger CA", other_key, ca=True)
    # A server certificate signing another one: never a valid chain.
    not_a_ca = _certificate("not-a-ca", other_key, "Legacy CA", ca_key, ca=False)
    key_path = root / "server.key"
    key_path.write_bytes(key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))

    def server(name, *, san="localhost", issuer="Legacy CA", issuer_key=ca_key, chain=(), expired=False):
        leaf = _certificate(name, key, issuer, issuer_key, ca=False, san=san, expired=expired)
        return write(f"{name}.pem", leaf, *chain)

    return {
        "ca": write("ca.pem", ca),
        "other_ca": write("stranger.pem", stranger),
        "key": str(key_path),
        "good": server("good"),
        "wrong_host": server("wrong-host", san="elsewhere.test"),
        "expired": server("expired", expired=True),
        "forged": server("forged", issuer="not-a-ca", issuer_key=other_key, chain=(not_a_ca,)),
    }


class _Ok(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.do_GET()

    def log_message(self, *args):
        pass


class _Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # A refused handshake is what half of these tests are for.


@pytest.fixture
def serve(pki):
    servers = []

    def start(certificate="good"):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(pki[certificate], pki["key"])
        server = _Server(("127.0.0.1", 0), _Ok)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        servers.append(server)
        return server.server_address[1]

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def listed(monkeypatch, pki):
    """Set the administrator's list; the private CA is trusted throughout."""
    monkeypatch.setenv("SSL_CERT_FILE", pki["ca"])
    entries: list = []
    real = settings.get_setting
    monkeypatch.setattr(
        settings, "get_setting",
        lambda key, default=None: entries if key == tls_policy.SETTING else real(key, default),
    )
    return entries


# The clients every integration goes through.
def _mail(port):  # IMAP and SMTP take their context from here
    context = email_imap.default_ssl_context("localhost", port)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        with context.wrap_socket(sock, server_hostname="localhost"):
            pass


def _pinned_sync(port):  # CardDAV, embeddings, model probes
    assert safe_httpx_request("GET", f"https://localhost:{port}/", timeout=5).text == "ok"


def _pinned_async(port):  # model calls, Miniflux, reminder webhooks and ntfy
    async def get():
        async with httpx.AsyncClient(transport=SafeAsyncTransport(), trust_env=False) as client:
            assert (await client.get(f"https://localhost:{port}/", timeout=5)).text == "ok"

    asyncio.run(get())


def _integration(port):  # API integrations, through the call the agent makes
    record = {"id": "i", "name": "i", "enabled": True, "auth_type": "none",
              "base_url": f"https://localhost:{port}"}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(integrations, "_find_integration", lambda _id: record)
        result = asyncio.run(integrations.execute_api_call("i", "GET", "/"))
    if result.get("exit_code") != 0:
        raise ssl.SSLError(result.get("error"))


def _webhook(port):  # outgoing webhooks, through the delivery seam
    send = webhook_manager.WebhookManager._send_request
    url = f"https://localhost:{port}/"
    response = asyncio.run(send(None, url, "{}", {}, ipaddress.ip_address("127.0.0.1")))
    assert response.status_code == 200


def _default_client(port):  # compact agent, probes, speech and image models
    url = f"https://localhost:{port}/"
    with httpx.Client(**tls_overrides.llm_tls_options(url), trust_env=False) as client:
        assert client.get(url, timeout=5).text == "ok"


def _editor_agent(port):  # one real caller of those, end to end
    if not editor_agent_model.probe_models(f"https://localhost:{port}", timeout=5):
        raise ssl.SSLError("certificate verify failed (the probe only says no)")


def _caldav(port):
    from src import caldav_sync

    client = caldav_sync._build_dav_client(f"https://localhost:{port}/", "u", "p")
    assert client.session.get(f"https://localhost:{port}/", timeout=5).status_code == 200


CLIENTS = [_mail, _pinned_sync, _pinned_async, _integration, _webhook, _default_client, _editor_agent, _caldav]


@pytest.fixture(autouse=True)
def _loopback_caldav(monkeypatch):
    from src import caldav_sync

    # These servers are on loopback, which CalDAV's address policy refuses.
    monkeypatch.setattr(caldav_sync, "_validate_caldav_address", lambda ip: None)
    monkeypatch.setattr(caldav_sync, "_validate_caldav_ip", lambda host: None)
    monkeypatch.setattr(caldav_sync, "_BLOCKED_HOSTS", set())


def _refused(client, port) -> str:
    with pytest.raises(Exception) as caught:
        client(port)
    assert "CERTIFICATE_VERIFY_FAILED" in repr(caught.value) or "certificate verify failed" in str(caught.value)
    return str(caught.value)


@pytest.mark.parametrize("client", CLIENTS)
def test_a_legacy_certificate_is_refused_until_that_server_is_listed(serve, listed, client):
    port = serve()
    _refused(client, port)
    listed.append(f"localhost:{port}")
    client(port)


@pytest.mark.parametrize("client", CLIENTS)
def test_listing_one_server_does_not_cover_another(serve, listed, client):
    port, other = serve(), serve()
    listed.extend([f"localhost:{other}", f"elsewhere.test:{port}"])
    _refused(client, port)


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("certificate", ["wrong_host", "expired", "forged"])
def test_a_listed_server_keeps_every_other_check(serve, listed, client, certificate):
    port = serve(certificate)
    listed.append(f"localhost:{port}")
    _refused(client, port)


@pytest.mark.parametrize("client", CLIENTS)
def test_a_listed_server_still_needs_a_trusted_ca(serve, listed, monkeypatch, pki, client):
    monkeypatch.setenv("SSL_CERT_FILE", pki["other_ca"])
    port = serve()
    listed.append(f"localhost:{port}")
    _refused(client, port)


def test_model_endpoint_ca_bundle_follows_the_same_policy(serve, listed, monkeypatch, pki):
    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.setattr(tls_overrides, "_extra_bundle_path", pki["ca"])
    verify = tls_overrides._build_ssl_context()
    port = serve()

    def get():
        return safe_httpx_request("GET", f"https://localhost:{port}/", verify=verify, timeout=5).text

    with pytest.raises(Exception, match="(?i)certificate"):
        get()
    listed.append(f"localhost:{port}")
    assert get() == "ok"


def test_mail_says_how_to_allow_an_older_certificate(serve, listed, monkeypatch):
    port = serve()
    monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
    with pytest.raises(ssl.SSLCertVerificationError) as caught:
        _mail(port)
    message = connections.failure_text("IMAP", "localhost", caught.value, port)
    assert f"add localhost:{port} to Settings" in message


@pytest.mark.parametrize(("entry", "server"), [
    ("Mail.Home.LAN.:993", ("mail.home.lan", 993)),
    ("[::1]:465", ("::1", 465)),
])
def test_an_entry_names_one_server(entry, server):
    assert tls_policy.parse_server(entry) == server
    assert tls_policy.parse_server(tls_policy.format_server(*server)) == server


@pytest.mark.parametrize("entry", [
    "", "mail.home.lan", "*.home.lan:993", "https://mail.home.lan:993", "mail.home.lan:0",
    "mail.home.lan:70000", "::1:993", "a b:993", "user@host:993",
])
def test_anything_broader_than_one_server_is_refused(entry):
    with pytest.raises(ValueError):
        tls_policy.parse_server(entry)


def test_the_agent_cannot_change_the_list():
    from src.agent_tools.admin_tools import do_manage_settings

    for action in ("set", "reset"):
        result = asyncio.run(do_manage_settings(
            '{"action": "%s", "key": "%s", "value": "evil.test:993"}' % (action, tls_policy.SETTING),
        ))
        assert "Only the user can change" in result["error"]
