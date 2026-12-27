# routes/note_routes.py
"""Google Keep-style notes / checklists API."""

import contextlib
import hashlib
import json
import uuid
import logging
import functools
import threading
from collections import OrderedDict
from typing import Dict, Any, Optional, Sequence, Tuple

from fastapi import APIRouter, Depends, Body, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import case, func, or_
from pydantic import BaseModel

from core.database import SessionLocal, Note, NoteShare, NoteVersion, utcnow_naive
from core.note_writes import (
    NOTE_BODY_CONFLICT,
    NOTE_WRITE_ATTEMPTS,
    NoteChanged,
    NotePermissionRevoked,
    _callable_accepts_user,
    body_snapshot,
    commit_if_unchanged,
    commit_note_transaction,
    guard_note_body,
    note_body_revision,
    note_lifecycle_lease,
    size_refusal,
    sized_fields,
    stored_stamp,
    write_with_retry,
)
from core import notes_sharing as sharing
from core.note_agent_scope import UNDO_FIELDS, agent_edit_view, parse_undo, snapshot, undo_available
from core.note_tags import filter_by_tag
from core import note_trash
from core.note_reminders import (
    complete_repeat,
    normalize_repeat_from,
    repeats_from_completion,
    tasks_open,
    valid_zone,
)
from core.note_versions import (
    SOURCE_RESTORE,
    SOURCE_USER,
    apply_version,
    get_version,
    history_views,
    record_version,
    version_after,
    version_counts,
    version_view,
)
from core.notes_markdown import (
    normalize_note_color,
    append_task_line,
    apply_items_to_content,
    derive_note_type,
    effective_content,
    find_task_index,
    null_folded_field_error,
    fold_image_url,
    fold_legacy_columns,
    has_legacy_image,
    keep_task_lines,
    parse_task_lines,
    reminder_body,
    remove_image_line,
    toggle_task,
)
from core.middleware import INTERNAL_TOOL_USER
from src.agent_runtime.authority import person_only
from src.auth_helpers import require_privilege, require_user
from src.constants import (
    NOTE_MEDIA_ATTACHMENT_TYPES,
    NOTE_MEDIA_INLINE_TYPES,
    NOTE_VIEW_CACHE_MAX_CHARS,
    NOTE_VIEW_CACHE_SIZE,
)
from src.upload_handler import (
    extract_internal_upload_ids,
    reserve_upload_ids,
)

logger = logging.getLogger(__name__)

# What a 409 says when the note changed since the caller last read it (or
# a body write named no version to compare with): core.note_writes.NOTE_BODY_CONFLICT.


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


# Most note ids one reorder request may carry (a guard on request size).
REORDER_MAX_IDS = 5000


class NoteCreate(BaseModel):
    title: str = ""
    content: Optional[str] = None
    items: Optional[list] = None
    note_type: str = "note"
    color: Optional[str] = None
    label: Optional[str] = None
    pinned: bool = False
    due_date: Optional[str] = None
    # IANA zone the wall-clock due_date was written in (the browser's own).
    due_tz: Optional[str] = None
    source: str = "user"
    session_id: Optional[str] = None
    image_url: Optional[str] = None
    gallery_id: Optional[str] = None
    repeat: Optional[str] = "none"
    # "due" (default) or "completion": see core/note_reminders.py.
    repeat_from: Optional[str] = None
    sort_order: Optional[int] = None


class NoteUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    items: Optional[list] = None
    note_type: Optional[str] = None
    color: Optional[str] = None
    label: Optional[str] = None
    pinned: Optional[bool] = None
    archived: Optional[bool] = None
    due_date: Optional[str] = None
    due_tz: Optional[str] = None
    # Compare-and-swap for the reminder: when given, due_date/due_tz change
    # only if the note still has this due_date. A repeating reminder's
    # advance from the browser then can't step past one the server advanced.
    base_due_date: Optional[str] = None
    image_url: Optional[str] = None
    gallery_id: Optional[str] = None
    repeat: Optional[str] = None
    repeat_from: Optional[str] = None
    sort_order: Optional[int] = None
    agent_session_id: Optional[str] = None
    # Concurrency tokens; a body write must carry one (see update_note).
    # `body_revision` is the note's body revision as the client last read
    # it; `base_updated_at` the `updated_at` it last saw.
    body_revision: Optional[str] = None
    base_updated_at: Optional[str] = None
    # The content is the whole document: taken as written, tasks included.
    replace_content: bool = False


class VersionRestore(BaseModel):
    # The note version the client showed; another one gets a 409.
    base_updated_at: Optional[str] = None
    body_revision: Optional[str] = None


class TaskToggle(BaseModel):
    # One of the two is required (see toggle_item).
    body_revision: Optional[str] = None
    base_updated_at: Optional[str] = None
    # The task's text as the client saw it, so a stale index can't flip
    # another task.
    text: Optional[str] = None
    # The state the person asked for. A flip from a view that hasn't seen a
    # tick made elsewhere would undo it; a target state can't.
    done: Optional[bool] = None


class TaskAppend(BaseModel):
    text: str
    indent: Optional[int] = 0


class NoteShareRequest(BaseModel):
    users: list = []
    permission: Optional[str] = "view"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _derived_items(content: Optional[str]) -> Optional[list]:
    """The legacy `items` shape, read from the task lines in `content`."""
    tasks = parse_task_lines(content)
    if not tasks:
        return None
    return [
        {"index": t["index"], "text": t["text"], "done": t["done"], "indent": t["indent"]}
        for t in tasks
    ]


# Every list read derives the same content, items and type for every note.
# The derivation is a pure function of the stored columns, so it is kept for
# rows whose columns have not changed since the last read. The cache is
# bounded by rows and by the characters it holds (keys and results), so a few
# very long notes can't pin hundreds of megabytes.
class _SizedLru:
    def __init__(self, fn, max_entries: int, max_chars: int):
        self._fn = fn
        self._max_entries = max_entries
        self._max_chars = max_chars
        self._entries: "OrderedDict[tuple, tuple]" = OrderedDict()
        self._chars = 0
        self._lock = threading.Lock()
        functools.update_wrapper(self, fn)

    @staticmethod
    def _weight(key: tuple, value: tuple) -> int:
        content, items, _note_type, image_url = value
        weight = sum(len(part or "") for part in key)
        if content is not key[0]:
            weight += len(content or "")
        if image_url is not key[2]:
            weight += len(image_url or "")
        return weight + sum(len(item[1] or "") for item in items or ())

    def __call__(self, *key):
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None:
                self._entries.move_to_end(key)
                return hit[0]
        value = self._fn(*key)
        weight = self._weight(key, value)
        if weight > self._max_chars:
            return value
        with self._lock:
            if key not in self._entries:
                self._entries[key] = (value, weight)
                self._chars += weight
            while self._entries and (len(self._entries) > self._max_entries or self._chars > self._max_chars):
                _old, (_value, dropped) = self._entries.popitem(last=False)
                self._chars -= dropped
        return value

    def cache_clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._chars = 0

    def cache_info(self) -> Dict[str, int]:
        with self._lock:
            return {"entries": len(self._entries), "chars": self._chars,
                    "max_entries": self._max_entries, "max_chars": self._max_chars}


