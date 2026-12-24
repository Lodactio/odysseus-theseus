"""Conversation threading for the local email header index.

Each indexed message is linked to every Message-ID it names in ``References``
and ``In-Reply-To``. A referenced message that is not indexed (yet) gets a
*ghost* row, so a later reply to the same parent, or the parent itself, joins
the same thread. When a message links two existing threads they are merged.
The result is independent of the order messages are indexed in, and it is
scoped to one owner and mail account, across folders, so a reply in Sent
joins the conversation in INBOX.

This is the incremental reference-union model of notmuch
(``lib/add-message.cc``: ``_resolve_message_id_to_thread_id``,
``_merge_threads``) and Mailspring-Sync's ``ThreadReference`` table, written
for SQLite. Both are GPL-3.0-or-later; this port is used under AGPL-3.0.

Subject-only joining (JWZ step 5) mis-joins unrelated "Invoice" or "Re: hi"
messages, and notmuch does not do it. Here it is off unless
``email_thread_subject_window_days`` is above 0. Even then it applies only to
a message with no references at all, only to an exact match after stripping
reply/forward prefixes, only when one side has such a prefix, and only within
the window.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timezone

THREAD_REF_TABLE = "email_thread_ref"

# Settings (src/settings.py DEFAULT_SETTINGS). Hostile or broken headers can
# carry thousands of References; Mailspring caps lookups at 50.
MAX_REFERENCES_SETTING = "email_thread_max_references"
SUBJECT_WINDOW_DAYS_SETTING = "email_thread_subject_window_days"
DEFAULT_MAX_REFERENCES = 50
DEFAULT_SUBJECT_WINDOW_DAYS = 0
# SQLite's default bound-parameter ceiling is 999 on older builds.
_SQL_CHUNK = 400

_MSGID_RE = re.compile(r"<[^<>\s]+>")
# Reply/forward prefixes, including "Re[2]:" / "Re(2):" counters and the
# common localized forms (de AW/WG, nordic SV/VS, nl Antw, fr TR, it RIF/R,
# zh 回复/答复/转发).
_PREFIX_RE = re.compile(
    r"^\s*(?:(?:re|fwd?|aw|wg|sv|vs|antw|tr|rif|r)(?:\s*[\[(]\d+[\])])?\s*[:：]|回复[:：]|答复[:：]|转发[:：])\s*",
    re.IGNORECASE,
)


def ensure_thread_ref_table(conn: sqlite3.Connection) -> None:
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {THREAD_REF_TABLE} (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            message_id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            is_ghost INTEGER NOT NULL DEFAULT 1,
            in_reply_to TEXT DEFAULT '',
            references_ids TEXT DEFAULT '',
            base_subject TEXT DEFAULT '',
            reply_like INTEGER DEFAULT 0,
            date_epoch REAL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (owner, account_key, message_id)
        )
    """)
    conn.execute(f"""
        CREATE INDEX IF NOT EXISTS ix_{THREAD_REF_TABLE}_thread
        ON {THREAD_REF_TABLE}(owner, account_key, thread_id)
    """)
    conn.execute(f"""
        CREATE INDEX IF NOT EXISTS ix_{THREAD_REF_TABLE}_subject
        ON {THREAD_REF_TABLE}(owner, account_key, base_subject)
    """)


def message_ids_in(value: str | None) -> list[str]:
    """Every ``<id>`` token in a header value, in order, without repeats."""
    out: list[str] = []
    seen: set[str] = set()
    for mid in _MSGID_RE.findall(value or ""):
        if mid not in seen:
            seen.add(mid)
            out.append(mid)
    return out


def reference_ids(references: str | None, in_reply_to: str | None, max_refs: int) -> list[str]:
    """IDs this message points at: the last ``max_refs`` References plus In-Reply-To.

    The nearest ancestors are at the end of References, so a long chain is
    cut from the front. In-Reply-To is always kept.
    """
    refs = message_ids_in(references)
    if max_refs > 0:
        refs = refs[-max_refs:]
    for mid in message_ids_in(in_reply_to)[:1]:
        if mid not in refs:
            refs.append(mid)
    return refs


def base_subject(subject: str | None) -> tuple[str, bool]:
    """(subject without reply/forward prefixes, lower-cased; had a prefix)."""
    text = re.sub(r"\s+", " ", str(subject or "")).strip()
    stripped = False
    while True:
        new = _PREFIX_RE.sub("", text, count=1)
        if new == text:
            break
        stripped = True
        text = new.strip()
    if text.lower() == "(no subject)":
        text = ""
    return text.lower(), stripped


