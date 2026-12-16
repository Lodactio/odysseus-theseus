from core.log_safety import redact_url


def test_strips_userinfo():
    assert redact_url("https://user:pass@host.example/v1/models") == "https://host.example/v1/models"


def test_strips_query_and_fragment():
    assert redact_url("https://host.example/v1?api_key=secret#frag") == "https://host.example/v1"


def test_keeps_port_and_path():
    assert redact_url("http://host.example:8080/api/tags") == "http://host.example:8080/api/tags"


def test_ipv6_host_keeps_brackets():
    assert redact_url("https://user:pass@[2001:db8::1]:8443/v1") == "https://[2001:db8::1]:8443/v1"
    assert redact_url("https://[2001:db8::1]/v1") == "https://[2001:db8::1]/v1"


def test_no_credentials_passthrough():
    assert redact_url("https://host.example/v1/models") == "https://host.example/v1/models"


def test_empty_and_none():
    assert redact_url("") == ""
    assert redact_url(None) == ""


def test_garbage_does_not_raise():
    # urlparse is lenient; just assert no credential-looking userinfo survives.
    assert "@" not in redact_url("::::not a url::::")


# ── sanitize_log_text: secret field / token / key-block redaction ─────────

import pytest

from core.log_safety import sanitize_log_text


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ('cfg {"api_key": "sk-abcdefgh", "model": "gpt"}', "sk-abcdefgh"),
        ("kw {'password': \"it's hunter2\", 'x': 1}", "hunter2"),
        ('body {\\"apiKey\\": \\"abc123zz\\"}', "abc123zz"),
        ('{"client_secret": "cs-998877", "refresh_token": "rt-445566"}', "cs-998877"),
        ('{"client_secret": "cs-998877", "refresh_token": "rt-445566"}', "rt-445566"),
        ("run password=hunter2 user=bob", "hunter2"),
        ('call openai_api_key="a b c" next', "a b c"),
        ("--client-secret=xyz123 --verbose", "xyz123"),
        ("access_token=at.998877&x=1", "at.998877"),
        ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("Cookie: sid=abc123; theme=dark", "abc123"),
        ("X-Api-Key: abc123def", "abc123def"),
        (
            "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk ok",
            "eyJzdWIiOiIxMjM0In0",
        ),
        (
            "key -----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\nAAAA==\n"
            "-----END OPENSSH PRIVATE KEY-----\ndone",
            "b3BlbnNzaC1rZXktdjEAAAAA",
        ),
        (
            "cut -----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,AB\nMIIEsecret",
            "MIIEsecret",
        ),
    ],
)
@pytest.mark.parametrize("preserve_newlines", [False, True])
def test_sanitize_redacts_secret_fields_jwts_and_private_keys(raw, secret, preserve_newlines):
    out = sanitize_log_text(raw, preserve_newlines=preserve_newlines)
    assert secret not in out
    assert "***" in out


def test_sanitize_keeps_surrounding_text_of_redacted_fields():
    out = sanitize_log_text('{"api_key": "sk-abcdefgh", "model": "gpt"}')
    assert out == '{"api_key": "***", "model": "gpt"}'
    assert sanitize_log_text("run password=hunter2 user=bob") == "run password=*** user=bob"
    key_block = "a -----BEGIN EC PRIVATE KEY-----\nMHcC\n-----END EC PRIVATE KEY-----\nb"
    assert sanitize_log_text(key_block, preserve_newlines=True) == "a ***\nb"


@pytest.mark.parametrize(
    "benign",
    [
        "usage max_tokens=4096 prompt_tokens=10 token_count=5 tokens=3",
        "first token: 1.2s; Error during authorization: invalid_client",
        "the secret garden; passwordless login; monkey=1; tokenizer=bpe",
        '{"max_tokens": 100, "token_count": 7}',
        "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----",
        "eyJ alone is not a token",
    ],
)
def test_sanitize_does_not_redact_ordinary_text(benign):
    assert sanitize_log_text(benign, preserve_newlines=True) == benign