def _derive_view(
    content: Optional[str],
    legacy_items: Optional[str],
    image_url: Optional[str],
    note_type: Optional[str],
) -> Tuple[Optional[str], Optional[tuple], str, Optional[str]]:
    """(content, items, note_type, image_url) as a note payload shows them."""
    folded = effective_content(content, legacy_items, image_url)
    if not folded and content is None:
        folded = None
    # `image_url` is the legacy attachment record, shown as stored; the
    # image itself is a line in `content` (core.notes_markdown.fold_image_url).
    shown_image = image_url
    items = _derived_items(folded)
    frozen = tuple((i["index"], i["text"], i["done"], i["indent"]) for i in items) if items else None
    return folded, frozen, derive_note_type(note_type, folded), shown_image


_derived_view = _SizedLru(_derive_view, NOTE_VIEW_CACHE_SIZE, NOTE_VIEW_CACHE_MAX_CHARS)


def _refuse_oversize(fields: dict, before: Optional[dict] = None) -> None:
    """413 when the write would leave the note past a size limit (core.note_writes.size_refusal)."""
    refusal = size_refusal(fields, before)
    if refusal:
        raise HTTPException(413, detail=refusal)


def _write_image_url(note: Note, url: Optional[str]) -> None:
    """Change the legacy attachment, leaving unrelated Markdown alone."""
    previous = note.image_url
    note.image_url = url if (url or "").strip() else None
    if note.image_url:
        note.content = fold_image_url(note.content, note.image_url, replace=previous)
    elif previous:
        note.content = remove_image_line(note.content, previous)


def _note_access(user: Optional[str], note: Note, db) -> frozenset:
    """Capabilities `user` has on `note` (read/write/manage/share)."""
    return sharing.note_access(user, note, db)


def _note_to_dict(note: Note, user: Optional[str] = None, shares=None, version_count: int = 0) -> Dict[str, Any]:
    # `content` is the source of truth. `items`, `note_type` and a drawing's
    # `image_url` are derived from it so existing clients keep their shape.
    # A row the startup migration never folded (a non-SQLite database) shows
    # its legacy `items` and `image_url` the way the migration would store them.
    content, frozen_items, note_type, image_url = _derived_view(
        note.content, note.items, note.image_url, note.note_type,
    )
    items = (
        [{"index": i, "text": t, "done": d, "indent": n} for i, t, d, n in frozen_items]
        if frozen_items else None
    )
    ai_cls = None
    raw_ai = getattr(note, "ai_classification", None)
    if raw_ai:
        try:
            ai_cls = json.loads(raw_ai)
        except (json.JSONDecodeError, TypeError):
            ai_cls = None
    data = {
        "id": note.id,
        "owner": note.owner,
        "title": note.title,
        "content": content,
        "items": items,
        "note_type": note_type,
        "color": note.color,
        "label": note.label,
        "pinned": note.pinned,
        "archived": note.archived,
        "due_date": note.due_date,
        "due_tz": getattr(note, "due_tz", None),
        "source": note.source,
        "session_id": note.session_id,
        "sort_order": note.sort_order or 0,
        "image_url": note.image_url,
        "body_revision": note_body_revision(note),
        "gallery_id": getattr(note, "gallery_id", None),
        "repeat": note.repeat or "none",
        "repeat_from": getattr(note, "repeat_from", None) or "due",
        "ai_classification": ai_cls,
        "ai_content_hash": getattr(note, "ai_content_hash", None),
        "agent_session_id": getattr(note, "agent_session_id", None),
        "agent_edit": agent_edit_view(note),
        # How many earlier versions the history keeps (owner only; None for a collaborator).
        "version_count": version_count,
        "created_at": note.created_at.isoformat() if note.created_at else None,
        "updated_at": note.updated_at.isoformat() if note.updated_at else None,
    }
    data.update(sharing.sharing_fields(note, user, shares))
    if not data["is_owner"]:
        sharing.strip_owner_private(data)
    return data


def _note_dict_for(db, note: Note, user: Optional[str]) -> Dict[str, Any]:
    """One note's payload with its grants loaded."""
    return _note_to_dict(note, user, sharing.shares_by_note(db, [note.id]).get(note.id),
                         version_counts(db, [note.id]).get(note.id, 0))


def _note_conflict(db, note: Note, user: Optional[str], message: str = NOTE_BODY_CONFLICT) -> HTTPException:
    """The 409 a write answers when the note moved on since the caller read it, carrying the current note."""
    return HTTPException(409, detail={"message": message, "note": _note_dict_for(db, note, user)})


# Changes on every restart, so a client never keeps a list cached across an
# upgrade that changed the payload's shape.
_LIST_TAG_BOOT = uuid.uuid4().hex


def _list_tag(db, user: Optional[str], queries: Sequence[Any], params: Sequence[Any]) -> str:
    """An ETag for the notes list, from aggregates alone (no note is loaded).

    Every change a reader of the list could see moves one of them: an edit,
    pin, archive, reorder, trash or restore moves the note's `updated_at`
    (the column's onupdate); a note leaving the list lowers the count; a
    share added, changed or removed moves the shares' count or newest
    `updated_at`; a new version moves the versions' count or newest id.
    """
    parts: list = [_LIST_TAG_BOOT, user or "", *params]
    id_queries = []
    for q in queries:
        count, newest = q.with_entities(func.count(Note.id), func.max(Note.updated_at)).order_by(None).one()
        parts += [count, newest.isoformat() if newest else None]
        id_queries.append(q.with_entities(Note.id).order_by(None))
    ids = id_queries[0].union(*id_queries[1:]) if len(id_queries) > 1 else id_queries[0]
    ids = ids.subquery()
    share_count, share_newest = (db.query(func.count(NoteShare.id), func.max(NoteShare.updated_at))
                                 .filter(NoteShare.note_id.in_(db.query(ids.c[0]))).one())
    version_count, version_newest = (db.query(func.count(NoteVersion.id), func.max(NoteVersion.id))
                                     .filter(NoteVersion.note_id.in_(db.query(ids.c[0]))).one())
    parts += [share_count, share_newest.isoformat() if share_newest else None, version_count, version_newest]
    digest = hashlib.sha256(json.dumps(parts, default=str).encode("utf-8")).hexdigest()[:32]
    return '"' + digest + '"'


def _tag_matches(request: Request, etag: str) -> bool:
    sent = request.headers.get("if-none-match", "")
    return etag in [tag.strip().removeprefix("W/") for tag in sent.split(",")]


def _fold_legacy_columns(note: Note) -> None:
    """Move a row the startup migration skipped into content before a write.

    Shared with the agent tool (`core.notes_markdown.fold_legacy_columns`):
    unreadable `items` are left in place for the migration to retry.
    """
    fold_legacy_columns(note)


def _reminder_text_from_note(note: Note) -> tuple[str, str]:
    """Return the reminder title/body from a stored note row."""
    title = (note.title or "Note reminder").strip() or "Note reminder"
    return title, reminder_body(effective_content(note.content, note.items, getattr(note, "image_url", None)))



