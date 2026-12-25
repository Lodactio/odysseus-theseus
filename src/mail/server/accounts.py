"""Mail accounts: the one lookup, and every change to the ``email_accounts`` table.

``enabled_rows`` and ``Account`` answers never hold a readable password. Only
``row_config`` and ``legacy_config`` do; they are what a connection is opened
with.
"""
from __future__ import annotations

import logging
import os
import re
import uuid
from types import SimpleNamespace
from typing import Mapping, Optional

from src.constants import DEFAULT_IMAP_PORT, DEFAULT_SMTP_PORT
from src.execution.errors import ErrorCode
from src.mail.contract import Account, OwnedAccount, account_not_found, coerce_port, mail_error, smtp_security_mode
from src.mail.server import connections

logger = logging.getLogger(__name__)

# A single account set only through the environment or old settings: a mail
# server on this machine listens here unless IMAP_PORT says otherwise.
_LOCAL_IMAP_PORT = 31143
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
# How close a name the agent gives must be to an account's name or address.
_FUZZY_MATCH_CUTOFF = 0.72

_ROW_FIELDS = (
    "id", "name", "is_default", "enabled", "owner", "imap_host", "imap_port", "imap_user", "imap_password",
    "imap_starttls", "smtp_host", "smtp_port", "smtp_security", "smtp_user", "smtp_password", "from_address",
    "display_name", "oauth_provider", "oauth_access_token", "oauth_refresh_token", "oauth_token_expiry",
)


# ── Lookup ──


def user_key(owner) -> str:
    return str(owner or "").strip().lower()


def _auth_disabled() -> bool:
    from src.owner_identity import auth_disabled

    return auth_disabled()


def visible_to(row, owner: str) -> bool:
    """Whether ``owner`` may use this account row (a mapping or a table row).

    A mailbox address is chosen by its user, so it is not evidence of
    ownership: only the row's owner counts. Without sign-in there is one user,
    who sees every account."""
    if not user_key(owner):
        return _auth_disabled()
    row_owner = row.get("owner") if isinstance(row, Mapping) else getattr(row, "owner", None)
    return user_key(row_owner) == user_key(owner)


def enabled_rows() -> list[dict]:
    """Every enabled account with its secrets still encrypted, the default
    first, then the oldest. Raises when the database cannot be read."""
    from core.database import EmailAccount, SessionLocal

    db = SessionLocal()
    try:
        rows = (
            db.query(EmailAccount)
            .filter(EmailAccount.enabled == True)  # noqa: E712
            .order_by(EmailAccount.is_default.desc(), EmailAccount.created_at.asc())
            .all()
        )
        return [{field: getattr(row, field, None) for field in _ROW_FIELDS} for row in rows]
    finally:
        db.close()


def _words(value) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def choose(rows: list[dict], selector: Optional[str]) -> Optional[dict]:
    """The account an agent means by ``selector``: an id, or part of a name or
    address. Without one, the default. None when nothing matches, which is
    never answered with another account."""
    if not rows:
        return None
    if not selector:
        return next((row for row in rows if row.get("is_default")), rows[0])
    for row in rows:
        if row["id"] == selector:
            return row
    wanted, wanted_words = selector.strip().lower(), _words(selector)
    names = [(str(row.get(field) or "").lower(), row)
             for row in rows for field in ("name", "imap_user", "from_address")]
    for name, row in names:
        if wanted in name or (wanted_words and wanted_words == _words(name)):
            return row
    from difflib import get_close_matches

    by_name = {name: row for name, row in names if name}
    close = get_close_matches(wanted, list(by_name), n=1, cutoff=_FUZZY_MATCH_CUTOFF)
    return by_name[close[0]] if close else None


