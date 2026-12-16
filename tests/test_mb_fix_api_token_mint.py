"""B6: every API token creation path mints the same "ody_" token shape."""
import asyncio
import json
from types import SimpleNamespace

import bcrypt

import src.api_tokens as api_tokens


def test_mint_api_token_shape():
    minted = api_tokens.mint_api_token()
    assert minted.raw_token.startswith("ody_")
    assert minted.token_prefix == minted.raw_token[:8]
    assert minted.token_prefix.startswith("ody_")
    assert len(minted.token_id) == 8
    assert bcrypt.checkpw(minted.raw_token.encode(), minted.token_hash.encode())


def test_callers_use_the_shared_helper():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    for rel in ("routes/api_token_routes.py", "companion/pairing.py", "src/agent_tools/admin_tools.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "mint_api_token()" in text, rel
        assert "token_urlsafe" not in text, rel


def test_manage_tokens_create_has_prefix_and_owner(monkeypatch):
    import core.auth
    import core.database
    from src.agent_tools import admin_tools

    added = []

    class _FakeApiToken:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    class _FakeDb:
        def add(self, row):
            added.append(row)

        def commit(self):
            pass

        def close(self):
            pass

    invalidated = []
    monkeypatch.setattr(core.database, "SessionLocal", lambda: _FakeDb())
    monkeypatch.setattr(core.database, "ApiToken", _FakeApiToken)
    monkeypatch.setattr(core.auth, "invalidate_token_cache", lambda: invalidated.append(True))

    result = asyncio.run(admin_tools.do_manage_tokens(
        json.dumps({"action": "create", "name": "automation"}), owner=" Alice "
    ))

    assert result["exit_code"] == 0
    raw = result["token"]
    assert raw.startswith("ody_")
    (row,) = added
    assert row.owner == "alice"
    assert row.token_prefix == raw[:8]
    assert bcrypt.checkpw(raw.encode(), row.token_hash.encode())
    assert invalidated
