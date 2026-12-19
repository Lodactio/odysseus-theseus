"""Full-text search over notes: SQLite FTS5 with bm25 ranking, LIKE elsewhere.

`notes_fts` indexes each note's title, content and tags (`label`), with
`note_id` stored unindexed. Triggers on `notes` keep it in step with every
write (ORM, Core bulk updates and raw SQL alike), the same way
`chat_messages_fts` follows chat messages (core/database.py). The startup
migration creates it and backfills it whenever its row count drifts from the
notes table.

`search_notes(db, base_query, text)` narrows `base_query`, which the caller
has already scoped to the notes the caller may read, so FTS never widens
access. With FTS5 it ranks by `bm25()` (title weighted over tags over body)
and returns a `snippet()`; when FTS finds nothing, or the table is missing
(Postgres, or a SQLite build without FTS5), it prefilters with SQL `LIKE` and
then applies the original word matching in Python, so only candidate rows
are loaded.
"""

import logging
import re
from typing import List, Optional, Tuple

from sqlalchemy import and_, column, func, literal, literal_column, or_, table, text

from core.database import Note

logger = logging.getLogger(__name__)

FTS_TABLE = "notes_fts"
SNIPPET_TOKENS = 12
# bm25 column weights: title, content, label (note_id is unindexed).
_BM25_WEIGHTS = (10.0, 1.0, 5.0)

# Words that say "a note" rather than what it is about.
_STOPWORDS = frozenset({"the", "a", "an", "note", "notes", "checklist", "list", "todo", "todos"})