def row_config(row: Mapping, owner: str = "") -> dict:
    """Connection settings of one account row, passwords decrypted. Google
    tokens stay encrypted until ``google.valid_token`` reads them."""
    from src.secret_storage import decrypt

    return {
        "account_id": row["id"],
        "account_name": row.get("name"),
        # The user the outbound address policy judges the hosts for.
        "owner": row.get("owner") or owner or "",
        "smtp_host": row.get("smtp_host") or "",
        "smtp_port": int(row.get("smtp_port") or DEFAULT_SMTP_PORT),
        "smtp_security": smtp_security_mode(row),
        "smtp_user": row.get("smtp_user") or "",
        "smtp_password": decrypt(row.get("smtp_password") or ""),
        "imap_host": row.get("imap_host") or "",
        "imap_port": int(row.get("imap_port") or DEFAULT_IMAP_PORT),
        "imap_user": row.get("imap_user") or "",
        "imap_password": decrypt(row.get("imap_password") or ""),
        "imap_starttls": bool(row.get("imap_starttls")),
        "from_address": row.get("from_address") or row.get("imap_user") or "",
        "oauth_provider": row.get("oauth_provider") or "",
        "oauth_access_token": row.get("oauth_access_token") or "",
        "oauth_refresh_token": row.get("oauth_refresh_token") or "",
        "oauth_token_expiry": row.get("oauth_token_expiry") or "",
        "display_name": row.get("display_name") or "",
    }


def read_settings() -> dict:
    from core.optional_json import read_optional_json
    from src import constants

    return read_optional_json(constants.SETTINGS_FILE, store="settings")


def legacy_config(settings: Mapping, owner: str = "") -> dict:
    """The one account that can be set without the accounts table: flat keys
    in settings.json, then the environment. Only for an install without
    sign-in; the callers of this check that."""

    def value(key: str, variable: str, default=""):
        saved = settings.get(key)
        return saved if saved not in (None, "") else os.environ.get(variable) or default

    host, user = value("imap_host", "IMAP_HOST"), value("imap_user", "IMAP_USER")
    if user and not host:
        host = "localhost"
    starttls = settings.get("imap_starttls")
    if starttls is None:
        starttls = os.environ.get("IMAP_STARTTLS", "true").strip().lower() == "true"
    smtp_port = int(value("smtp_port", "SMTP_PORT", DEFAULT_SMTP_PORT))
    config = {
        "account_id": None,
        "account_name": "legacy",
        "owner": owner or "",
        "smtp_host": value("smtp_host", "SMTP_HOST"),
        "smtp_port": smtp_port,
        "smtp_security": smtp_security_mode(
            {"smtp_security": value("smtp_security", "SMTP_SECURITY"), "smtp_port": smtp_port}),
        "smtp_user": value("smtp_user", "SMTP_USER"),
        "smtp_password": value("smtp_password", "SMTP_PASSWORD"),
        "imap_host": host,
        "imap_port": int(value("imap_port", "IMAP_PORT",
                               _LOCAL_IMAP_PORT if host in _LOCAL_HOSTS else DEFAULT_IMAP_PORT)),
        "imap_user": user,
        "imap_password": value("imap_password", "IMAP_PASSWORD"),
        "imap_starttls": bool(starttls),
        # "email_from" is the name the web app used, "from_address" the agent.
        "from_address": value("email_from", "EMAIL_FROM") or settings.get("from_address") or user,
    }
    if os.environ.get("IMAP_SSL", "").strip().lower() == "true":
        config.update(imap_starttls=False, imap_ssl=True)
    return config


def row_for(owner: str, account_id: Optional[str] = None) -> Optional[dict]:
    """The row of the named account, or else of ``owner``'s default.

    A named account that is missing, disabled or somebody else's is refused.
    It is never replaced by the default. None means the shared account of the
    settings file and the environment, which is used only when sign-in is off
    and no user is named."""
    single_user = not owner and _auth_disabled()
    if not owner and not single_user:
        raise mail_error(ErrorCode.NEEDS_SIGN_IN, "Email account requires an authenticated owner")
    account_id = str(account_id or "").strip()
    try:
        rows = [row for row in enabled_rows() if visible_to(row, owner)]
    except Exception as exc:
        if account_id or not single_user:
            raise mail_error(ErrorCode.UNAVAILABLE, "Email account lookup unavailable") from exc
        logger.debug("email accounts could not be read, using the legacy settings: %s", type(exc).__name__)
        rows = []
    if account_id:
        row = next((row for row in rows if row["id"] == account_id), None)
        if row is None:
            raise account_not_found()
    else:
        row = choose(rows, None)
    if row is None and not single_user:
        raise account_not_found("No email account is configured for this owner")
    return row


def config_for(owner: str, account_id: Optional[str] = None) -> dict:
    """Connection settings of the account that :func:`row_for` finds."""
    row = row_for(owner, account_id)
    return row_config(row, owner) if row is not None else legacy_config(read_settings(), owner)