def _new_thread_id(owner: str, account_key: str, message_id: str) -> str:
    # Seeded by the message that opens the thread; that ID is unused in this
    # scope at creation time, so the ID is unique and stable across reruns.
    # An identifier, not a security hash.
    seed = f"{owner}\0{account_key}\0{message_id}".encode("utf-8", errors="ignore")
    return hashlib.sha1(seed, usedforsecurity=False).hexdigest()[:20]


def _chunks(items: list, size: int = _SQL_CHUNK):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _lookup(conn, owner: str, account_key: str, ids: list[str]) -> dict[str, tuple[str, int]]:
    found: dict[str, tuple[str, int]] = {}
    for part in _chunks(ids):
        ph = ",".join("?" * len(part))
        for mid, tid, ghost in conn.execute(
            f"SELECT message_id, thread_id, is_ghost FROM {THREAD_REF_TABLE} "
            f"WHERE owner=? AND account_key=? AND message_id IN ({ph})",
            [owner, account_key, *part],
        ):
            found[mid] = (tid, int(ghost or 0))
    return found


def _subject_thread(conn, owner, account_key, message_id, subject_key, reply_like, date_epoch, window_seconds):
    if not subject_key or window_seconds <= 0 or not date_epoch:
        return None
    reply_clause = "" if reply_like else "AND reply_like=1"
    row = conn.execute(
        f"""
        SELECT thread_id FROM {THREAD_REF_TABLE}
        WHERE owner=? AND account_key=? AND base_subject=? AND is_ghost=0
          AND message_id != ? AND date_epoch > 0
          AND ABS(date_epoch - ?) <= ? {reply_clause}
        ORDER BY ABS(date_epoch - ?) ASC
        LIMIT 1
        """,
        (owner, account_key, subject_key, message_id, date_epoch, window_seconds, date_epoch),
    ).fetchone()
    return row[0] if row else None


def link_messages(
    conn: sqlite3.Connection,
    owner: str,
    account_key: str,
    messages: list[dict],
    *,
    max_refs: int = DEFAULT_MAX_REFERENCES,
    subject_window_days: float = DEFAULT_SUBJECT_WINDOW_DAYS,
) -> None:
    """Thread ``messages`` (dicts with message_id, references, in_reply_to,
    subject, date_epoch) into the reference table. Caller commits."""
    owner = owner or ""
    account_key = account_key or ""
    window_seconds = max(0.0, float(subject_window_days or 0)) * 86400.0
    now = datetime.now(timezone.utc).isoformat()
    ordered = sorted(
        (m for m in messages if str(m.get("message_id") or "").strip()),
        key=lambda m: float(m.get("date_epoch") or 0),
    )
    for msg in ordered:
        mid = str(msg.get("message_id") or "").strip()
        refs = [r for r in reference_ids(msg.get("references"), msg.get("in_reply_to"), max_refs) if r != mid]
        in_reply_to = next(iter(message_ids_in(msg.get("in_reply_to"))), "")
        subject_key, reply_like = base_subject(msg.get("subject"))
        date_epoch = float(msg.get("date_epoch") or 0)
        existing = _lookup(conn, owner, account_key, [mid, *refs])
        own = existing.get(mid)
        if own and not own[1] and all(r in existing and existing[r][0] == own[0] for r in refs):
            continue  # already threaded exactly like this
        threads = sorted({tid for tid, _ in existing.values()})
        if threads:
            winner = threads[0]
            losers = threads[1:]
            for part in _chunks(losers):
                ph = ",".join("?" * len(part))
                conn.execute(
                    f"UPDATE {THREAD_REF_TABLE} SET thread_id=? "
                    f"WHERE owner=? AND account_key=? AND thread_id IN ({ph})",
                    [winner, owner, account_key, *part],
                )
        else:
            winner = None
            if not refs:
                winner = _subject_thread(
                    conn, owner, account_key, mid, subject_key, reply_like, date_epoch, window_seconds,
                )
            winner = winner or _new_thread_id(owner, account_key, mid)
        conn.execute(
            f"""
            INSERT INTO {THREAD_REF_TABLE}
            (owner, account_key, message_id, thread_id, is_ghost, in_reply_to,
             references_ids, base_subject, reply_like, date_epoch, updated_at)
            VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner, account_key, message_id) DO UPDATE SET
                thread_id=excluded.thread_id, is_ghost=0,
                in_reply_to=excluded.in_reply_to, references_ids=excluded.references_ids,
                base_subject=excluded.base_subject, reply_like=excluded.reply_like,
                date_epoch=excluded.date_epoch, updated_at=excluded.updated_at
            """,
            (owner, account_key, mid, winner, in_reply_to, " ".join(refs),
             subject_key, 1 if reply_like else 0, date_epoch, now),
        )
        conn.executemany(
            f"""
            INSERT OR IGNORE INTO {THREAD_REF_TABLE}
            (owner, account_key, message_id, thread_id, is_ghost, updated_at)
            VALUES (?, ?, ?, ?, 1, ?)
            """,
            [(owner, account_key, ref, winner, now) for ref in refs if ref not in existing],
        )


