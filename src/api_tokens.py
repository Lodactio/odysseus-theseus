"""One way to mint an Odysseus API token.

The admin route (routes/api_token_routes.py), companion pairing
(companion/pairing.py) and the manage_tokens agent tool
(src/agent_tools/admin_tools.py) all create ApiToken rows. They share this
helper so every token has the same shape: an "ody_" prefix, the same amount of
randomness, a bcrypt hash at rest and the same displayed prefix.
"""
from __future__ import annotations

import secrets
import uuid
from typing import NamedTuple

import bcrypt

from src.owner_identity import auth_disabled

# Every raw API token starts with this, so callers and logs can recognise one.
API_TOKEN_PREFIX = "ody_"
# Random bytes in a new API token (before urlsafe-base64 encoding).
API_TOKEN_BYTES = 32
# Characters of the raw token stored in ApiToken.token_prefix for display.
API_TOKEN_DISPLAY_PREFIX_CHARS = 8
# Characters of a uuid4 used as ApiToken.id.
API_TOKEN_ID_CHARS = 8


class LoginNeededForTokens(ValueError):
    """A token acts for an account within its scopes. With login off there is no
    account, and the scopes would not be checked."""

    MESSAGE = ("API tokens need login on (AUTH_ENABLED=true). Without an account their permissions "
               "would not be checked, so there is no credential for programs while login is off.")

    def __init__(self) -> None:
        super().__init__(self.MESSAGE)


class MintedApiToken(NamedTuple):
    token_id: str
    raw_token: str
    token_hash: str
    token_prefix: str


def mint_api_token() -> MintedApiToken:
    """Return a new token id, the raw token (shown once), its bcrypt hash and
    its display prefix. Persisting the row is the caller's job. Raises
    :class:`LoginNeededForTokens` while login is off."""
    if auth_disabled():
        raise LoginNeededForTokens
    raw_token = API_TOKEN_PREFIX + secrets.token_urlsafe(API_TOKEN_BYTES)
    token_hash = bcrypt.hashpw(raw_token.encode(), bcrypt.gensalt()).decode()
    return MintedApiToken(
        token_id=str(uuid.uuid4())[:API_TOKEN_ID_CHARS],
        raw_token=raw_token,
        token_hash=token_hash,
        token_prefix=raw_token[:API_TOKEN_DISPLAY_PREFIX_CHARS],
    )


def normalize_token_owner(owner: str | None) -> str | None:
    """Owner as the token routes store it: trimmed and lower-cased."""
    return owner.strip().lower() if owner else owner