def settings_for(owner: str, account_id: Optional[str] = None) -> dict:
    """:func:`config_for` as the settings screen may show it: whether there is
    a password, and no Google tokens."""
    config = config_for(owner, account_id)
    return {key: ("***" if value else "") if key in ("imap_password", "smtp_password") else value
            for key, value in config.items() if not key.startswith("oauth_") or key == "oauth_provider"}


def send_config_for(owner: str, account_id: Optional[str] = None) -> dict:
    """Settings of the account to send from. A named account must be able to
    send. Without one, the first of ``owner``'s accounts that can is used."""
    chosen = config_for(owner, account_id)
    if can_send(chosen):
        return chosen
    if account_id:
        raise mail_error(ErrorCode.INVALID_REQUEST,
                         f"Email account {chosen.get('account_name') or account_id} has no SMTP configured")
    try:
        rows = [row for row in enabled_rows() if visible_to(row, owner)]
    except Exception as exc:
        logger.debug("accounts that can send could not be looked up: %s", type(exc).__name__)
        rows = []
    for row in rows:
        other = config_for(owner, row["id"])
        if can_send(other):
            return other
    raise mail_error(ErrorCode.INVALID_REQUEST, "No SMTP-capable email account configured")


def can_send(config: Mapping) -> bool:
    return bool(config.get("smtp_host") and config.get("smtp_user")
                and (config.get("smtp_password") or config.get("oauth_provider") == "google"))


def check_access(owner: str, account_id: str) -> None:
    """Refuse an account that ``owner`` may not use, disabled ones included in
    those they may. Fails closed when the database cannot be read."""
    if not owner and _auth_disabled():
        return
    if not owner or _saved_owner(account_id, owner) is None:
        raise account_not_found("Account not found")


def _saved_owner(account_id: str, owner: str) -> Optional[str]:
    """The owner stored with an account ``owner`` may use, or None."""
    from core.database import EmailAccount, SessionLocal

    try:
        db = SessionLocal()
        try:
            row = db.query(EmailAccount).filter(EmailAccount.id == account_id).first()
            if row is None or (owner and not visible_to(row, owner)):
                return None
            return row.owner or ""
        finally:
            db.close()
    except Exception as exc:
        logger.error("Account-owner check failed: %s", exc)
        raise mail_error(ErrorCode.UNAVAILABLE, "Account check failed") from exc


# ── For work that covers every user ──


def of_all_users() -> list[OwnedAccount]:
    """Every enabled account that somebody can use. One without an owner is
    used only when sign-in is off."""
    return [OwnedAccount(str(row["owner"] or ""), _answer(SimpleNamespace(**row))) for row in enabled_rows()
            if user_key(row["owner"]) or _auth_disabled()]


def all_ids() -> set[str]:
    from core.database import EmailAccount, SessionLocal

    with SessionLocal() as db:
        return {row[0] for row in db.query(EmailAccount.id)}


def owner_of(account_id: str) -> Optional[str]:
    """Whose an account is, "" when it has no owner. None when it does not
    exist (any more)."""
    from core.database import EmailAccount, SessionLocal

    with SessionLocal() as db:
        found = db.query(EmailAccount.owner).filter(EmailAccount.id == account_id).first()
    return None if found is None else found[0] or ""


# ── Settings screen ──


def _answer(row) -> Account:
    return Account(
        id=row.id,
        name=row.name,
        is_default=bool(row.is_default),
        enabled=bool(row.enabled),
        imap_host=row.imap_host or "",
        imap_port=int(row.imap_port or DEFAULT_IMAP_PORT),
        imap_user=row.imap_user or "",
        imap_starttls=bool(row.imap_starttls),
        smtp_host=row.smtp_host or "",
        smtp_port=int(row.smtp_port or DEFAULT_SMTP_PORT),
        smtp_security=smtp_security_mode({"smtp_security": row.smtp_security, "smtp_port": row.smtp_port}),
        smtp_user=row.smtp_user or "",
        from_address=row.from_address or "",
        has_imap_password=bool(row.imap_password),
        has_smtp_password=bool(row.smtp_password),
        oauth_provider=row.oauth_provider or "",
        display_name=row.display_name or "",
    )


def list_accounts(owner: str) -> list[Account]:
    """``owner``'s accounts, disabled ones too. Without a user, every account:
    the interface allows that only when sign-in is off."""
    from core.database import EmailAccount, SessionLocal
    from sqlalchemy import func

    db = SessionLocal()
    try:
        query = db.query(EmailAccount)
        if owner:
            query = query.filter(func.lower(func.trim(EmailAccount.owner)) == user_key(owner))
        return [_answer(row) for row in
                query.order_by(EmailAccount.is_default.desc(), EmailAccount.created_at.asc()).all()]
    finally:
        db.close()