def linked_message_ids(conn: sqlite3.Connection, owner: str, account_key: str, message_ids: list[str]) -> set[str]:
    """The given Message-IDs that were threaded as real (non-ghost) messages."""
    ids = sorted({str(m or "").strip() for m in message_ids if str(m or "").strip()})
    return {mid for mid, (_tid, ghost) in _lookup(conn, owner or "", account_key or "", ids).items() if not ghost}


def thread_info(conn: sqlite3.Connection, owner: str, account_key: str, message_ids: list[str]) -> dict[str, tuple[str, int]]:
    """``{message_id: (thread_id, size)}``; size counts distinct indexed
    messages (any folder), so ghosts and stale rows are not counted."""
    ids = sorted({str(m or "").strip() for m in message_ids if str(m or "").strip()})
    if not ids:
        return {}
    owner = owner or ""
    account_key = account_key or ""
    by_mid = {mid: tid for mid, (tid, _ghost) in _lookup(conn, owner, account_key, ids).items()}
    tids = sorted(set(by_mid.values()))
    sizes: dict[str, int] = {}
    for part in _chunks(tids):
        ph = ",".join("?" * len(part))
        for tid, count in conn.execute(
            f"""
            SELECT r.thread_id, COUNT(DISTINCT i.message_id)
            FROM {THREAD_REF_TABLE} r
            JOIN email_message_index i
              ON i.owner=r.owner AND i.account_key=r.account_key AND i.message_id=r.message_id
            WHERE r.owner=? AND r.account_key=? AND r.thread_id IN ({ph})
            GROUP BY r.thread_id
            """,
            [owner, account_key, *part],
        ):
            sizes[tid] = int(count or 0)
    return {mid: (tid, max(1, sizes.get(tid, 0))) for mid, tid in by_mid.items()}


def thread_id_for(conn: sqlite3.Connection, owner: str, account_key: str, message_id: str) -> str | None:
    row = conn.execute(
        f"SELECT thread_id FROM {THREAD_REF_TABLE} WHERE owner=? AND account_key=? AND message_id=?",
        (owner or "", account_key or "", str(message_id or "").strip()),
    ).fetchone()
    return row[0] if row else None


def thread_member_rows(conn: sqlite3.Connection, owner: str, account_key: str, thread_id: str, limit: int) -> list[tuple]:
    """Indexed header rows of a thread across folders, oldest first.

    Columns: uid, message_id, subject, from_name, from_address, to_text,
    cc_text, date_iso, date_display, date_epoch, size, flags,
    has_attachments, folder, in_reply_to.
    """
    return conn.execute(
        f"""
        SELECT i.uid, i.message_id, i.subject, i.from_name, i.from_address, i.to_text,
               i.cc_text, i.date_iso, i.date_display, i.date_epoch, i.size, i.flags,
               i.has_attachments, i.folder, COALESCE(r.in_reply_to, '')
        FROM {THREAD_REF_TABLE} r
        JOIN email_message_index i
          ON i.owner=r.owner AND i.account_key=r.account_key AND i.message_id=r.message_id
        WHERE r.owner=? AND r.account_key=? AND r.thread_id=?
        ORDER BY i.date_epoch ASC, i.folder ASC, i.uid ASC
        LIMIT ?
        """,
        (owner or "", account_key or "", thread_id, max(1, int(limit))),
    ).fetchall()