# ---------------------------------------------------------------------------
# Reminder dispatch lives in src/reminders/delivery.py, shared by every app
# that reminds. Re-exported here for callers that still import it from the
# notes routes.
# ---------------------------------------------------------------------------

from src.reminders.delivery import dispatch_reminder  # noqa: E402,F401
from src.reminders import delivery as reminder_delivery  # noqa: E402

# ---------------------------------------------------------------------------
# Router factory
# ---------------------------------------------------------------------------

def setup_note_routes(task_scheduler=None, upload_handler=None):
    # Expose the scheduler to module-level `dispatch_reminder` so reminders
    # can also push to the in-app notification queue (the polling system
    # turns each entry into a real browser Notification + the existing
    # tasks-tab badge / dot system).
    reminder_delivery.set_scheduler(task_scheduler)

    router = APIRouter(prefix="/api/notes", tags=["notes"])

    def _owner(request: Request) -> Optional[str]:
        # require_user, not bare get_current_user: a request that reaches
        # these owner-scoped routes with NO identity (auth-middleware
        # regression, SSRF from a sibling service) must fail closed (401)
        # when auth is configured — not be treated as the single-user mode
        # and handed blanket access to every account's notes. The documented
        # anonymous modes (AUTH_ENABLED=false, LOCALHOST_BYPASS on loopback,
        # unconfigured first-run) still resolve to None, the single-user
        # path. fire_reminder below already gated this way; the CRUD routes
        # did not.
        user = require_user(request) or None
        if user:
            auth_mgr = getattr(request.app.state, "auth_manager", None)
            if auth_mgr and hasattr(auth_mgr, "is_user_active") and not auth_mgr.is_user_active(user):
                raise HTTPException(403, "Account is inactive or pending deletion")
            if auth_mgr and hasattr(auth_mgr, "get_user_created_stamp"):
                created = auth_mgr.get_user_created_stamp(user)
                if created is not None and hasattr(request, "state"):
                    request.state.owner_created = created
        return user

    def _commit_note_route(
        db_session,
        user_name: Optional[str] = None,
        owner_name: Optional[str] = None,
        recipients: Optional[Sequence[str]] = None,
        user_creation_stamps: Optional[dict] = None,
    ):
        if db_session:
            try:
                commit_note_transaction(
                    db_session,
                    actor=user_name,
                    owner=owner_name,
                    recipients=recipients,
                    user_creation_stamps=user_creation_stamps,
                )
            except NotePermissionRevoked as exc:
                raise HTTPException(exc.status_code, exc.message)

    def _request_stamps(request: Request, user_name: Optional[str]) -> dict:
        # The account the request was admitted for (set by _owner): a write
        # for a same-named account created since is refused.
        stamps = {}
        owner_created = getattr(getattr(request, "state", None), "owner_created", None)
        if owner_created is not None and user_name:
            stamps[user_name] = owner_created
        return stamps

    def _lease(
        leases: contextlib.ExitStack,
        request: Request,
        db_session,
        user_name: Optional[str],
        owner_name: Optional[str] = None,
        recipients: Optional[Sequence[str]] = None,
    ) -> None:
        """Take the account lifecycle lock before this request's first SQL write.

        Held until `leases` closes (the route's `finally`), after the commit
        or the rollback, so the order is always lifecycle lock, then database.
        """
        try:
            leases.enter_context(note_lifecycle_lease(
                db_session,
                actor=user_name,
                owner=owner_name,
                recipients=recipients,
                user_creation_stamps=_request_stamps(request, user_name),
            ))
        except NotePermissionRevoked as exc:
            raise HTTPException(exc.status_code, exc.message)

    def _check_active_user_pre_commit(
        request: Request,
        user_name: Optional[str],
        db_session=None,
        owner_name: Optional[str] = None,
        recipients: Optional[Sequence[str]] = None,
    ):
        _commit_note_route(
            db_session,
            user_name=user_name,
            owner_name=owner_name,
            recipients=recipients,
            user_creation_stamps=_request_stamps(request, user_name),
        )

    def _checked_color(value):
        try:
            return normalize_note_color(value)
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    def _checked_repeat_from(value):
        try:
            return normalize_repeat_from(value)
        except ValueError as exc:
            raise HTTPException(422, str(exc))

    def _is_admin_or_single_user(request: Request, user: str | None) -> bool:
        if user == INTERNAL_TOOL_USER:
            return True
        if not user:
            # require_user() already admitted this request, which only happens
            # for auth-disabled, loopback-bypass, or unconfigured single-user
            # modes. There is no separate non-admin account boundary there.
            return True
        try:
            from core.auth import get_auth_manager
            auth_mgr = getattr(request.app.state, "auth_manager", None) or get_auth_manager()
            if not getattr(auth_mgr, "is_configured", True):
                return True
            return bool(auth_mgr.is_admin(user))
        except Exception:
            return False

    def _note_upload_refs(note: Note) -> set:
        """Uploads the stored note references: what the media route serves."""
        refs = extract_internal_upload_ids(effective_content(note.content, note.items, note.image_url) or "")
        refs |= extract_internal_upload_ids(note.image_url or "")
        refs |= extract_internal_upload_ids(note.color or "")
        return refs

    def _reserve_new_note_uploads(db, owner: Optional[str], before: set, note: Note) -> None:
        # Reserve from the note as it will be stored, not from the request
        # fields: the stored content is what the media route serves from, so
        # the two cannot disagree about which uploads the note references.
        # Only uploads this write introduces are reserved for the writer. The
        # ones already in the note were reserved when they were inserted, and
        # on a shared note they can belong to the owner or another
        # collaborator, so re-reserving them as the writer would refuse.
        missing_id = reserve_upload_ids(upload_handler, owner, _note_upload_refs(note) - before, db=db)
        if missing_id:
            raise HTTPException(409, f"Referenced upload is no longer available: {missing_id}")

    def _reserve_restored_uploads(db, user: Optional[str], before: set, note: Note) -> None:
        # A version holds only what the note once stored, so each upload a
        # restore brings back was reserved when someone who could edit the
        # note put it there, and on a shared note that can be a collaborator.
        # Reserve it for the account that owns it: reserving it as the
        # restoring owner would refuse a collaborator's image. One deleted
        # since has no owner to look up and is still refused.
        for upload_id in sorted(_note_upload_refs(note) - before):
            info = upload_handler.get_upload_info(upload_id) if upload_handler is not None else None
            owner = info.get("owner") if info else user
            if reserve_upload_ids(upload_handler, owner, {upload_id}, db=db):
                raise HTTPException(409, f"Referenced upload is no longer available: {upload_id}")

    def _load_note(db, note_id: str, user: Optional[str], need: str) -> tuple:
        """The note and the caller's capabilities, or the matching error.

        No read access is the same 404 as a missing note, so the route is not
        an existence oracle. A collaborator who can see the note but lacks
        `need` gets 403.
        """
        note = db.query(Note).filter(Note.id == note_id).first()
        if not note:
            raise HTTPException(404, "Note not found")
        caps = _note_access(user, note, db)
        if "read" not in caps:
            raise HTTPException(404, "Note not found")
        if need not in caps:
            raise HTTPException(403, "Only the note's owner can do that" if need in ("manage", "share")
                                else "This note is shared with you as view only")
        return note, caps

    def _sharing_user(request: Request) -> str:
        user = sharing.normalize_user(require_privilege(request, "can_share_notes"))
        if not user:
            raise HTTPException(400, "Sharing needs signed-in accounts")
        return user

    # --- LIST ---
    @router.get("")
    def list_notes(
        request: Request,
        archived: Optional[bool] = None,
        label: Optional[str] = None,
    ):
        user = _owner(request)
        db = SessionLocal()
        try:
            q = db.query(Note).filter(note_trash.live_note())
            if user is not None:
                q = q.filter(Note.owner == user)
            if archived is not None:
                q = q.filter(Note.archived == archived)
            else:
                q = q.filter(Note.archived == False)
            q = filter_by_tag(q, Note.label, label)
            # Notes shared with me follow, in the active view only: archiving
            # is the owner's filing, not something a collaborator browses.
            sq = None
            if user is not None and archived is not True:
                sq = sharing.shared_with_me_query(db, user).filter(Note.archived == False)  # noqa: E712
                sq = filter_by_tag(sq, Note.label, label)
            # The poll re-reads this every few seconds: answer 304 from
            # aggregates before loading any note when nothing changed.
            etag = _list_tag(db, user, [q] if sq is None else [q, sq], [archived, label])
            headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
            if _tag_matches(request, etag):
                return Response(status_code=304, headers=headers)
            # Archived view: most recently archived first. Active view: pin + manual order.
            if archived is True:
                notes = q.order_by(Note.updated_at.desc()).all()
            else:
                notes = q.order_by(Note.pinned.desc(), Note.sort_order.asc(), Note.updated_at.desc()).all()
            if sq is not None:
                notes += sq.order_by(Note.updated_at.desc()).all()
            grants = sharing.shares_by_note(db, [n.id for n in notes])
            counts = version_counts(db, [n.id for n in notes])
            payload = {
                "notes": [_note_to_dict(n, user, grants.get(n.id), counts.get(n.id, 0)) for n in notes],
                "me": user,
            }
        finally:
            db.close()
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return Response(content=body, media_type="application/json", headers=headers)

    # --- CREATE ---
    @router.post("")
    def create_note(request: Request, body: NoteCreate):
        user = _owner(request)
        body.color = _checked_color(body.color)
        repeat_from = _checked_repeat_from(body.repeat_from)
        # Checklist items and the legacy single image are written into the
        # markdown content. Keep the identity of a legacy attachment.
        content = body.content
        if body.items is not None:
            content = apply_items_to_content(content, body.items)
        if body.image_url:
            content = fold_image_url(content, body.image_url)
        _refuse_oversize({
            "title": body.title, "content": content, "label": body.label, "color": body.color,
            "due_date": body.due_date, "repeat": body.repeat, "note_type": body.note_type,
            "source": body.source, "session_id": body.session_id, "gallery_id": body.gallery_id,
        })
        db = SessionLocal()
        leases = contextlib.ExitStack()
        try:
            note = Note(
                id=str(uuid.uuid4()),
                owner=user,
                title=body.title,
                content=content,
                items=None,
                note_type=body.note_type,
                color=body.color,
                label=body.label,
                pinned=body.pinned,
                due_date=body.due_date,
                due_tz=valid_zone(body.due_tz) if body.due_date else None,
                source=body.source,
                session_id=body.session_id,
                image_url=body.image_url if (body.image_url or "").strip() else None,
                gallery_id=body.gallery_id,
                repeat=body.repeat or "none",
                repeat_from=repeat_from,
                sort_order=body.sort_order if body.sort_order is not None else 0,
            )
            _reserve_new_note_uploads(db, user, set(), note)
            _lease(leases, request, db, user, owner_name=user)
            db.add(note)
            db.flush()
            # Read before the commit, so the payload (and its body revision)
            # is the note this request wrote, not a later write's.
            result = _note_to_dict(note, user)
            _check_active_user_pre_commit(request, user, db_session=db, owner_name=user)
            return result
        finally:
            leases.close()
            db.close()

    # --- SHARE TARGETS ---
    # Declared before GET /{note_id} so the literal path is not taken as an id.
    # Usernames only, and only for accounts allowed to share. The list of
    # accounts is an admin's: everyone else shares by typing the exact
    # username (`directory: false` tells the popover to show that field).
    @router.get("/share-targets")
    def share_targets(request: Request):
        user = sharing.normalize_user(require_privilege(request, "can_share_notes"))
        if not user or not _is_admin_or_single_user(request, user):
            return {"users": [], "directory": False}
        names = sharing.known_usernames(getattr(request.app.state, "auth_manager", None)) or set()
        return {"users": [{"username": n} for n in sorted(names) if n != user], "directory": True}

    # --- GET ONE ---
    # --- TRASH ---
    @router.get("/trash")
    def list_trash(request: Request):
        """The caller's trashed notes, most recently trashed first."""
        user = _owner(request)
        db = SessionLocal()
        try:
            q = db.query(Note).filter(Note.deleted_at.isnot(None))
            if user is not None:
                q = q.filter(Note.owner == user)
            notes = q.order_by(Note.deleted_at.desc()).all()
            grants = sharing.shares_by_note(db, [n.id for n in notes])
            out = []
            for n in notes:
                data = _note_to_dict(n, user, grants.get(n.id))
                data["deleted_at"] = n.deleted_at.isoformat() if n.deleted_at else None
                out.append(data)
            return {"notes": out, "retention_days": note_trash.retention_days(), "me": user}
        finally:
            db.close()

    # --- VTODO EXPORT (read-only) ---
    # Declared before GET /{note_id} so the literal path is not taken as an id.
    @router.get("/export.ics")
    def export_notes_ics(request: Request):
        """The caller's own live, unarchived notes with a due date, as VTODOs."""
        from core.note_reminders import owner_zone
        from core.note_vtodo import notes_calendar_text

        user = _owner(request)
        db = SessionLocal()
        try:
            q = db.query(Note).filter(note_trash.live_note(), Note.archived == False)  # noqa: E712
            q = q.filter(Note.due_date.isnot(None), Note.due_date != "")
            if user is not None:
                q = q.filter(Note.owner == user)
            notes = q.order_by(Note.created_at.asc()).all()
            zones: Dict[str, Optional[str]] = {}

            def zone_for(note):
                if valid_zone(note.due_tz):
                    return note.due_tz
                key = note.owner or ""
                if key not in zones:
                    zones[key] = owner_zone(db, note.owner)
                return zones[key]

            text = notes_calendar_text(notes, zone_for)
        finally:
            db.close()
        return Response(
            content=text,
            media_type="text/calendar",
            headers={
                "Content-Disposition": 'attachment; filename="notes.ics"',
                "Cache-Control": "private, no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get("/{note_id}")
    def get_note(request: Request, note_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            note, _caps = _load_note(db, note_id, user, "read")
            return _note_dict_for(db, note, user)
        finally:
            db.close()

    # --- UPDATE ---
    @router.put("/{note_id}")
    def update_note(request: Request, note_id: str, body: NoteUpdate):
        """Change a note. A body write carries `body_revision` or `base_updated_at`.

        A write to the body (`content`, `items`, `image_url`, `note_type`)
        without either token is a 409 carrying the current note, so a client
        can't overwrite text it never saw. A stale token of either kind is
        the same 409. `body_revision` tolerates metadata changes made in the
        meantime (pin, colour, order); `base_updated_at` asks for exactly the
        version the client showed.
        """
        user = _owner(request)
        supplied = body.model_fields_set
        # Before the note is read, so the answer is the same for every id.
        refused = null_folded_field_error(body.model_dump(), supplied)
        if refused:
            raise HTTPException(422, refused)
        if body.replace_content and "content" not in supplied:
            raise HTTPException(422, "replace_content requires content")
        # Only when sent: assigning a field marks it as sent, and the
        # owner-only check below goes by the fields a request names.
        if "color" in supplied:
            body.color = _checked_color(body.color)
        if "repeat_from" in supplied:
            body.repeat_from = _checked_repeat_from(body.repeat_from)
        # A write that lost a race is re-applied to the newer row when it has
        # no base: one with `body_revision` re-checks that the body is still
        # the one it saw. One with `base_updated_at` asked for exactly that
        # version, so it gets the 409 the client handles.
        for _attempt in range(NOTE_WRITE_ATTEMPTS):
            try:
                return _update_note_once(user, note_id, body, _request_stamps(request, user))
            except NotePermissionRevoked as exc:
                raise HTTPException(exc.status_code, exc.message)
            except NoteChanged:
                if body.base_updated_at is not None:
                    break
        db = SessionLocal()
        try:
            note, _caps = _load_note(db, note_id, user, "read")
            raise _note_conflict(db, note, user)
        finally:
            db.close()

    def _stale_body_token(note: Note, base_updated_at: Optional[str], body_revision: Optional[str],
                          required: bool) -> bool:
        """Whether a write's concurrency token is missing (when `required`) or stale."""
        if required and base_updated_at is None and body_revision is None:
            return True
        current = note.updated_at.isoformat() if note.updated_at else None
        if base_updated_at is not None and base_updated_at != current:
            return True
        return body_revision is not None and body_revision != note_body_revision(note)

    def _guard_body(db, note: Note, expected: tuple, user: Optional[str] = None) -> bool:
        # Looked up at call time, so a test can pause or fail the guard.
        return guard_note_body(db, note, expected, user=user)

    def _update_note_once(user: Optional[str], note_id: str, body: NoteUpdate,
                          stamps: Optional[dict] = None) -> Dict[str, Any]:
        db = SessionLocal()
        leases = contextlib.ExitStack()
        try:
            supplied = body.model_fields_set
            # Read the stamp first: a write landing before the row is loaded
            # then fails the compare instead of being overwritten.
            stamp = stored_stamp(db, note_id)
            note, caps = _load_note(db, note_id, user, "write")
            # Before the version row, its pruning and the body guard: all write.
            leases.enter_context(note_lifecycle_lease(
                db, actor=user, owner=note.owner, user_creation_stamps=stamps))
            # Pin, archive, order, colour, tag, reminder and the agent-session
            # link are the owner's. The dedicated /pin and /archive routes are
            # owner-only, and this generic route must not be a side door.
            if "manage" not in caps:
                blocked = sharing.owner_only_fields_in(supplied)
                if blocked:
                    raise HTTPException(403, f"Only the note's owner can change: {', '.join(blocked)}")
            body_write = bool(supplied & {"content", "items", "image_url"})
            guarded = body_write or body.note_type is not None or body.body_revision is not None
            if _stale_body_token(note, body.base_updated_at, body.body_revision, body_write or body.note_type is not None):
                raise _note_conflict(db, note, user)
            expected_body = body_snapshot(note)

            refs_before = _note_upload_refs(note)
            before = snapshot(note)
            sizes_before = sized_fields(note)
            was_open = tasks_open(note)
            if body.title is not None:
                note.title = body.title
            # Omitted fields preserve their values; explicit null clears the
            # nullable fields used by the editor's removal controls.
            if body_write:
                _fold_legacy_columns(note)
            # The note window sends the whole document, flagged by
            # `replace_content` (or, from older windows, by `base_updated_at`):
            # its text is taken as written, tasks and attachment line included.
            replace = body.replace_content or ("content" in supplied and body.base_updated_at is not None)
            if "content" in supplied:
                if not replace and "items" not in supplied:
                    # Text on its own (an agent or API client that edited the
                    # prose) keeps the task lines.
                    note.content = keep_task_lines(note.content, body.content) or body.content
                else:
                    note.content = body.content
                if replace and "image_url" not in supplied:
                    if not has_legacy_image(note.content, note.image_url):
                        note.image_url = None
                    note.items = None
            # Writers that still send `items` (card edits, older API clients)
            # rewrite the task lines in place.
            if "items" in supplied:
                if note.content is not None or body.items:
                    note.content = apply_items_to_content(note.content, body.items or [])
                note.items = None
            # `image_url` names the legacy attachment, kept as a line in
            # content; a re-saved drawing replaces its image instead of stacking.
            if "image_url" in supplied:
                _write_image_url(note, body.image_url)
            elif "content" in supplied and note.image_url:
                note.content = fold_image_url(note.content, note.image_url)
            if body.note_type is not None:
                note.note_type = body.note_type
            if "color" in supplied:
                note.color = body.color
            if "label" in supplied:
                note.label = body.label
            if body.pinned is not None:
                note.pinned = body.pinned
            if body.archived is not None:
                note.archived = body.archived
            if "repeat_from" in supplied:
                note.repeat_from = body.repeat_from
            # A browser advancing a reminder it fired names the date it
            # steps from. One that waits for completion only moves when its
            # tasks are done (below), so that advance is not applied; the
            # answer carries the stored date for the browser to take.
            browser_advance = "base_due_date" in supplied
            if "due_date" in supplied and not (browser_advance and repeats_from_completion(note)) and (
                not browser_advance or (note.due_date or None) == (body.base_due_date or None)
            ):
                # The zone describes this due_date: a writer that names none
                # (an API client) leaves the server's fallback to decide.
                note.due_tz = valid_zone(body.due_tz) if body.due_date else None
                note.due_date = body.due_date
            if "gallery_id" in supplied:
                note.gallery_id = body.gallery_id
            if body.repeat is not None:
                note.repeat = body.repeat
            if body.sort_order is not None:
                note.sort_order = body.sort_order
            if "agent_session_id" in supplied:
                note.agent_session_id = body.agent_session_id
            if body_write and "due_date" not in supplied:
                # Ticking the last open task of a repeat-from-completion note
                # moves its reminder on, in this write's compare-and-swap.
                complete_repeat(db, note, was_open, by=user)

            _refuse_oversize(sized_fields(note), sizes_before)
            _reserve_new_note_uploads(db, user, refs_before, note)
            record_version(db, note, before, SOURCE_USER, author=user)
            # Right before the compare-and-swap: the guard takes the write lock.
            if guarded and not _guard_body(db, note, expected_body, user=user):
                db.rollback()
                raise NoteChanged(note_id)
            if _callable_accepts_user(commit_if_unchanged):
                commit_if_unchanged(db, note, stamp, user=user)
            else:
                commit_if_unchanged(db, note, stamp)
            db.refresh(note)
            return _note_dict_for(db, note, user)
        finally:
            leases.close()
            db.close()

    # --- UNDO THE LAST AGENT EDIT ---
    @router.post("/{note_id}/agent-undo")
    def undo_agent_edit(request: Request, note_id: str):
        """Put back the note as it was before its last agent edit (core.note_agent_scope.UNDO_FIELDS).

        Only while the note still holds exactly what the agent wrote: after
        anyone else's change it answers 409 with the note as it is, and
        nothing is undone. Owner only, like the runs themselves.
        """
        user = _owner(request)
        db = SessionLocal()
        leases = contextlib.ExitStack()
        try:
            stamp = stored_stamp(db, note_id)
            note, _caps = _load_note(db, note_id, user, "manage")
            _lease(leases, request, db, user, owner_name=note.owner)
            undo = parse_undo(note.agent_undo)
            if not undo:
                raise HTTPException(404, "No agent edit to undo")
            if not undo_available(note, undo):
                raise HTTPException(409, detail={"message": "The note changed after the agent's edit",
                                                 "note": _note_dict_for(db, note, user)})
            before = snapshot(note)
            for field, value in undo["before"].items():
                if field in UNDO_FIELDS:
                    setattr(note, field, value)
            note.agent_undo = None
            # What the agent wrote stays in the history, so the Undo can be undone.
            record_version(db, note, before, SOURCE_RESTORE, author=user)
            try:
                commit_if_unchanged(db, note, stamp)
            except NoteChanged:
                db.expire_all()
                note, _caps = _load_note(db, note_id, user, "read")
                raise _note_conflict(db, note, user)
            except NotePermissionRevoked as exc:
                raise HTTPException(exc.status_code, exc.message)
            db.refresh(note)
            return _note_dict_for(db, note, user)
        finally:
            leases.close()
            db.close()

    # --- VERSION HISTORY (core.note_versions) ---
    @router.get("/{note_id}/versions")
    def list_note_versions(request: Request, note_id: str):
        """The note's earlier versions, newest first, without their full text. Owner only."""
        user = _owner(request)
        db = SessionLocal()
        try:
            note, _caps = _load_note(db, note_id, user, "manage")
            return {"versions": history_views(db, note, user)}
        finally:
            db.close()

    @router.get("/{note_id}/completions")
    def list_note_completions(request: Request, note_id: str, limit: int = Query(50, ge=1, le=1000)):
        """Finished rounds of a repeat-from-completion note, newest first.

        Each round holds the checklist as it was ticked, the occurrence's due
        date and the date the reminder moved to (core/note_completions.py).
        Anyone who can read the note can read its rounds.
        """
        user = _owner(request)
        db = SessionLocal()
        try:
            note, _caps = _load_note(db, note_id, user, "read")
            from core.note_completions import list_completions
            return {"completions": list_completions(db, note.id, limit=limit)}
        finally:
            db.close()

    @router.get("/{note_id}/versions/{version_id}")
    def get_note_version(request: Request, note_id: str, version_id: int):
        user = _owner(request)
        db = SessionLocal()
        try:
            note, _caps = _load_note(db, note_id, user, "manage")
            row = get_version(db, note.id, version_id)
            if row is None:
                raise HTTPException(404, "Version not found")
            # `after`: the note as this change left it, so the history shows the change itself.
            return {**version_view(row, note, full=True), "after": version_after(db, note, row)}
        finally:
            db.close()

    @router.post("/{note_id}/versions/{version_id}/restore")
    def restore_note_version(request: Request, note_id: str, version_id: int,
                             body: Optional[VersionRestore] = Body(default=None)):
        """Put a version back. The state it replaces becomes a version, so this can be undone too.

        With `base_updated_at` (or `body_revision`), only onto that version of the note; a note
        that changed meanwhile (then, or while restoring) is a 409 carrying
        the note as it is, and nothing is restored. An upload the version
        shows that has since been deleted is a 409 as well.
        """
        user = _owner(request)
        db = SessionLocal()
        leases = contextlib.ExitStack()
        try:
            stamp = stored_stamp(db, note_id)
            note, _caps = _load_note(db, note_id, user, "manage")
            _lease(leases, request, db, user, owner_name=note.owner)
            row = get_version(db, note.id, version_id)
            if row is None:
                raise HTTPException(404, "Version not found")
            if body is not None and _stale_body_token(note, body.base_updated_at, body.body_revision, False):
                raise _note_conflict(db, note, user)
            refs_before = _note_upload_refs(note)
            before = snapshot(note)
            apply_version(note, row)
            _reserve_restored_uploads(db, user, refs_before, note)
            kept = record_version(db, note, before, SOURCE_RESTORE, author=user)
            try:
                commit_if_unchanged(db, note, stamp)
            except NoteChanged:
                db.expire_all()
                note, _caps = _load_note(db, note_id, user, "read")
                raise _note_conflict(db, note, user)
            except NotePermissionRevoked as exc:
                raise HTTPException(exc.status_code, exc.message)
            db.refresh(note)
            # The note, plus the version this restore kept of what it replaced:
            # restoring that one undoes the restore.
            return {**_note_dict_for(db, note, user), "undo_version_id": kept.id if kept is not None else None}
        finally:
            leases.close()
            db.close()

    # --- DELETE ---
    @router.delete("/{note_id}")
    def delete_note(request: Request, note_id: str):
        user = _owner(request)
        db = SessionLocal()
        leases = contextlib.ExitStack()
        try:
            # Owner only. A collaborator leaves through DELETE /{id}/share/{me}.
            note, _caps = _load_note(db, note_id, user, "manage")
            _lease(leases, request, db, user, owner_name=note.owner)
            # To the Trash, or gone at once when the retention is 0.
            trashed = note_trash.trash_note(db, note)
            _check_active_user_pre_commit(request, user, db_session=db, owner_name=getattr(note, "owner", None))
            return {"ok": True, "trashed": trashed}
        finally:
            leases.close()
            db.close()

    def _load_trashed(db, note_id: str, user: Optional[str]) -> Note:
        """A note in the caller's Trash; 404 for anything else (only the owner sees it)."""
        note = db.query(Note).filter(Note.id == note_id, Note.deleted_at.isnot(None)).first()
        if note is None or not sharing.is_owner(user, note):
            raise HTTPException(404, "Note not found in the Trash")
        return note

    # --- RESTORE FROM THE TRASH ---
    @router.post("/{note_id}/restore")
    def restore_trashed_note(request: Request, note_id: str):
        user = _owner(request)
        db = SessionLocal()
        leases = contextlib.ExitStack()
        try:
            note = _load_trashed(db, note_id, user)
            _lease(leases, request, db, user, owner_name=note.owner)
            note_trash.restore_note(note)
            _check_active_user_pre_commit(request, user, db_session=db, owner_name=getattr(note, "owner", None))
            db.refresh(note)
            return _note_dict_for(db, note, user)
        finally:
            leases.close()
            db.close()

    # --- DELETE FOR GOOD (from the Trash) ---
    @router.delete("/{note_id}/purge")
    def purge_trashed_note(request: Request, note_id: str):
        user = _owner(request)
        db = SessionLocal()
        leases = contextlib.ExitStack()
        try:
            note = _load_trashed(db, note_id, user)
            _lease(leases, request, db, user, owner_name=note.owner)
            note_trash.purge_note(db, note)
            _check_active_user_pre_commit(request, user, db_session=db, owner_name=getattr(note, "owner", None))
            return {"ok": True}
        finally:
            leases.close()
            db.close()

    # --- TOGGLE PIN ---
    @router.post("/{note_id}/pin")
    def toggle_pin(request: Request, note_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            note, _caps = _load_note(db, note_id, user, "manage")
            note.pinned = not note.pinned
            _check_active_user_pre_commit(request, user, db_session=db, owner_name=getattr(note, "owner", None))
            return {"ok": True, "pinned": note.pinned}
        finally:
            db.close()

    # --- TOGGLE ARCHIVE ---
    @router.post("/{note_id}/archive")
    def toggle_archive(request: Request, note_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            note, _caps = _load_note(db, note_id, user, "manage")
            note.archived = not note.archived
            _check_active_user_pre_commit(request, user, db_session=db, owner_name=getattr(note, "owner", None))
            return {"ok": True, "archived": note.archived}
        finally:
            db.close()

    # --- TOGGLE CHECKLIST ITEM ---
    @router.post("/{note_id}/items/{index}/toggle")
    def toggle_item(request: Request, note_id: str, index: int, body: Optional[TaskToggle] = Body(default=None)):
        """Flip one task. The body carries `body_revision` or `base_updated_at`.

        Without either token, or with a stale one, the answer is a 409
        carrying the current note: a positional flip computed from another
        version of the checklist could tick the wrong task. `text` is the
        task's text as the client saw it; a task that is gone (or now
        ambiguous) is the same 409. With `body_revision` the flip is
        re-applied when a metadata-only write lands first. With `done`, the
        task is set to that state rather than flipped, so a tick from a view
        that is behind can't undo the same tick made elsewhere.
        """
        user = _owner(request)
        wanted = body.text if body else None
        db = SessionLocal()
        try:
            def load():
                return _load_note(db, note_id, user, "write")[0]

            def flip(note):
                if _stale_body_token(note, body.base_updated_at if body else None,
                                     body.body_revision if body else None, True):
                    raise _note_conflict(db, note, user)
                before = snapshot(note)
                was_open = tasks_open(note)
                _fold_legacy_columns(note)
                if not parse_task_lines(note.content):
                    raise HTTPException(400, "Note has no checklist items")
                target = find_task_index(note.content, index, wanted)
                if target is None:
                    raise _note_conflict(db, note, user, "That checklist item changed elsewhere")
                try:
                    note.content, item = toggle_task(note.content, target, body.done if body else None)
                except IndexError:
                    raise HTTPException(400, f"Item index {index} out of range")
                complete_repeat(db, note, was_open, by=user)
                record_version(db, note, before, SOURCE_USER, author=user)
                return item

            try:
                note, item = write_with_retry(db, note_id, load, flip, guard=_guard_body, user=user,
                                              user_creation_stamps=_request_stamps(request, user))
            except NotePermissionRevoked as exc:
                raise HTTPException(exc.status_code, exc.message)
            except NoteChanged:
                note = load()
                raise _note_conflict(db, note, user)
            data = _note_dict_for(db, note, user)
            return {"ok": True, "item": item, "items": data["items"], "note": data}
        finally:
            db.close()

    # --- APPEND CHECKLIST ITEM ---
    @router.post("/{note_id}/items")
    def append_item(request: Request, note_id: str, body: TaskAppend):
        """Append one open task line server-side.

        Quick-add used to PUT the whole checklist, which raced any other
        write to the same note. This reads the stored content and adds the
        line in one transaction. An append can't overwrite anything, so it
        takes no token: a lost race re-reads the row and appends again.
        """
        user = _owner(request)
        text = " ".join((body.text or "").split())
        if not text:
            raise HTTPException(400, "text required")
        db = SessionLocal()
        try:
            def load():
                return _load_note(db, note_id, user, "write")[0]

            def add(note):
                refs_before = _note_upload_refs(note)
                before = snapshot(note)
                _fold_legacy_columns(note)
                note.content, item = append_task_line(note.content, text, body.indent or 0)
                _refuse_oversize({"content": note.content}, before)
                _reserve_new_note_uploads(db, user, refs_before, note)
                record_version(db, note, before, SOURCE_USER, author=user)
                return item

            try:
                note, item = write_with_retry(db, note_id, load, add, guard=_guard_body, user=user,
                                              user_creation_stamps=_request_stamps(request, user))
            except NotePermissionRevoked as exc:
                raise HTTPException(exc.status_code, exc.message)
            except NoteChanged:
                note = load()
                raise _note_conflict(db, note, user)
            return {"ok": True, "item": item, "note": _note_dict_for(db, note, user)}
        finally:
            db.close()

    # --- SHARING ---
    @router.get("/{note_id}/shares")
    def list_shares(request: Request, note_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            note, _caps = _load_note(db, note_id, user, "share")
            grants = sharing.shares_by_note(db, [note.id]).get(note.id, [])
            return {"shared_with": sharing.roster(grants)}
        finally:
            db.close()

    @router.post("/{note_id}/share", dependencies=[Depends(person_only)])
    def share_note(request: Request, note_id: str, body: NoteShareRequest):
        """Grant `view` or `edit` to accounts on this instance (owner only).

        Upserts: sharing again with another permission flips it. Names are
        matched case-insensitively. A name with no account refuses the whole
        request with 404 and writes nothing; the owner and blanks are skipped
        and reported back.
        """
        user = _sharing_user(request)
        permission = sharing.normalize_permission(body.permission)
        if permission is None:
            raise HTTPException(400, "permission must be 'view' or 'edit'")
        db = SessionLocal()
        leases = contextlib.ExitStack()
        try:
            note, _caps = _load_note(db, note_id, user, "share")
            valid = sharing.known_usernames(getattr(request.app.state, "auth_manager", None))
            if valid is None:
                raise HTTPException(503, "Authentication service unavailable")
            requested = [sharing.normalize_user(u) for u in (body.users or []) if isinstance(u, str)]
            # Without the account list, a person types the name, so a typo
            # has to say so rather than look shared. One message for every
            # unknown name.
            if any(name and name not in valid for name in requested):
                raise HTTPException(404, sharing.NO_SUCH_ACCOUNT)
            # upsert_shares autoflushes each new grant as it queries the next.
            _lease(leases, request, db, user, owner_name=note.owner, recipients=requested)
            written = sharing.upsert_shares(db, note, requested, permission, valid)
            _check_active_user_pre_commit(
                request,
                user,
                db_session=db,
                owner_name=getattr(note, "owner", None),
                recipients=requested,
            )
            grants = sharing.shares_by_note(db, [note.id]).get(note.id, [])
            return {
                "ok": True,
                "shared": written,
                "skipped": [u for u in requested if u and u not in written],
                "shared_with": sharing.roster(grants),
            }
        finally:
            leases.close()
            db.close()

    @router.delete("/{note_id}/share/{username}")
    def unshare_note(request: Request, note_id: str, username: str):
        """The owner removes anyone; a collaborator can only remove themselves."""
        user = _owner(request)
        target = sharing.normalize_user(username)
        db = SessionLocal()
        leases = contextlib.ExitStack()
        try:
            note, caps = _load_note(db, note_id, user, "read")
            leaving = bool(user) and target == sharing.normalize_user(user) and "share" not in caps
            if "share" not in caps and not leaving:
                raise HTTPException(403, "Only the note's owner can remove other people")
            _lease(leases, request, db, user, owner_name=note.owner)
            sharing.remove_share(db, note.id, target)
            _check_active_user_pre_commit(request, user, db_session=db, owner_name=getattr(note, "owner", None))
            return {"ok": True, "left": leaving}
        finally:
            leases.close()
            db.close()

    # --- NOTE-SCOPED MEDIA ---
    @router.get("/{note_id}/media/{upload_id}")
    def note_media(request: Request, note_id: str, upload_id: str):
        """An image in a note, for anyone who can read the note.

        `/api/upload/{id}` is owner-only, so on a shared note the owner's and
        each collaborator's uploads would break for the others. This serves an
        upload only when the note's content references it and the upload
        belongs to the note's owner or a current collaborator, so read access
        to a note never reaches an upload the note does not show, nor one a
        stranger's reference points at. An image a collaborator added stops
        loading here once they leave the note or are removed from it.
        """
        user = _owner(request)
        if upload_handler is None or not upload_handler.validate_upload_id(upload_id):
            raise HTTPException(404, "File not found")
        db = SessionLocal()
        try:
            note, _caps = _load_note(db, note_id, user, "read")
            referenced = extract_internal_upload_ids(effective_content(note.content, note.items, note.image_url) or "")
            referenced |= extract_internal_upload_ids(note.image_url or "")
            # Whose uploads this note may show: its owner's and its current
            # collaborators'. A reference alone is not enough, because not
            # every writer of note content reserves what it references.
            allowed_owners = {sharing.normalize_user(note.owner)}
            allowed_owners |= {
                sharing.normalize_user(share.shared_with)
                for share in sharing.shares_by_note(db, [note.id]).get(note.id, [])
            }
        finally:
            db.close()
        if upload_id not in referenced:
            raise HTTPException(404, "File not found")
        from routes.upload_routes import UPLOAD_RESPONSE_HEADERS, resolve_upload_file_path
        from fastapi.responses import FileResponse
        info = upload_handler.get_upload_info(upload_id) or {}
        if not info or sharing.normalize_user(info.get("owner")) not in allowed_owners:
            raise HTTPException(404, "File not found")
        path = resolve_upload_file_path(upload_handler, upload_id)
        import mimetypes as _mt
        mime = str(info.get("mime") or _mt.guess_type(path)[0] or "").split(";")[0].strip().lower()
        # Notes show uploads as images only. Any other type is refused rather
        # than served inline from this origin.
        headers = dict(UPLOAD_RESPONSE_HEADERS)
        if mime in NOTE_MEDIA_ATTACHMENT_TYPES:
            headers["Content-Disposition"] = "attachment"
        elif mime not in NOTE_MEDIA_INLINE_TYPES:
            raise HTTPException(404, "File not found")
        return FileResponse(path, media_type=mime, headers=headers)

    # --- FIRE REMINDER ---
    @router.post("/fire-reminder")
    async def fire_reminder(request: Request):
        """Dispatch a reminder according to user settings.

        Called by the frontend when a reminder fires. Optionally generates an
        LLM synthesis line and/or sends an email through configured SMTP.
        Returns {synthesis, email_sent}.
        """
        # Gate against anonymous callers — LLM synthesis can burn tokens.
        user = require_user(request)
        body = await request.json()
        note_id = str(body.get("note_id") or "").strip()
        if not note_id:
            raise HTTPException(400, "note_id required")

        caller = _owner(request)
        is_test = note_id.startswith("test-")
        is_admin = _is_admin_or_single_user(request, user or caller)
        _override: dict = {}
        if is_test:
            if not is_admin:
                raise HTTPException(403, "Admin only")
            title, note_body, _override = reminder_delivery.test_request(body)
        else:
            db = SessionLocal()
            try:
                note = db.query(Note).filter(Note.id == note_id, note_trash.live_note()).first()
                if not note:
                    raise HTTPException(404, "Note not found")
                if caller is not None and note.owner != caller:
                    raise HTTPException(404, "Note not found")
                title, note_body = _reminder_text_from_note(note)
            finally:
                db.close()

        return await dispatch_reminder(
            title=title, note_body=note_body, note_id=note_id,
            owner=caller or "",
            queue_browser=False,
            settings_override=_override or None,
        )

    # --- REORDER NOTES ---
    @router.post("/reorder")
    async def reorder_notes(request: Request):
        """Update sort_order for a list of note IDs in the order provided."""
        user = _owner(request)
        body = await request.json()
        ids = body.get("ids", [])
        if not isinstance(ids, list):
            raise HTTPException(400, "ids must be a list")
        # v2 review HIGH-12: drop the legacy `(owner == user) | (owner ==
        # None)` OR which let an authenticated user silently reorder
        # every legacy-null-owner note belonging to other accounts. In
        # an unconfigured (single-user) auth deploy the OR is still safe
        # because there's no second user to attack; we keep that branch
        # explicit and gated on AuthManager.is_configured.
        try:
            from core.auth import get_auth_manager
            auth_mgr = getattr(request.app.state, "auth_manager", None) or get_auth_manager()
            _allow_null = not auth_mgr.is_configured
        except Exception:
            _allow_null = False
        if len(ids) > REORDER_MAX_IDS:
            raise HTTPException(400, f"At most {REORDER_MAX_IDS} note ids can be reordered at once")
        # Position of each id; a repeated id takes its last position.
        order = {nid: i for i, nid in enumerate(ids) if isinstance(nid, str)}
        db = SessionLocal()
        leases = contextlib.ExitStack()
        try:
            _lease(leases, request, db, user)
            if order:
                new_order = case(order, value=Note.id)
                q = db.query(Note).filter(
                    Note.id.in_(list(order)),
                    note_trash.live_note(),
                    # Only notes that move, so the others keep their updated_at.
                    or_(Note.sort_order.is_(None), Note.sort_order != new_order),
                )
                if user is not None:
                    if _allow_null:
                        q = q.filter((Note.owner == user) | (Note.owner == None))  # noqa: E711
                    else:
                        q = q.filter(Note.owner == user)
                # One UPDATE; the new updated_at moves the list ETag for other tabs.
                q.update({Note.sort_order: new_order, Note.updated_at: utcnow_naive()},
                         synchronize_session=False)
            _check_active_user_pre_commit(request, user, db_session=db)
            return {"ok": True, "count": len(ids)}
        finally:
            leases.close()
            db.close()

    return router