def check_hosts(owner: str, fields: Mapping) -> None:
    """Refuse mail hosts that this server must not reach, before they are
    saved or tested. Looks names up, so it can block; a port that is not a
    number is refused without that."""
    from src.email_imap import mail_private_blocked
    from src.url_safety import check_outbound_host

    for field in ("imap_port", "smtp_port"):
        if fields.get(field) not in (None, ""):
            _port(fields[field], None)
    for field, label in (("imap_host", "IMAP"), ("smtp_host", "SMTP")):
        if not fields.get(field):
            continue
        ok, reason = check_outbound_host(fields[field], block_private=mail_private_blocked(owner))
        if not ok:
            logger.warning("Rejected %s mail host for owner=%r: %s", label, owner, reason)
            # Resolver and exception details belong in server logs, never the answer.
            raise mail_error(ErrorCode.INVALID_REQUEST,
                             f"Rejected {label} host: server address is not allowed or does not resolve")


def _port(value, default: Optional[int]) -> Optional[int]:
    port, error = coerce_port(value, default)
    if error:
        raise mail_error(ErrorCode.INVALID_REQUEST, error)
    return port


def lock(db, *owners: str) -> None:
    """Hold these users' account lists until the transaction ends."""
    from core.database import lock_email_account_owner_mutations

    lock_email_account_owner_mutations(db, *owners)


def _owned(query, owner: str):
    """Restrict a query to one owner's accounts; the empty owner is one too."""
    from core.database import EmailAccount
    from sqlalchemy import or_

    if owner:
        return query.filter(EmailAccount.owner == owner)
    return query.filter(or_(EmailAccount.owner == None, EmailAccount.owner == ""))  # noqa: E711


def _lock_account(db, account_id: str, owner: str, scope: str):
    """Lock and reload an account, again if its owner changed meanwhile."""
    from core.database import EmailAccount

    scopes = {scope}
    while True:
        lock(db, *scopes)
        row = db.get(EmailAccount, account_id, populate_existing=True)
        if row is None or (owner and not visible_to(row, owner)):
            raise account_not_found("Account not found")
        current = row.owner or ""
        if current in scopes or db.get_bind().dialect.name == "sqlite":
            return row
        # Take all the locks again, in the shared helper's order.
        db.rollback()
        scopes.add(current)


def add_account(owner: str, fields: Mapping) -> str:
    """Save a new account and return its id. The first one is the default."""
    from core.database import EmailAccount, SessionLocal
    from src.secret_storage import encrypt

    def text(key: str) -> str:
        return (fields.get(key) or "").strip()

    if not text("name"):
        raise mail_error(ErrorCode.INVALID_REQUEST, "name required")
    smtp_port = _port(fields.get("smtp_port"), DEFAULT_SMTP_PORT)
    row = EmailAccount(
        id=uuid.uuid4().hex,
        name=text("name"),
        is_default=bool(fields.get("is_default", False)),
        enabled=bool(fields.get("enabled", True)),
        imap_host=text("imap_host"),
        imap_port=_port(fields.get("imap_port"), DEFAULT_IMAP_PORT),
        imap_user=text("imap_user"),
        imap_password=encrypt(fields.get("imap_password") or ""),
        imap_starttls=bool(fields.get("imap_starttls", True)),
        smtp_host=text("smtp_host"),
        smtp_port=smtp_port,
        smtp_security=smtp_security_mode({"smtp_security": fields.get("smtp_security"), "smtp_port": smtp_port}),
        smtp_user=text("smtp_user"),
        smtp_password=encrypt(fields.get("smtp_password") or ""),
        from_address=text("from_address"),
        display_name=text("display_name"),
        # Every later read and change is limited to this user.
        owner=owner,
    )
    db = SessionLocal()
    try:
        lock(db, owner)
        mine = _owned(db.query(EmailAccount), owner)
        if row.is_default or mine.count() == 0:
            mine.update({EmailAccount.is_default: False})
            row.is_default = True
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def _set_passwords(row, fields: Mapping) -> None:
    """A blank password keeps the saved one."""
    from src.secret_storage import encrypt

    for field in ("imap_password", "smtp_password"):
        if fields.get(field):
            setattr(row, field, encrypt(fields[field]))