def install_notes_fts(conn) -> bool:
    """Create the FTS table and its triggers on a sqlite3 connection and backfill it.

    Returns False when this SQLite has no FTS5. The caller commits.
    """
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._odysseus_notes_fts5_probe USING fts5(content)")
        conn.execute("DROP TABLE IF EXISTS temp._odysseus_notes_fts5_probe")
    except Exception as e:
        logger.warning("notes FTS skipped; FTS5 unavailable: %s", e)
        return False
    tokenizer = "porter unicode61 remove_diacritics 2"
    try:
        conn.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS temp._odysseus_notes_tok_probe USING fts5(c, tokenize='{tokenizer}')")
        conn.execute("DROP TABLE IF EXISTS temp._odysseus_notes_tok_probe")
    except Exception:
        tokenizer = "porter unicode61"
    new_row = "COALESCE(new.title, ''), COALESCE(new.content, ''), COALESCE(new.label, ''), new.id"
    conn.executescript(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5(
            title, content, label, note_id UNINDEXED,
            tokenize='{tokenizer}'
        );

        DROP TRIGGER IF EXISTS notes_fts_ai;
        DROP TRIGGER IF EXISTS notes_fts_ad;
        DROP TRIGGER IF EXISTS notes_fts_au;

        CREATE TRIGGER notes_fts_ai AFTER INSERT ON notes BEGIN
            INSERT INTO {FTS_TABLE}(title, content, label, note_id) VALUES ({new_row});
        END;

        CREATE TRIGGER notes_fts_ad AFTER DELETE ON notes BEGIN
            DELETE FROM {FTS_TABLE} WHERE note_id = old.id;
        END;

        CREATE TRIGGER notes_fts_au AFTER UPDATE OF id, title, content, label ON notes BEGIN
            DELETE FROM {FTS_TABLE} WHERE note_id = old.id;
            INSERT INTO {FTS_TABLE}(title, content, label, note_id) VALUES ({new_row});
        END;
        """
    )
    notes = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    indexed = conn.execute(f"SELECT COUNT(*) FROM {FTS_TABLE}").fetchone()[0]
    if notes != indexed:
        # Notes are few next to chat messages: rebuild rather than reconcile.
        conn.execute(f"DELETE FROM {FTS_TABLE}")
        conn.execute(
            f"INSERT INTO {FTS_TABLE}(title, content, label, note_id) "
            "SELECT COALESCE(title, ''), COALESCE(content, ''), COALESCE(label, ''), id FROM notes"
        )
    return True


def has_notes_fts(db) -> bool:
    try:
        if db.get_bind().dialect.name != "sqlite":
            return False
        row = db.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:name LIMIT 1"),
            {"name": FTS_TABLE},
        ).first()
        return row is not None
    except Exception as e:
        logger.debug("notes_fts availability check failed: %s", e)
        return False


def _words(query: str) -> List[str]:
    return [w for w in re.findall(r"\w+", str(query or "").lower(), flags=re.UNICODE) if w.strip("_")]


def fts_match_query(query: str) -> Optional[str]:
    """Every meaningful word as a quoted prefix term, all required; None if no words."""
    words = _words(query)
    meaningful = [w for w in words if w not in _STOPWORDS] or words
    if not meaningful:
        return None
    return " ".join('"' + w.replace('"', '""') + '"*' for w in meaningful)


def search_tokens(value: str) -> List[str]:
    """Normalize lightweight singular/plural variants without fuzzy matching."""
    tokens = []
    for token in re.findall(r"[a-z0-9]+", str(value or "").lower()):
        if token in _STOPWORDS:
            continue
        if len(token) > 4 and token.endswith("ies"):
            token = token[:-3] + "y"
        elif len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
            token = token[:-1]
        tokens.append(token)
    return tokens


def _matches(note, query: str, query_terms: List[str]) -> bool:
    haystack = " ".join(str(part or "") for part in (note.title, note.content, note.label, note.items)).lower()
    if query in haystack:
        return True
    return bool(query_terms) and set(query_terms) <= set(search_tokens(haystack))


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_like(base_query, query: str) -> List[Tuple[Note, str]]:
    query = query.strip().lower()
    query_terms = search_tokens(query)
    haystack = (func.coalesce(Note.title, "") + literal(" ") + func.coalesce(Note.content, "")
                + literal(" ") + func.coalesce(Note.label, "") + literal(" ") + func.coalesce(Note.items, ""))
    # A superset of what _matches accepts: the whole query, or every word's
    # root (a normalized "grocery" also stands for "groceries").
    clauses = [haystack.ilike(f"%{_escape_like(query)}%", escape="\\")]
    if query_terms:
        roots = [t[:-1] if t.endswith("y") and len(t) > 3 else t for t in query_terms]
        clauses.append(and_(*(haystack.ilike(f"%{_escape_like(r)}%", escape="\\") for r in roots)))
    candidates = base_query.filter(or_(*clauses)).all()
    return [(n, "") for n in candidates if _matches(n, query, query_terms)]


def _search_fts(db, base_query, query: str) -> Optional[List[Tuple[Note, str]]]:
    match = fts_match_query(query)
    if not match or not has_notes_fts(db):
        return None
    fts = table(FTS_TABLE, column("note_id"))
    ref = literal_column(FTS_TABLE)
    q = (base_query
         .join(fts, fts.c.note_id == Note.id)
         .filter(ref.op("MATCH")(match))
         .add_columns(func.snippet(ref, -1, "", "", "…", SNIPPET_TOKENS))
         .order_by(None)
         .order_by(func.bm25(ref, *_BM25_WEIGHTS), Note.updated_at.desc()))
    try:
        rows = q.all()
    except Exception as e:
        logger.debug("notes FTS search failed; falling back to LIKE: %s", e)
        db.rollback()
        return None
    seen, out = set(), []
    for note, snippet in rows:
        if note.id in seen:
            continue
        seen.add(note.id)
        out.append((note, re.sub(r"\s+", " ", snippet or "").strip()))
    return out or None


def search_notes(db, base_query, query: str) -> List[Tuple[Note, str]]:
    """(note, snippet) pairs among `base_query` that match `query`, best first.

    The snippet is empty on the LIKE path, which keeps `base_query`'s order.
    """
    query = str(query or "").strip()
    if not query:
        return [(n, "") for n in base_query.all()]
    found = _search_fts(db, base_query, query)
    if found is not None:
        return found
    return _search_like(base_query, query)