def change_account(owner: str, account_id: str, fields: Mapping) -> str:
    from core.database import EmailAccount, SessionLocal

    ports = {key: _port(fields[key], None) for key in ("imap_port", "smtp_port") if fields.get(key) not in (None, "")}
    db = SessionLocal()
    try:
        row = db.get(EmailAccount, account_id)
        if row is None or (owner and not visible_to(row, owner)):
            raise account_not_found("Account not found")
        for key in ("name", "imap_host", "imap_user", "smtp_host", "smtp_user", "from_address", "display_name"):
            if key in fields:
                setattr(row, key, (fields[key] or "").strip())
        for key, port in ports.items():
            setattr(row, key, port)
        if "smtp_security" in fields:
            row.smtp_security = smtp_security_mode(
                {"smtp_security": fields.get("smtp_security"), "smtp_port": row.smtp_port})
        for key in ("imap_starttls", "enabled"):
            if key in fields:
                setattr(row, key, bool(fields[key]))
        _set_passwords(row, fields)
        db.commit()
    finally:
        db.close()
    connections.drop(account_id=account_id, owner=owner)
    return account_id


def change_default_account(owner: str, fields: Mapping) -> None:
    """Change ``owner``'s default account, which is created when missing."""
    from core.database import EmailAccount, SessionLocal

    names = ("smtp_host", "smtp_user", "smtp_security", "imap_host", "imap_user", "imap_starttls")
    changes = {name: fields[name] for name in names if name in fields}
    if "email_from" in fields:
        changes["from_address"] = fields["email_from"]
    changes.update({key: int(fields[key]) for key in ("smtp_port", "imap_port") if fields.get(key) not in (None, "")})
    db = SessionLocal()
    try:
        lock(db, owner)
        row = _owned(db.query(EmailAccount).filter(EmailAccount.is_default == True), owner).first()  # noqa: E712
        if row is None:
            row = EmailAccount(id=uuid.uuid4().hex, owner=owner, name="Default", is_default=True, enabled=True)
            db.add(row)
        for name, value in changes.items():
            setattr(row, name, value)
        _set_passwords(row, fields)
        others = _owned(db.query(EmailAccount).filter(EmailAccount.id != row.id), owner)
        others.update({EmailAccount.is_default: False})
        db.commit()
    finally:
        db.close()
    connections.drop(owner=owner)


def remove_account(owner: str, account_id: str) -> None:
    """Delete an account. When it was the default, the same owner's oldest
    enabled account takes over, in the same transaction."""
    from core.database import EmailAccount, SessionLocal

    scope = _saved_owner(account_id, owner)
    if scope is None:
        raise account_not_found("Account not found")
    db = SessionLocal()
    try:
        row = _lock_account(db, account_id, owner, scope)
        row_owner, was_default = row.owner or "", bool(row.is_default)
        db.delete(row)
        # Written before the replacement: only one default may exist at a time.
        db.flush()
        if was_default:
            next_default = (
                _owned(db.query(EmailAccount).filter(EmailAccount.enabled == True), row_owner)  # noqa: E712
                .order_by(EmailAccount.created_at.asc(), EmailAccount.id.asc())
                .first()
            )
            if next_default:
                next_default.is_default = True
        db.commit()
    finally:
        db.close()
    connections.drop(owner=owner)


def set_default(owner: str, account_id: str) -> None:
    from core.database import EmailAccount, SessionLocal

    scope = _saved_owner(account_id, owner)
    if scope is None:
        raise account_not_found("Account not found")
    db = SessionLocal()
    try:
        row = _lock_account(db, account_id, owner, scope)
        _owned(db.query(EmailAccount), row.owner or "").update({EmailAccount.is_default: False})
        row.is_default = True
        db.commit()
    finally:
        db.close()
    connections.drop(owner=owner)


def saved_test_fields(account_id: str, edits: Mapping) -> dict:
    """What to test for a saved account: its own settings, with the fields the
    user has edited but not saved on top."""
    from core.database import EmailAccount, SessionLocal

    db = SessionLocal()
    try:
        row = db.get(EmailAccount, account_id)
        if row is None:
            raise account_not_found("Account not found")
        fields = row_config({field: getattr(row, field, None) for field in _ROW_FIELDS})
    finally:
        db.close()
    fields.update({key: value for key, value in edits.items() if value not in (None, "")})
    return fields
