import os
import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse
from sqlalchemy import DDL, event, create_engine, BigInteger, Column, String, Text, Boolean, DateTime, Integer, Float, ForeignKey, JSON, Index, UniqueConstraint, func, inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.types import TypeDecorator
from sqlalchemy.ext.declarative import declarative_base, declared_attr
from sqlalchemy.orm import relationship, sessionmaker, backref, deferred

from src.runtime_paths import get_app_root
from core.platform_compat import safe_chmod, IS_WINDOWS
from src.flag_values import TRUTHY_VALUES

logger = logging.getLogger(__name__)

# Create base class for declarative models
Base = declarative_base()


# SQLite lock wait. The PRAGMA busy_timeout=30000 (ms) statement below
# encodes the same 30 seconds.
_SQLITE_BUSY_TIMEOUT_SECONDS = 30.0
# Rows streamed per batch while re-encrypting session headers.
_MIGRATION_YIELD_PER = 1000
_MIGRATION_BATCH_SIZE = 100
_DEFAULT_SESSION_CLEANUP_DAYS = 30
# Upcoming calendar events: look-ahead window and maximum returned.
_UPCOMING_EVENTS_HORIZON_DAYS = 60
_UPCOMING_EVENTS_LIMIT = 40


def utcnow_naive() -> datetime:
    """Return naive UTC for existing DateTime columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TimestampMixin:
    """Mixin that adds timestamp fields to models"""
    @declared_attr
    def created_at(cls):
        return Column(DateTime, default=utcnow_naive, nullable=False)
    
    @declared_attr
    def updated_at(cls):
        return Column(DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False)

# Ensure the writable data directory exists before SQLite connects.
from src.constants import DATA_DIR, AUTH_FILE, USER_PREFS_FILE, SETTINGS_FILE
from src.constants import DEFAULT_IMAP_PORT as _DEFAULT_IMAP_PORT, DEFAULT_SMTP_PORT as _DEFAULT_SMTP_PORT
from src.task_states import TASK_RUN_STATUS_RUNNING, TASK_RUN_STATUS_SUCCESS, TASK_STATUS_ACTIVE
Path(DATA_DIR).mkdir(parents=True, exist_ok=True)


def _default_database_url() -> str:
    return f"sqlite:///{Path(DATA_DIR) / 'app.db'}"


def _normalize_sqlite_url(url: str) -> str:
    """Resolve relative ordinary SQLite paths without rewriting URI filenames."""
    try:
        parsed = make_url(url)
    except Exception:
        return url

    if parsed.get_backend_name() != "sqlite":
        return url

    db_path = parsed.database
    if (
        not db_path
        or db_path == ":memory:"
        or str(db_path).lower().startswith("file:")
        or os.path.isabs(str(db_path))
    ):
        return url

    absolute_path = (Path(get_app_root()) / str(db_path)).resolve().as_posix()
    return parsed.set(database=absolute_path).render_as_string(
        hide_password=False
    )


def _normalize_database_url(url: str) -> str:
    """Keep bare PostgreSQL URLs on the driver shipped with the application."""
    # SQLAlchemy 2.1 changed its default to psycopg (version 3).
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url.removeprefix("postgresql://")
    return _normalize_sqlite_url(url)


# Get database URL from environment, default to SQLite in DATA_DIR
DATABASE_URL = _normalize_database_url(os.getenv("DATABASE_URL", _default_database_url()))

# Create engine
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": _SQLITE_BUSY_TIMEOUT_SECONDS}
    if make_url(DATABASE_URL).get_backend_name() == "sqlite" else {},
)


# Sidecar files SQLite can create next to the main DB. -journal is the default
# rollback journal; -wal/-shm appear once WAL is enabled. Each can hold copies of
# secret-bearing pages, so they get the same 0o600 lockdown as the DB itself.
_SQLITE_SIDECARS = ("-journal", "-wal", "-shm")


def _sqlite_db_path(url) -> Optional[str]:
    """Return the filesystem path for a file-backed SQLite URL.

    SQLite query parameters such as ``mode=memory`` only affect filename
    semantics when SQLAlchemy enables URI handling with ``uri=true``. Ordinary
    file URLs must therefore remain file-backed even when they contain a query
    parameter named ``mode``.

    For SQLite ``file:`` URIs, an empty authority or ``localhost`` identifies a
    local path. Other authorities are retained as UNC-style paths.
    """
    if url.get_backend_name() != "sqlite":
        return None

    db_path = url.database
    if not db_path or db_path == ":memory:":
        return None

    db_path = str(db_path)
    query = {
        str(key).lower(): str(value).strip().lower()
        for key, value in dict(getattr(url, "query", {}) or {}).items()
    }
    uri_enabled = query.get("uri") in TRUTHY_VALUES
    is_file_uri = db_path.lower().startswith("file:")

    if not uri_enabled or not is_file_uri:
        return db_path

    if (
        db_path.lower().startswith("file::memory:")
        or query.get("mode") == "memory"
    ):
        return None

    parsed = urlparse(db_path)
    fs_path = parsed.path or ""
    if not fs_path or fs_path == ":memory:":
        return None

    authority = parsed.netloc
    if authority and authority.lower() != "localhost":
        fs_path = f"//{authority}{fs_path}"

    return unquote(fs_path)

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


# Listening on the Engine class ensures this listener fires for all Engine
# instances created within the process, not just the primary application engine.
# The isinstance(sqlite3.Connection) check ensures that this PRAGMA foreign_keys=ON
# configuration remains a no-op when using non-SQLite database backends.
@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()


class EncryptedText(TypeDecorator):
    """Text column transparently encrypted at rest via src.secret_storage.

    Writes are Fernet-encrypted (`enc:` prefix); reads decrypt back to
    plaintext, so all consumers use the column normally. Legacy plaintext
    rows pass through unchanged until their next write (a startup migration
    encrypts them). Protects the SQLite file at rest (stolen backup / leaked
    image), not a live process that can read the key.
    """
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        from src.secret_storage import encrypt
        return encrypt(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        from src.secret_storage import decrypt
        return decrypt(value)


class EncryptedJSON(TypeDecorator):
    """JSON dict column transparently encrypted at rest via src.secret_storage.

    Uses TEXT storage (SQLite and PostgreSQL compatible). Non-empty dicts are
    Fernet-encrypted with the `enc:` prefix; reads strictly decrypt and decode
    via `decrypt_json_strict` so wrong/missing keys or corrupted ciphertext
    raise `SecretDecryptionError` instead of silently discarding credentials.
    """
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return "{}"
        if isinstance(value, str):
            from src.secret_storage import is_encrypted, decrypt_json_strict, encrypt_json
            if is_encrypted(value):
                return value
            parsed = decrypt_json_strict(value, context="sessions.headers")
            return encrypt_json(parsed)
        from src.secret_storage import encrypt_json
        return encrypt_json(value)

    def process_result_value(self, value, dialect):
        from src.secret_storage import decrypt_json_strict
        from core.session_header_migration import runtime_session_headers
        parsed = decrypt_json_strict(value, context="sessions.headers")
        return runtime_session_headers(parsed)


class Session(TimestampMixin, Base):
    """
    SQLAlchemy model for Session table.
    Represents a chat session with its configuration and metadata.
    """
    __tablename__ = "sessions"
    
    # Primary key
    id = Column(String, primary_key=True, index=True)
    
    # Session metadata
    name = Column(String, nullable=False)
    endpoint_url = Column(String, nullable=False)
    model = Column(String, nullable=False)
    owner = Column(String, nullable=True, index=True)  # username; null = legacy/shared
    
    # Configuration flags
    rag = Column(Boolean, default=False)
    archived = Column(Boolean, default=False)
    is_incognito = Column(Boolean, default=False, nullable=False, index=True)
    memory_extraction_enabled = Column(Boolean, default=True)
    memory_injection_enabled = Column(Boolean, default=True)
    skill_injection_enabled = Column(Boolean, default=True)
    thinking_mode = Column(String, nullable=True, default="off")
    temperature_override = Column(Float, nullable=True, default=None)
    max_tokens_override = Column(Integer, nullable=True, default=None)

    # Organization
    folder = Column(String, nullable=True, default=None)
    cwd = Column(String, nullable=True, default=None)
    # Registered ModelEndpoint this session is bound to. endpoint_url alone
    # cannot distinguish two endpoints that share a provider URL but use
    # different credentials (e.g. two ChatGPT Subscription accounts), so the
    # exact endpoint id is remembered here. NULL = legacy session; the first
    # deterministic, owner-scoped resolution persists a binding.
    endpoint_id = Column(String, nullable=True, index=True)
    
    # Headers encrypted at rest via EncryptedJSON (deferred so listing/cleanup
    # queries never decrypt or fail globally on a single unreadable row).
    headers = deferred(Column(EncryptedJSON, default=dict))
    # Recovery-only encrypted bytes share the session's ownership/deletion
    # lifecycle but are never included in normal header writes or reads.
    _headers_quarantine = deferred(Column("headers_quarantine", Text, nullable=True))
    
    # Timestamps are provided by TimestampMixin
    last_accessed = Column(DateTime, default=func.now(), onupdate=func.now())
    # Timestamp of the last actual MESSAGE in this session. Set explicitly
    # only when a message is persisted (NOT onupdate) — so it's a clean
    # "last conversation" signal, immune to renames / model swaps / merely
    # opening the chat (all of which bump updated_at and last_accessed).
    # The "Last active" sort uses this.
    last_message_at = Column(DateTime, nullable=True, default=None)
    # A chat started from a note (its agent runs): the one note this chat's
    # manage_notes may change. Set once, server-side, when the session is
    # created from that note; every later turn in the chat keeps it.
    note_scope_id = Column(String, nullable=True, default=None)
    # The checklist item a per-item run from that note is about, one line.
    # Set with note_scope_id at creation and put in the context of every
    # turn of the chat; a request never supplies it.
    note_focus_task = Column(Text, nullable=True, default=None)
    
    
    # Indexes - optimized composites
    __table_args__ = (
        Index('ix_sessions_active', 'archived', 'last_accessed'),
        Index('ix_sessions_search', 'name', 'archived'),
    )
    
    # Properties
    is_important = Column(Boolean, default=False)
    message_count = Column(Integer, default=0)
    total_input_tokens = Column(Integer, default=0)
    total_output_tokens = Column(Integer, default=0)
    total_cost_usd = Column(Float, default=0.0)
    mode = Column(String, nullable=True)  # 'agent', 'chat', or 'research'
    crew_member_id = Column(String, nullable=True)  # links to crew_members.id

    # Relationship to chat messages
    messages = relationship("ChatMessage", back_populates="session", cascade="all, delete-orphan")
    
    @property
    def is_active(self):
        """Check if session is active (not archived)"""
        return not self.archived
    
    def to_dict(self):
        """Convert session to dictionary for JSON serialization"""
        return {
            'id': self.id,
            'name': self.name,
            'model': self.model,
            'endpoint_url': self.endpoint_url,
            'rag': self.rag,
            'archived': self.archived,
            'is_incognito': bool(getattr(self, 'is_incognito', False)),
            'memory_extraction_enabled': self.memory_extraction_enabled is not False,
            'memory_injection_enabled': self.memory_injection_enabled is not False,
            'skill_injection_enabled': self.skill_injection_enabled is not False,
            'thinking_mode': self.thinking_mode or '',
            'temperature_override': self.temperature_override,
            'max_tokens_override': self.max_tokens_override,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
            'last_accessed': self.last_accessed.isoformat() if self.last_accessed else None,
            'last_message_at': self.last_message_at.isoformat() if self.last_message_at else None,
            'message_count': self.message_count,
            'is_important': self.is_important,
            'folder': self.folder,
            'total_input_tokens': self.total_input_tokens or 0,
            'total_output_tokens': self.total_output_tokens or 0,
            'total_cost_usd': self.total_cost_usd or 0.0,
            'crew_member_id': self.crew_member_id,
        }

class ChatMessage(Base):
    """
    SQLAlchemy model for ChatMessage table.
    Represents individual chat messages within a session.
    """
    __tablename__ = "chat_messages"
    
    # Primary key - using String to support UUIDs
    id = Column(String, primary_key=True, index=True)
    
    # Foreign key to Session
    session_id = Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    
    # Message content
    role = Column(String, nullable=False)
    content = Column(Text, nullable=False)
    meta_data = Column("metadata", Text, nullable=True)  # JSON string for metrics etc.

    # Timestamp
    timestamp = Column(DateTime, default=utcnow_naive)
    
    # Relationship to Session
    session = relationship("Session", back_populates="messages")
    
    # Indexes - optimized composite
    __table_args__ = (
        Index('ix_messages_session_time', 'session_id', 'timestamp'),  # Composite for efficient message retrieval
    )

# --- Execution contract: tasks, jobs and attempts ---------------------------
# docs/theseus/decisions/0004-execution-contract.md. Write to these tables only
# through src/job_store.py, which checks the claim number in the statement that
# writes. The owner columns are read by account rename and account deletion.


class HeldAction(TimestampMixin, Base):
    """A call to an external tool that waits for a person. Written only by
    src/external_actions.py."""
    __tablename__ = "held_actions"
    id = Column(String, primary_key=True)
    owner = Column(String, nullable=False, index=True)  # "" when sign-in is off
    written_by = Column(String, nullable=False)  # a src.execution.caller.CallerKind value
    tool = Column(String, nullable=False)        # mcp__<server>__<tool>
    server_name = Column(String, nullable=False, default="")
    server_mark = Column(String, nullable=False, default="")  # changes with the server's setup
    arguments = Column(JSON, nullable=False)     # emptied once the call is done or discarded
    title = Column(String, nullable=False, default="")
    ref = Column(String, nullable=False, default="")  # the scheduled task's ID
    status = Column(String, nullable=False, index=True)
    error = Column(Text, nullable=False, default="")


class OperationPermission(TimestampMixin, Base):
    """What one person allows agents to do with one operation. Written only by
    src/tool_permissions.py. Tools of external servers are the only operations
    so far."""
    __tablename__ = "operation_permissions"
    id = Column(String, primary_key=True)
    owner = Column(String, nullable=False, index=True)  # who decided; "" when sign-in is off
    operation = Column(String, nullable=False)          # "external_tool"
    target = Column(String, nullable=False)             # mcp__<server>__<tool>
    answer = Column(String, nullable=False)             # a src.tool_permissions.Answer value
    effect = Column(String, nullable=False, default="")  # a src.tool_permissions.Effect value, or not said
    setup_mark = Column(String, nullable=False)         # changes with the server's setup and sign-in
    tool_mark = Column(String, nullable=False)          # changes with what the server says about the tool
    places = Column(JSON, nullable=False)               # where it applies
    limits = Column(JSON, nullable=False)               # {input: [the values it may have]}
    until = Column(DateTime, nullable=True)             # UTC

    __table_args__ = (UniqueConstraint("owner", "operation", "target", name="uq_operation_permissions"),)


class ExternalToolCall(TimestampMixin, Base):
    """That a tool of an external server was called for a person, or refused,
    without its inputs or answer. Written only by src/tool_permissions.py,
    which keeps the latest ones of each tool."""
    __tablename__ = "external_tool_calls"
    id = Column(String, primary_key=True)
    owner = Column(String, nullable=False, index=True)  # "" when sign-in is off
    tool = Column(String, nullable=False, index=True)   # mcp__<server>__<tool>
    place = Column(String, nullable=False)              # where it came from: chats, check_ins, tasks or you
    outcome = Column(String, nullable=False)            # done, failed, refused or unknown


class ExecutionTask(TimestampMixin, Base):
    """A lasting goal. It outlives its jobs. Not a ScheduledTask, which is a schedule."""
    __tablename__ = "execution_tasks"
    id = Column(String, primary_key=True)
    owner = Column(String, nullable=False, index=True)  # "" when sign-in is off
    kind = Column(String, nullable=False)
    # What the task is about in its own area, for example a research ID. Later
    # jobs about the same subject join the same task.
    subject = Column(String, nullable=False)
    objective = Column(Text, nullable=False)
    requirements = Column(JSON(none_as_null=True), nullable=True)
    progress = Column(JSON(none_as_null=True), nullable=True)

    __table_args__ = (Index("ix_execution_tasks_subject", "kind", "subject"),)


class ExecutionJob(TimestampMixin, Base):
    """One piece of work for a task. It may take several attempts."""
    __tablename__ = "execution_jobs"
    id = Column(String, primary_key=True)
    task_id = Column(String, ForeignKey("execution_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    owner = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)
    kind_version = Column(Integer, nullable=False)
    subject = Column(String, nullable=False)
    # Who asked: src.execution.caller.Caller without its user, which is `owner`.
    caller = Column(JSON, nullable=False)
    caller_kind = Column(String, nullable=False)
    input = Column(JSON, nullable=False)      # src.execution.job.JobInput
    input_hash = Column(String, nullable=False)
    repeat_key = Column(String, nullable=True)
    phase = Column(String, nullable=False, index=True)  # src.run_status.RunPhase

    # The current claim. The number only rises.
    claim_number = Column(Integer, nullable=False, default=0)
    claim_owner = Column(String, nullable=True)
    claim_expires_at = Column(DateTime, nullable=True)
    # Times it was picked up again since its last checkpoint.
    recoveries = Column(Integer, nullable=False, default=0)
    not_before = Column(DateTime, nullable=True)

    progress = Column(JSON(none_as_null=True), nullable=True)
    event_number = Column(Integer, nullable=False, default=0)
    checkpoint = deferred(Column(JSON(none_as_null=True), nullable=True))
    result = Column(JSON(none_as_null=True), nullable=True)   # src.execution.job.JobResult
    error = Column(JSON(none_as_null=True), nullable=True)    # ExecutionError.to_dict()

    # The chat that asked, and how its answer goes back there: "summary" (a
    # message about the report) or "reply" (the report itself).
    chat_id = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True, index=True)
    delivery = Column(String, nullable=True)
    delivery_status = Column(String, nullable=True)  # ready, delivered, discarded
    delivery_text = Column(Text, nullable=True)
    message_id = Column(String, nullable=True)
    finished_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_execution_jobs_subject", "kind", "subject"),
        Index("uq_execution_jobs_repeat", "owner", "caller_kind", "kind", "repeat_key", unique=True),
    )


class ExecutionAttempt(Base):
    """One try at a job by one runner."""
    __tablename__ = "execution_attempts"
    job_id = Column(String, ForeignKey("execution_jobs.id", ondelete="CASCADE"), primary_key=True)
    number = Column(Integer, primary_key=True)  # its claim number
    runner = Column(String, nullable=False)
    phase = Column(String, nullable=False)
    harness = Column(String, nullable=True)
    provider = Column(String, nullable=True)
    model = Column(String, nullable=True)
    # As the provider reported them (src/llm_usage.py). input_tokens includes
    # the cached ones.
    model_calls = Column(Integer, nullable=False, default=0)
    calls_without_usage = Column(Integer, nullable=False, default=0)
    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    cache_read_tokens = Column(Integer, nullable=False, default=0)
    cache_write_tokens = Column(Integer, nullable=False, default=0)
    # The versions of its job's inputs that it read, as references like those in
    # the job's input.
    inputs_read = Column(JSON(none_as_null=True), nullable=True)
    # Reference to the manifest of the context it was given.
    context_manifest = Column(String, nullable=True)
    started_at = Column(DateTime, nullable=False, default=utcnow_naive)
    ended_at = Column(DateTime, nullable=True)


class ExecutionEvent(Base):
    """A numbered progress event, so a reader can catch up. Never model text."""
    __tablename__ = "execution_events"
    job_id = Column(String, ForeignKey("execution_jobs.id", ondelete="CASCADE"), primary_key=True)
    number = Column(Integer, primary_key=True)
    data = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)


class ExecutionArtifact(Base):
    """A reference to a file or record. The bytes stay where they are."""
    __tablename__ = "execution_artifacts"
    id = Column(String, primary_key=True)
    task_id = Column(String, ForeignKey("execution_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    # Empty for something that existed before the job store did.
    job_id = Column(String, ForeignKey("execution_jobs.id", ondelete="CASCADE"), nullable=True, index=True)
    owner = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)
    media_type = Column(String, nullable=False)
    # As saved. Theseus may change flags in the file later, such as "archived".
    size = Column(Integer, nullable=False)
    sha256 = Column(String, nullable=False)
    location = Column(String, nullable=False)  # its name in the store that holds it
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)


class DelegatedAuthorityTicket(Base):
    """Single-use, wall-clock expiring delegated authority ticket (shared across processes)."""
    __tablename__ = "delegated_authority_tickets"
    ticket_hash = Column(String(64), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    session_id = Column(String, nullable=False, index=True)
    expires_at_ms = Column(BigInteger, nullable=False, index=True)
    payload = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)


class Document(TimestampMixin, Base):
    """Living document that the AI can create and edit in-place."""
    __tablename__ = "documents"

    id              = Column(String, primary_key=True, index=True)
    session_id      = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True, index=True)
    title           = Column(String, nullable=False, default="Untitled")
    language        = Column(String, nullable=True)          # "python", "markdown", "text", etc.
    current_content = Column(Text, nullable=False, default="")
    version_count   = Column(Integer, default=1)
    is_active       = Column(Boolean, default=True)
    # Soft-archive: hidden from the Library's Documents list/search/Tidy until
    # restored. Distinct from is_active (which tracks "open in a session").
    archived        = Column(Boolean, default=False)
    # Owner of this document. Documents used to derive ownership from their
    # linked chat session, but a session can be deleted (session_id → NULL via
    # SET NULL), orphaning the doc and making it vanish from the owner's
    # Library + search. Owning the row directly is robust against that.
    owner           = Column(String, nullable=True, index=True)
    tidy_verdict    = Column(String, nullable=True)        # "keep", "junk", or None (not yet reviewed)
    # Provenance: if this document was created by opening an email attachment,
    # these point back to the source email so the "Sign and reply" flow can
    # thread a response on the original conversation.
    source_email_uid         = Column(String, nullable=True)
    source_email_folder      = Column(String, nullable=True)
    source_email_account_id  = Column(String, nullable=True)
    source_email_message_id  = Column(String, nullable=True, index=True)

    session  = relationship("Session", backref=backref("documents", cascade="save-update, merge"))
    versions = relationship("DocumentVersion", back_populates="document",
                           cascade="all, delete-orphan", order_by="DocumentVersion.version_number")


class DocumentVersion(Base):
    """Immutable snapshot of a document at a point in time."""
    __tablename__ = "document_versions"

    id             = Column(String, primary_key=True, index=True)
    document_id    = Column(String, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    version_number = Column(Integer, nullable=False)
    content        = Column(Text, nullable=False)
    summary        = Column(String, nullable=True)     # Edit description
    source         = Column(String, default="ai")      # "ai" or "user"
    created_at     = Column(DateTime, default=utcnow_naive)

    document = relationship("Document", back_populates="versions")

    # One row per number per document. Writers allocate numbers through
    # src.document_versions.append_document_version, which retries on a
    # collision; _migrate_document_version_number_unique adds this index to
    # existing databases after renumbering legacy duplicates.
    __table_args__ = (
        Index("ux_document_versions_document_number", "document_id", "version_number", unique=True),
    )


class GalleryAlbum(TimestampMixin, Base):
    """A photo album/folder."""
    __tablename__ = "gallery_albums"

    id          = Column(String, primary_key=True, index=True)
    name        = Column(String, nullable=False)
    description = Column(Text, default="")
    cover_id    = Column(String, nullable=True)  # GalleryImage.id for cover photo
    owner       = Column(String, nullable=True, index=True)

    images = relationship("GalleryImage", back_populates="album")


class GalleryImage(TimestampMixin, Base):
    """Stores metadata for photos and AI-generated images."""
    __tablename__ = "gallery_images"

    id         = Column(String, primary_key=True, index=True)
    filename   = Column(String, nullable=False, unique=True)
    prompt     = Column(Text, nullable=False, default="")
    caption    = Column(Text, nullable=True, default="")
    model      = Column(String, nullable=True)
    size       = Column(String, nullable=True)
    quality    = Column(String, nullable=True)
    tags       = Column(String, nullable=True, default="")
    ai_tags    = Column(Text, nullable=True, default="")       # AI-generated tags (comma-separated)
    session_id = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True, index=True)
    album_id   = Column(String, ForeignKey("gallery_albums.id", ondelete="SET NULL"), nullable=True, index=True)
    owner      = Column(String, nullable=True, index=True)
    is_active  = Column(Boolean, default=True)
    favorite   = Column(Boolean, default=False)

    # File integrity
    file_hash  = Column(String(64), nullable=True, index=True)  # SHA-256

    # EXIF / photo metadata
    taken_at       = Column(DateTime, nullable=True, index=True)  # EXIF DateTimeOriginal
    camera_make    = Column(String, nullable=True)
    camera_model   = Column(String, nullable=True)
    gps_lat        = Column(String, nullable=True)  # stored as string for precision
    gps_lng        = Column(String, nullable=True)
    width          = Column(Integer, nullable=True)
    height         = Column(Integer, nullable=True)
    file_size      = Column(Integer, nullable=True)  # bytes

    session = relationship("Session", backref=backref("gallery_images"))
    album   = relationship("GalleryAlbum", back_populates="images")

    __table_args__ = (
        Index('ix_gallery_images_tags', 'tags'),
        Index('ix_gallery_images_model', 'model'),
        Index('ix_gallery_images_active', 'is_active', 'created_at'),
    )


class EmailAccount(TimestampMixin, Base):
    """A configured IMAP/SMTP account. Supports multiple accounts per user —
    exactly one row per owner has is_default=True.

    Security note: imap_password / smtp_password are stored Fernet-encrypted
    via src/secret_storage.py. The key lives at data/.app_key (mode 0o600,
    gitignored). Anyone with read access to that file can decrypt every
    row, so the threat model is "stolen SQLite backup" rather than
    "process compromise". On first start any legacy plaintext rows are
    migrated automatically (see _migrate_encrypt_email_passwords).
    """
    __tablename__ = "email_accounts"

    id             = Column(String, primary_key=True, index=True)
    owner          = Column(String, nullable=True, index=True)
    name           = Column(String, nullable=False)  # Display name: "Work", "Personal", etc.
    is_default     = Column(Boolean, default=False, nullable=False)
    enabled        = Column(Boolean, default=True, nullable=False)

    # IMAP (receiving)
    imap_host      = Column(String, default="")
    imap_port      = Column(Integer, default=_DEFAULT_IMAP_PORT)
    imap_user      = Column(String, default="")
    imap_password  = Column(String, default="")
    imap_starttls  = Column(Boolean, default=True)

    # SMTP (sending)
    smtp_host      = Column(String, default="")
    smtp_port      = Column(Integer, default=_DEFAULT_SMTP_PORT)
    smtp_security  = Column(String, default="ssl")  # ssl | starttls | none
    smtp_user      = Column(String, default="")
    smtp_password  = Column(String, default="")

    from_address   = Column(String, default="")
    display_name   = Column(String, nullable=True)   # "Hriday Ranka" — used in From: header

    # OAuth2 (Google / Google Workspace). Tokens stored encrypted via secret_storage.
    oauth_provider      = Column(String, nullable=True)   # "google" or None
    oauth_access_token  = Column(String, nullable=True)   # encrypted
    oauth_refresh_token = Column(String, nullable=True)   # encrypted
    oauth_token_expiry  = Column(String, nullable=True)   # unix timestamp string

    __table_args__ = (
        Index('ix_email_accounts_owner_default', 'owner', 'is_default'),
    )


class EmailAccountOwnerLock(Base):
    """Durable per-owner mutex for email-account default mutations.

    Row-locking databases serialize mutations by locking this row before they
    inspect or stage EmailAccount changes.  SQLite uses ``BEGIN IMMEDIATE``
    instead, because it ignores ``SELECT ... FOR UPDATE``; keeping the table in
    the shared metadata still makes the non-SQLite path available without a
    separate migration.  The empty key represents the normalized legacy /
    unconfigured scope shared by ``owner IS NULL`` and ``owner = ''`` rows.
    """
    __tablename__ = "email_account_owner_locks"

    owner_key = Column(String, primary_key=True)


class EmailLegacyMigrationState(Base):
    """Durable one-time legacy import/ownership assessment, without user data."""
    __tablename__ = "email_legacy_migration_state"
    name = Column(String, primary_key=True)


class EmailAccountOwnershipResolution(Base):
    """Ownership recovery receipt retained with the mailbox, never its credentials."""
    __tablename__ = "email_account_ownership_resolutions"
    account_id = Column(String, ForeignKey("email_accounts.id", ondelete="CASCADE"), primary_key=True)
    assigned_owner = Column(String, nullable=False)
    source = Column(String, nullable=False)
    resolved_at = Column(DateTime, nullable=False)


_EMAIL_ACCOUNT_DEFAULT_INDEX = "ux_email_accounts_one_default_per_owner"
_EMAIL_ACCOUNT_DEFAULT_INDEX_DDL = {
    "sqlite": (
        f"CREATE UNIQUE INDEX IF NOT EXISTS {_EMAIL_ACCOUNT_DEFAULT_INDEX} "
        "ON email_accounts (COALESCE(owner, '')) WHERE is_default = 1"
    ),
    "postgresql": (
        f"CREATE UNIQUE INDEX IF NOT EXISTS {_EMAIL_ACCOUNT_DEFAULT_INDEX} "
        "ON email_accounts ((COALESCE(owner, ''))) WHERE is_default IS TRUE"
    ),
}


# SQLAlchemy cannot express one portable partial, functional index across the
# two supported database families.  Register dialect-specific DDL so fresh
# databases get the invariant as part of create_all(); the startup migration
# below installs the same index on existing databases after normalizing legacy
# duplicate rows.
for _dialect_name, _index_ddl in _EMAIL_ACCOUNT_DEFAULT_INDEX_DDL.items():
    event.listen(
        EmailAccount.__table__,
        "after_create",
        DDL(_index_ddl).execute_if(dialect=_dialect_name),
    )


def lock_email_account_owner_mutations(db, *owners: str) -> None:
    """Lock normalized email-account owner scopes in canonical order.

    ``NULL`` and the empty string are one legacy/single-user owner partition,
    matching the unique default-account index.  SQLite has only a database
    writer reservation, while row-locking databases use durable mutex rows.
    Sorting all requested owner keys keeps multi-owner operations such as user
    rename from deadlocking with another mutation that requests the same keys
    in the opposite order.
    """
    from sqlalchemy.exc import IntegrityError

    owner_keys = sorted({owner or "" for owner in owners} or {""})
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
        return

    for owner_key in owner_keys:
        lock_row = db.get(
            EmailAccountOwnerLock,
            owner_key,
            with_for_update=True,
        )
        if lock_row is not None:
            continue

        inserted = False
        try:
            with db.begin_nested():
                db.add(EmailAccountOwnerLock(owner_key=owner_key))
                db.flush()
                inserted = True
        except IntegrityError:
            # A competing transaction created the mutex row first.  Once its
            # insert commits, lock that durable row before touching accounts.
            pass

        if not inserted:
            (
                db.query(EmailAccountOwnerLock)
                .filter(EmailAccountOwnerLock.owner_key == owner_key)
                .with_for_update()
                .one()
            )


class ContactUsage(Base):
    """Recipients an owner has sent mail to, for ranked compose autocomplete.

    One row per (owner, address). ``address`` is the lowercased bare address;
    ``display_name`` is the last non-empty name it was sent with. Rows are
    written by the mail send paths (``src/contact_usage.py``) and are never
    shared between owners.
    """
    __tablename__ = "contact_usage"

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner = Column(String, nullable=False)
    address = Column(String, nullable=False)
    display_name = Column(String, nullable=False, default="")
    send_count = Column(Integer, nullable=False, default=0)
    last_used = Column(DateTime, nullable=False, default=utcnow_naive)

    __table_args__ = (
        Index("ux_contact_usage_owner_address", "owner", "address", unique=True),
    )


class ModelEndpoint(TimestampMixin, Base):
    """Admin-configured model endpoints. Models are auto-discovered via /v1/models."""
    __tablename__ = "model_endpoints"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)          # Display label, e.g. "Local vLLM", "OpenRouter"
    base_url = Column(String, nullable=False)      # Base URL, e.g. "http://localhost:8002/v1"
    api_key = Column(EncryptedText, nullable=True)  # Optional provider API key, encrypted at rest
    is_enabled = Column(Boolean, default=True)
    hidden_models = Column(Text, nullable=True)    # JSON list of model IDs that failed probing
    cached_models = Column(Text, nullable=True)    # JSON list of last-known model IDs (avoids probe on list)
    pinned_models = Column(Text, nullable=True)    # JSON list of admin-pinned model IDs (manual, may not appear in /v1/models)
    cookbook_serve_session_id = Column(String, nullable=True)  # Current Cookbook serve identity
    model_type = Column(String, nullable=True, default="llm")  # "llm" or "image"
    # auto = classify by URL; local = self-hosted server; api/proxy = external
    # OpenAI-compatible API even when reachable through a private/tailnet IP.
    endpoint_kind = Column(String, nullable=True, default="auto")
    # auto = background refresh with TTL/backoff; manual/disabled = cached-first
    # only unless an explicit endpoint probe is requested.
    model_refresh_mode = Column(String, nullable=True, default="auto")
    model_refresh_interval = Column(Integer, nullable=True, default=None)
    model_refresh_timeout = Column(Integer, nullable=True, default=None)
    # Whether models on this endpoint accept OpenAI-style function
    # schemas + emit `tool_calls`. Auto-detected at Cookbook auto-
    # register time from `--enable-auto-tool-choice` in the serve cmd;
    # can be toggled per-endpoint in the UI. NULL = unknown, falls
    # back to the model-name keyword heuristic in agent_loop.py.
    supports_tools = Column(Boolean, nullable=True, default=None)
    # JSON object: model id -> native tool schema surface preference.
    # Values: none, compact, full. Missing key = legacy automatic behavior.
    model_tool_modes = Column(Text, nullable=True)
    # Per-user ownership. NULL = legacy/shared (visible to every user) — this
    # is the historical default. When non-null, the model picker only shows
    # the endpoint to that user (admins always see everything).
    owner = Column(String, nullable=True, index=True)
    # Optional OAuth/session-backed credential row. Used by subscription-backed
    # providers that need refresh tokens instead of a static API key.
    provider_auth_id = Column(String, nullable=True, index=True)


class ProviderAuthSession(TimestampMixin, Base):
    """Encrypted OAuth/session credentials for refresh-aware model providers."""
    __tablename__ = "provider_auth_sessions"

    id = Column(String, primary_key=True, index=True)
    provider = Column(String, nullable=False, index=True)
    owner = Column(String, nullable=True, index=True)
    label = Column(String, nullable=True)
    base_url = Column(String, nullable=False)
    access_token = Column(EncryptedText, nullable=True)
    refresh_token = Column(EncryptedText, nullable=True)
    last_refresh = Column(DateTime, nullable=True)
    auth_mode = Column(String, nullable=True)

class McpServer(TimestampMixin, Base):
    """Admin-configured MCP (Model Context Protocol) tool servers."""
    __tablename__ = "mcp_servers"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)
    transport = Column(String, nullable=False, default="stdio")  # "stdio" or "sse"
    command = Column(String, nullable=True)      # For stdio: executable path
    args = Column(Text, nullable=True)           # JSON array of command args
    env = Column(Text, nullable=True)            # JSON object of env vars
    url = Column(String, nullable=True)          # For SSE: server URL
    is_enabled = Column(Boolean, default=True)
    oauth_config = Column(Text, nullable=True)   # JSON: provider, keys_file, token_file, scopes
    disabled_tools = Column(Text, nullable=True)  # JSON array of tool names to hide from LLM
    oauth_tokens = Column(EncryptedText, nullable=True)  # JSON {tokens, client_info} for generic MCP OAuth, encrypted at rest


class Comparison(TimestampMixin, Base):
    """Stores A/B model comparison results."""
    __tablename__ = "comparisons"

    id = Column(String, primary_key=True, index=True)
    session_id = Column(String, nullable=True)     # Parent session context (optional)
    owner = Column(String, nullable=True, index=True)  # username
    prompt = Column(Text, nullable=False)
    model_a = Column(String, nullable=False)
    model_b = Column(String, nullable=False)
    endpoint_a = Column(String, nullable=False)
    endpoint_b = Column(String, nullable=False)
    response_a = Column(Text, nullable=True)
    response_b = Column(Text, nullable=True)
    metrics_a = Column(Text, nullable=True)         # JSON string
    metrics_b = Column(Text, nullable=True)         # JSON string
    winner = Column(String, nullable=True)           # "a", "b", "tie", or null
    is_blind = Column(Boolean, default=True)
    blind_mapping = Column(Text, nullable=True)      # JSON: {"left": "a"/"b", "right": "a"/"b"}
    voted_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index('ix_comparisons_voted_at', 'voted_at'),
    )


class Signature(TimestampMixin, Base):
    """User-saved visual signatures (image stamps).

    Reusable across PDF form filling, email composition, and document editing.
    `data_png` is a base64-encoded PNG (no `data:` prefix). The SVG vector
    column is reserved for future smooth vector storage. Both are stored
    Fernet-encrypted at rest (see EncryptedText / src.secret_storage); a
    handwritten signature is sensitive, so it must never sit plaintext in the
    DB file. Existing rows are migrated automatically on startup.
    """
    __tablename__ = "signatures"

    id = Column(String, primary_key=True, index=True)
    owner = Column(String, nullable=True, index=True)
    name = Column(String, nullable=False, default="Signature")
    data_png = Column(EncryptedText, nullable=False)   # base64 PNG, encrypted at rest
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    svg = Column(EncryptedText, nullable=True)         # vector signature, encrypted at rest


class ApiToken(TimestampMixin, Base):
    """API tokens for external integrations (n8n, Make, etc.)."""
    __tablename__ = "api_tokens"

    id = Column(String, primary_key=True, index=True)
    owner = Column(String, nullable=True, index=True)
    name = Column(String, nullable=False)
    token_hash = Column(String, nullable=False)
    token_prefix = Column(String, nullable=False)  # first 8 chars for display
    scopes = Column(String, nullable=False, default="chat")
    is_active = Column(Boolean, default=True)
    last_used_at = Column(DateTime, nullable=True)


class Webhook(TimestampMixin, Base):
    """Outgoing webhooks fired on events."""
    __tablename__ = "webhooks"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)
    url = Column(String, nullable=False)
    secret = Column(String, nullable=True)  # HMAC-SHA256 signing secret
    events = Column(String, nullable=False)  # comma-separated event types
    is_active = Column(Boolean, default=True)
    # The account whose events this hook receives. NULL = legacy row (the
    # boot sweep assigns those to the admin); see WebhookManager.fire.
    owner = Column(String, nullable=True, index=True)
    last_triggered_at = Column(DateTime, nullable=True)
    last_status_code = Column(Integer, nullable=True)
    last_error = Column(String, nullable=True)


class WebhookDelivery(Base):
    """One delivery attempt of an outgoing webhook (src/webhook_manager.py).

    Only the newest ``webhook_delivery_log_max`` rows per hook are kept.
    """
    __tablename__ = "webhook_deliveries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    webhook_id = Column(String, nullable=False, index=True)
    message_id = Column(String, nullable=False)  # the webhook-id header
    event = Column(String, nullable=False)
    attempt = Column(Integer, nullable=False)  # 1 = first try
    status_code = Column(Integer, nullable=True)
    error = Column(String, nullable=True)  # sanitized, capped snippet
    duration_ms = Column(Integer, nullable=True)
    will_retry = Column(Boolean, default=False)
    created_at = Column(DateTime, nullable=False)


class UserTool(TimestampMixin, Base):
    """User-created sandboxed mini-apps/tools."""
    __tablename__ = "user_tools"

    id            = Column(String, primary_key=True, index=True)
    name          = Column(String, nullable=False)
    description   = Column(Text, nullable=True)
    icon          = Column(String, nullable=True, default="")
    html_content  = Column(Text, nullable=False)
    scope         = Column(String, nullable=False, default="global")  # "global" or session_id
    session_id    = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True)
    owner         = Column(String, nullable=True, index=True)      # username
    is_pinned     = Column(Boolean, default=False)
    is_active     = Column(Boolean, default=True)
    version       = Column(Integer, default=1)
    author        = Column(String, nullable=True, default="ai")

    session = relationship("Session", backref=backref("user_tools", cascade="all, delete-orphan"))

    __table_args__ = (
        Index('ix_user_tools_scope', 'scope'),
        Index('ix_user_tools_active', 'is_active'),
    )


class UserToolData(Base):
    """Key-value storage for user tool persistent data."""
    __tablename__ = "user_tool_data"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    tool_id    = Column(String, ForeignKey("user_tools.id", ondelete="CASCADE"), nullable=False)
    key        = Column(String, nullable=False)
    value      = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow_naive)
    updated_at = Column(DateTime, default=utcnow_naive, onupdate=utcnow_naive)

    tool = relationship("UserTool", backref=backref("data_entries", cascade="all, delete-orphan"))

    __table_args__ = (
        Index('ix_user_tool_data_tool_key', 'tool_id', 'key', unique=True),
    )


class CrewMember(TimestampMixin, Base):
    """A custom AI persona ('crew member') with its own personality, model, tools, and memory scope."""
    __tablename__ = "crew_members"

    id            = Column(String, primary_key=True, index=True)
    owner         = Column(String, nullable=True, index=True)
    name          = Column(String, nullable=False)
    avatar        = Column(String, nullable=True)
    user_name     = Column(String, nullable=True)          # what they call the user
    personality   = Column(Text, nullable=True)             # system prompt
    model         = Column(String, nullable=True)
    endpoint_url  = Column(String, nullable=True)
    greeting      = Column(Text, nullable=True)
    enabled_tools = Column(Text, nullable=True)             # JSON array or "all"
    session_id    = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True)
    is_active     = Column(Boolean, default=True)
    sort_order    = Column(Integer, default=0)
    is_default_assistant = Column(Boolean, default=False)   # singleton per-owner "personal assistant"
    timezone      = Column(String, nullable=True)           # IANA tz name (e.g. "America/New_York") for scheduled check-ins

    session = relationship("Session", foreign_keys=[session_id],
                           backref=backref("crew_member", uselist=False))


class ScheduledTask(TimestampMixin, Base):
    """A recurring or one-off task — LLM-powered or direct action, time or event triggered."""
    __tablename__ = "scheduled_tasks"

    id             = Column(String, primary_key=True, index=True)
    owner          = Column(String, nullable=True, index=True)
    name           = Column(String, nullable=False, default="Untitled Task")
    prompt         = Column(Text, nullable=True)              # LLM prompt (for task_type="llm")
    request_authority_json = Column(Text, nullable=True)       # server-only admitted request snapshot
    task_type      = Column(String, default="llm")            # "llm" | "action"
    action         = Column(String, nullable=True)            # builtin action name (for task_type="action")
    schedule       = Column(String, nullable=True)            # "once", "daily", "weekly", "monthly", "cron", "rrule"
    scheduled_time = Column(String, nullable=True)            # "HH:MM" (24h, stored UTC)
    scheduled_day  = Column(Integer, nullable=True)           # day-of-week 0=Mon for weekly, day-of-month for monthly
    scheduled_date = Column(DateTime, nullable=True)          # exact datetime for "once"
    trigger_type   = Column(String, default="schedule")       # "schedule" | "event"
    trigger_event  = Column(String, nullable=True)            # e.g. "session_created", "message_sent"
    trigger_count  = Column(Integer, nullable=True)           # fire every N events
    trigger_counter = Column(Integer, default=0)              # current count toward trigger_count
    next_run       = Column(DateTime, nullable=True, index=True)
    last_run       = Column(DateTime, nullable=True)
    status         = Column(String, default=TASK_STATUS_ACTIVE)         # "active", "paused", "completed"
    output_target  = Column(String, default="session")        # "session" (extensible later)
    session_id     = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True)
    model          = Column(String, nullable=True)
    endpoint_url   = Column(String, nullable=True)
    run_count      = Column(Integer, default=0)

    cron_expression = Column(String, nullable=True)           # cron string e.g. "*/5 * * * *"; DTSTART+RRULE text for "rrule" (src/task_recurrence.py)
    # IANA zone (e.g. "Europe/Berlin"). When set, scheduled_time/scheduled_day
    # and cron_expression are wall-clock in this zone; NULL keeps the legacy
    # behaviour (scheduled_time is a UTC wall clock, cron evaluated in UTC).
    timezone       = Column(String, nullable=True)
    then_task_id   = Column(String, ForeignKey("scheduled_tasks.id", ondelete="SET NULL"), nullable=True)
    webhook_token  = Column(String, nullable=True, unique=True)
    crew_member_id = Column(String, nullable=True)     # optional link to crew_members.id
    # character_id historically referenced an agent_characters table that was
    # never actually created. Keep the column for schema compatibility but
    # drop the ForeignKey so SQLAlchemy table sort doesn't fail on flush.
    character_id   = Column(String, nullable=True)
    max_steps      = Column(Integer, nullable=True)       # max agent loop iterations (null=unlimited)
    email_results  = Column(Boolean, default=True)        # email results to character.email_to
    notifications_enabled = Column(Boolean, default=True) # per-task on/off for completion notifications
    # Webhook trigger input: pass the (size-capped) request body to the run as
    # untrusted data. Off by default so existing webhook tasks keep working.
    webhook_pass_payload = Column(Boolean, default=False)
    # Pre-run check: shell command run before the model; exit 0 runs, exit 2
    # skips. Its sealed authority snapshot is kept apart from the prompt's.
    precheck_command = Column(Text, nullable=True)
    precheck_authority_json = Column(Text, nullable=True)

    session = relationship("Session", backref=backref("scheduled_tasks", cascade="save-update, merge"))
    then_task = relationship("ScheduledTask", remote_side=[id], foreign_keys=[then_task_id])

    __table_args__ = (
        Index('ix_scheduled_tasks_due', 'status', 'next_run'),
        Index('ix_scheduled_tasks_event', 'trigger_type', 'trigger_event', 'status'),
    )


class EditorDraft(TimestampMixin, Base):
    """Persisted in-progress gallery-editor session — layered project state
    that the user can close and reopen later. Stores the full layer payload
    as JSON (with base64-encoded PNG dataURLs per layer) plus a small
    thumbnail for the landing-screen list.
    """
    __tablename__ = "editor_drafts"

    id              = Column(String, primary_key=True, index=True)
    owner           = Column(String, nullable=True, index=True)
    name            = Column(String, nullable=False, default="Untitled")
    # If the draft was opened FROM a gallery photo, point back at it so we
    # can show "Resuming edit of <photo>" and so reopening that photo picks
    # up the same draft rather than starting fresh.
    source_image_id = Column(String, nullable=True, index=True)
    width           = Column(Integer, nullable=True)
    height          = Column(Integer, nullable=True)
    # Full draft body — layer pixels (base64 PNG dataURLs), offsets,
    # opacities, visibility, active id, next id, etc. Kept as TEXT/JSON so
    # we don't have to re-shape the model every time the editor adds a
    # new piece of state.
    payload         = Column(Text, nullable=False, default="")
    # Tiny preview (data URL, ~128px wide) for the landing list. Stored
    # inline so the list endpoint can return everything in one shot.
    thumbnail       = Column(Text, nullable=True)
    is_active       = Column(Boolean, default=True)

    __table_args__ = (
        Index('ix_editor_drafts_owner_updated', 'owner', 'is_active', 'updated_at'),
    )


class TaskRun(Base):
    """Record of a single execution of a ScheduledTask."""
    __tablename__ = "task_runs"

    id          = Column(String, primary_key=True, index=True)
    task_id     = Column(String, ForeignKey("scheduled_tasks.id", ondelete="CASCADE"), nullable=False)
    started_at  = Column(DateTime, nullable=False, default=utcnow_naive)
    finished_at = Column(DateTime, nullable=True)
    status      = Column(String, default=TASK_RUN_STATUS_RUNNING)  # "running", "success", "error"
    result      = Column(Text, nullable=True)
    error       = Column(Text, nullable=True)
    tokens_used = Column(Integer, nullable=True)
    steps       = Column(Text, nullable=True)             # JSON log of agent tool calls
    model       = Column(String, nullable=True)           # model that actually ran (resolved at execution)
    # The due slot (the task's next_run) this run claimed; NULL for manual,
    # webhook, event and chained runs. Unique per task, so two scheduler
    # processes cannot both run (or both mark missed) the same slot.
    scheduled_for = Column(DateTime, nullable=True)
    # Which try of the same slot this run is, from 1 (src/task_retry.py).
    # NULL on rows written before the column existed: read as 1.
    attempt = Column(Integer, nullable=True, default=1)
    # Set when this run will be tried again (a transient failure with retries
    # left, or a deferral): the time of that next try. The next claimed run of
    # the task continues the attempt count from here.
    retry_at = Column(DateTime, nullable=True)

    task = relationship("ScheduledTask", backref=backref("runs", cascade="all, delete-orphan",
                        order_by="TaskRun.started_at.desc()"))

    __table_args__ = (
        Index('ix_task_runs_task', 'task_id', 'started_at'),
        Index('uq_task_runs_task_slot', 'task_id', 'scheduled_for', unique=True),
    )


class NotificationLog(Base):
    """Persisted task notifications, including completion and error text."""
    __tablename__ = "notification_logs"

    id         = Column(String, primary_key=True, index=True)
    owner      = Column(String, nullable=True, index=True)
    task_name  = Column(String, nullable=False)
    task_id    = Column(String, nullable=True, index=True)
    status     = Column(String, nullable=False, default=TASK_RUN_STATUS_SUCCESS)
    body       = Column(Text, nullable=True)
    timestamp  = Column(DateTime, nullable=False, default=utcnow_naive, index=True)

    __table_args__ = (
        Index('ix_notification_logs_owner_time', 'owner', 'timestamp'),
    )


class MemoryItem(Base):
    """One saved memory (src/memory.py). Every write goes through MemoryManager.

    Every change to this table is recorded in ``information_changes`` by
    triggers, so the search index hears of an edit whichever code made it.
    """
    __tablename__ = "memory_items"

    id = Column(String, primary_key=True)
    # The permanent account ID, never a username. "" when no account is known;
    # `unclaimed_name` is then the owner name it was saved under, if it had one.
    account_id = Column(String, nullable=False, default="", index=True)
    unclaimed_name = Column(String, nullable=True)

    text = Column(Text, nullable=False)
    category = Column(String, nullable=False, default="fact")
    source = Column(String, nullable=False, default="user")
    # Who said it: src.information.access.Origin. Tidying does not change it.
    origin = Column(String, nullable=False, default="unknown")
    # Counts edits of what a reader sees. Earlier ones are in memory_versions.
    revision = Column(Integer, nullable=False, default=1)

    timestamp = Column(Integer, nullable=False)      # last edit, Unix time
    added_at = Column(Float, nullable=False)         # only gives lists a steady order
    # NULL means unknown. The last two are ISO dates and can be just a year.
    learned_at = Column(Integer, nullable=True)
    true_from = Column(String, nullable=True)
    true_until = Column(String, nullable=True)

    # Set when tidying put it away. It can be brought back until deleted.
    replaced_at = Column(Integer, nullable=True)
    replaced_by = Column(String, nullable=True)      # the memory that says it now, if known
    keep = Column(Boolean, nullable=False, default=False)  # brought back: tidying leaves it alone

    pinned = Column(Boolean, nullable=False, default=False)
    uses = Column(Integer, nullable=False, default=0)
    # The chat it came from. Not a foreign key: older entries hold a chat's name.
    session_id = Column(String, nullable=True)
    extra = Column(JSON(none_as_null=True), nullable=True)

    __table_args__ = (Index("ix_memory_items_account_order", "account_id", "added_at"),)


class MemoryVersion(Base):
    """What a memory said before an edit."""
    __tablename__ = "memory_versions"

    memory_id = Column(String, ForeignKey("memory_items.id", ondelete="CASCADE"), primary_key=True)
    revision = Column(Integer, primary_key=True)
    text = Column(Text, nullable=False)
    category = Column(String, nullable=False)
    origin = Column(String, nullable=False)
    # Why there is a newer form: src.information.change.HistoryKind.
    kind = Column(String, nullable=False)
    timestamp = Column(Integer, nullable=False)      # when it was written
    ended_at = Column(Integer, nullable=False, index=True)
    true_from = Column(String, nullable=True)
    true_until = Column(String, nullable=True)


class MemoryTidyMark(Base):
    """A fingerprint of an account's memories after the last tidy, to skip repeats."""
    __tablename__ = "memory_tidy_marks"

    account_id = Column(String, primary_key=True)
    fingerprint = Column(String, nullable=False)


class InformationChange(Base):
    """The change log of decision 0006. Written by triggers; holds no text."""
    __tablename__ = "information_changes"

    number = Column(Integer, primary_key=True, autoincrement=True)  # only rises
    kind = Column(String, nullable=False)
    item_id = Column(String, nullable=False)
    account_id = Column(String, nullable=False)
    change = Column(String, nullable=False)          # src.information.change.Change

    __table_args__ = (
        Index("ix_information_changes_kind", "kind", "number"),
        {"sqlite_autoincrement": True},              # never reuse a number
    )


class IndexState(Base):
    """How far one search index has followed the change log."""
    __tablename__ = "index_states"

    name = Column(String, primary_key=True)          # the kind of item and the configuration
    # The collection it was compared with. Another one starts with a comparison.
    collection = Column(String, nullable=True)
    position = Column(Integer, nullable=False, default=0)
    compared_at = Column(Float, nullable=True)
    # The current claim, as for jobs (0004, decision 7). The number only rises.
    claim_number = Column(Integer, nullable=False, default=0)
    claim_expires_at = Column(Float, nullable=True)


# What a reader sees of a memory, plus whether it was put away.
_MEMORY_SEEN = ("text", "category", "replaced_at")


def _memory_log_ddl() -> list[DDL]:
    log = "INSERT INTO information_changes (kind, item_id, account_id, change) VALUES ('memory', {0}.id, {0}.account_id, '{1}');"
    seen_differs = " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in _MEMORY_SEEN)
    sqlite = [
        ("ai", "INSERT", "", log.format("NEW", "content")),
        ("au", f"UPDATE OF {', '.join(_MEMORY_SEEN)}", f"WHEN {seen_differs}", log.format("NEW", "content")),
        ("ao", "UPDATE OF account_id", "WHEN OLD.account_id IS NOT NEW.account_id", log.format("NEW", "access")),
        ("ad", "DELETE", "", log.format("OLD", "deleted")),
    ]
    statements = [
        DDL(f"CREATE TRIGGER IF NOT EXISTS memory_items_log_{name} AFTER {event_} ON memory_items "
            f"{when} BEGIN {body} END").execute_if(dialect="sqlite")
        for name, event_, when, body in sqlite
    ]
    pg_differs = seen_differs.replace("IS NOT", "IS DISTINCT FROM")
    statements += [
        # The lock makes numbers become visible in order, so that a reader never
        # passes one that is still to be committed. SQLite has one writer anyway.
        DDL(f"""CREATE OR REPLACE FUNCTION memory_items_log() RETURNS trigger AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('information_changes'));
  IF TG_OP = 'DELETE' THEN
    {log.format('OLD', 'deleted')}
  ELSIF TG_OP = 'INSERT' THEN
    {log.format('NEW', 'content')}
  ELSE
    IF {pg_differs} THEN
      {log.format('NEW', 'content')}
    END IF;
    IF OLD.account_id IS DISTINCT FROM NEW.account_id THEN
      {log.format('NEW', 'access')}
    END IF;
  END IF;
  RETURN NULL;
END $$ LANGUAGE plpgsql""").execute_if(dialect="postgresql"),
        DDL("CREATE TRIGGER memory_items_log AFTER INSERT OR DELETE OR UPDATE OF "
            f"{', '.join(_MEMORY_SEEN)}, account_id ON memory_items "
            "FOR EACH ROW EXECUTE FUNCTION memory_items_log()").execute_if(dialect="postgresql"),
    ]
    return statements


for _statement in _memory_log_ddl():
    event.listen(MemoryItem.__table__, "after_create", _statement)


def _migrate_add_last_message_at_column():
    """Add last_message_at to sessions + backfill from the latest message
    timestamp per session (fallback to last_accessed / created_at when a
    session has no messages). Idempotent: column-add is guarded, and the
    backfill only touches rows where last_message_at is still NULL so it
    won't clobber live values on later restarts."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "last_message_at" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN last_message_at DATETIME")
        # Backfill any NULL rows: newest message timestamp, else last_accessed,
        # else created_at. Only fills NULLs so it's safe on every startup.
        conn.execute(
            """
            UPDATE sessions
               SET last_message_at = COALESCE(
                   (SELECT MAX(timestamp) FROM chat_messages
                     WHERE chat_messages.session_id = sessions.id),
                   last_accessed,
                   created_at
               )
             WHERE last_message_at IS NULL
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_sessions_last_message_at "
            "ON sessions(archived, last_message_at)"
        )
        conn.commit()
        logging.getLogger(__name__).info("Migrated: added + backfilled 'last_message_at' on sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"last_message_at migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_memory_extraction_enabled_column():
    """Add per-session auto memory extraction toggle."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()]
        if "memory_extraction_enabled" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN memory_extraction_enabled BOOLEAN DEFAULT 1")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added memory_extraction_enabled to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"memory_extraction_enabled migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_skill_injection_enabled_column():
    """Add per-session skill injection toggle."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()]
        if "skill_injection_enabled" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN skill_injection_enabled BOOLEAN DEFAULT 1")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added skill_injection_enabled to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"skill_injection_enabled migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_memory_injection_enabled_column():
    """Add per-session memory context injection toggle."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()]
        if "memory_injection_enabled" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN memory_injection_enabled BOOLEAN DEFAULT 1")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added memory_injection_enabled to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"memory_injection_enabled migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_session_generation_settings_columns():
    """Add per-chat model generation controls."""
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        additions = {
            "thinking_mode": "VARCHAR DEFAULT 'off'",
            "temperature_override": "FLOAT",
            "max_tokens_override": "INTEGER",
            "note_scope_id": "VARCHAR",
            "note_focus_task": "TEXT",
        }
        for name, sql_type in additions.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE sessions ADD COLUMN {name} {sql_type}")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"session generation settings migration failed: {e}")
    finally:
        if conn is not None:
            conn.close()

def _migrate_add_document_archived_column():
    """Add `archived` to documents (soft-archive flag). Guarded + idempotent."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(documents)")
        columns = [row[1] for row in cursor.fetchall()]
        if "archived" not in columns:
            conn.execute("ALTER TABLE documents ADD COLUMN archived BOOLEAN DEFAULT 0")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'archived' to documents")
    except Exception as e:
        logging.getLogger(__name__).warning(f"documents.archived migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


_DOCUMENT_VERSION_NUMBER_INDEX = "ux_document_versions_document_number"


def _migrate_document_version_number_unique():
    """Install the unique (document_id, version_number) index on old databases.

    Older writers computed ``version_count + 1`` without a guard, so some
    databases hold duplicate numbers. Those are renumbered first, in place and
    in order: within a document, rows sorted by (number, created_at, id) keep
    their number unless it collides with the row before, in which case they
    move to the next free number. Unaffected documents are untouched, and
    ``version_count`` is raised to the new highest number when needed.
    Idempotent: skipped once the index exists.
    """
    log = logging.getLogger(__name__)
    try:
        insp = inspect(engine)
        if not insp.has_table("document_versions"):
            return
        if any(ix.get("name") == _DOCUMENT_VERSION_NUMBER_INDEX for ix in insp.get_indexes("document_versions")):
            return
        with engine.begin() as conn:
            dup_docs = sorted({
                row[0] for row in conn.execute(text(
                    "SELECT document_id FROM document_versions "
                    "GROUP BY document_id, version_number HAVING COUNT(*) > 1"
                ))
            })
            for doc_id in dup_docs:
                rows = conn.execute(text(
                    "SELECT id, version_number FROM document_versions WHERE document_id = :d "
                    "ORDER BY version_number, created_at, id"
                ), {"d": doc_id}).fetchall()
                last = 0
                for ver_id, number in rows:
                    target = max(int(number or 0), last + 1)
                    if target != number:
                        conn.execute(text(
                            "UPDATE document_versions SET version_number = :n WHERE id = :i"
                        ), {"n": target, "i": ver_id})
                    last = target
                conn.execute(text(
                    "UPDATE documents SET version_count = :n "
                    "WHERE id = :d AND (version_count IS NULL OR version_count < :n)"
                ), {"n": last, "d": doc_id})
            if dup_docs:
                log.warning("Renumbered duplicate version numbers in %d document(s)", len(dup_docs))
            conn.execute(text(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {_DOCUMENT_VERSION_NUMBER_INDEX} "
                "ON document_versions (document_id, version_number)"
            ))
    except Exception as e:
        log.warning(f"document_versions unique index migration failed: {e}")


def _migrate_add_owner_column():
    """Add owner column to sessions table if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "owner" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN owner TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sessions_owner ON sessions(owner)")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'owner' column to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration check failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_model_endpoints():
    """Recreate model_endpoints table if schema changed (url->base_url)."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "base_url" not in columns:
            conn.execute("DROP TABLE IF EXISTS model_endpoints")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: dropped old model_endpoints table (schema change)")
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_endpoints migration check failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_hidden_models_column():
    """Add hidden_models column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "hidden_models" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN hidden_models TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'hidden_models' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"hidden_models migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_model_endpoint_owner_column():
    """Add owner column to model_endpoints if it doesn't exist.

    Without this column, the per-user model picker query
    `(owner == user) | (owner IS NULL)` fails with `OperationalError:
    no such column: model_endpoints.owner`, leaving non-admin users
    with an empty picker even when `allowed_models` is unrestricted.
    Backfills NULL for existing rows (treated as shared by the filter).
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "owner" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN owner VARCHAR")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_model_endpoints_owner ON model_endpoints(owner)")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'owner' column + index to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_endpoints.owner migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_provider_auth_id_column():
    """Add provider_auth_id column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "provider_auth_id" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN provider_auth_id VARCHAR")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_model_endpoints_provider_auth_id ON model_endpoints(provider_auth_id)")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'provider_auth_id' column + index to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_endpoints.provider_auth_id migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_model_type_column():
    """Add model_type column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "model_type" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN model_type TEXT DEFAULT 'llm'")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'model_type' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_type migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_model_endpoint_refresh_columns():
    """Add endpoint classification / refresh policy columns if missing."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "endpoint_kind" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN endpoint_kind TEXT DEFAULT 'auto'")
        if columns and "model_refresh_mode" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN model_refresh_mode TEXT DEFAULT 'auto'")
        if columns and "model_refresh_interval" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN model_refresh_interval INTEGER")
        if columns and "model_refresh_timeout" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN model_refresh_timeout INTEGER")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_endpoints refresh-policy migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_task_run_model_column():
    """Add model column to task_runs if it doesn't exist (records which model ran)."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(task_runs)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "model" not in columns:
            conn.execute("ALTER TABLE task_runs ADD COLUMN model TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'model' column to task_runs")
    except Exception as e:
        logging.getLogger(__name__).warning(f"task_runs model migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_supports_tools_column():
    """Add supports_tools column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "supports_tools" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN supports_tools BOOLEAN")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'supports_tools' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"supports_tools migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_model_tool_modes_column():
    """Add per-model tool-surface preferences to model_endpoints if missing."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "model_tool_modes" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN model_tool_modes TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'model_tool_modes' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_tool_modes migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_cached_models_column():
    """Add cached_models column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "cached_models" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN cached_models TEXT")
            conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"cached_models migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_pinned_models_column():
    """Add pinned_models column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "pinned_models" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN pinned_models TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'pinned_models' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"pinned_models migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_cookbook_serve_session_id_column():
    """Bind Cookbook cleanup to the serve session that owns the endpoint."""
    from sqlalchemy import inspect

    with engine.begin() as conn:
        columns = {
            column["name"]
            for column in inspect(conn).get_columns("model_endpoints")
        }

        if "cookbook_serve_session_id" not in columns:
            conn.execute(
                text(
                    "ALTER TABLE model_endpoints "
                    "ADD COLUMN cookbook_serve_session_id VARCHAR"
                )
            )


def _migrate_add_notes_sort_order():
    """Add sort_order, image_url, repeat columns to notes if they don't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(notes)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "sort_order" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN sort_order INTEGER DEFAULT 0")
        if columns and "image_url" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN image_url TEXT")
        if columns and "repeat" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN repeat TEXT DEFAULT 'none'")
        if columns and "ai_classification" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN ai_classification TEXT")
        if columns and "ai_content_hash" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN ai_content_hash TEXT")
        if columns and "agent_session_id" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN agent_session_id TEXT")
        if columns and "agent_undo" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN agent_undo TEXT")
        if columns and "due_tz" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN due_tz TEXT")
        if columns and "repeat_from" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN repeat_from TEXT")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"notes migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


# Original values of every note the markdown-content migrations rewrote. A row
# is written once, before that note is first changed, and never overwritten, so
# it always holds the pre-migration state. Rolling back is plain SQL:
#
#   UPDATE notes SET
#     content   = (SELECT content   FROM note_legacy_fields WHERE note_id = notes.id),
#     items     = (SELECT items     FROM note_legacy_fields WHERE note_id = notes.id),
#     image_url = (SELECT image_url FROM note_legacy_fields WHERE note_id = notes.id),
#     note_type = (SELECT note_type FROM note_legacy_fields WHERE note_id = notes.id)
#   WHERE id IN (SELECT note_id FROM note_legacy_fields);
#   DELETE FROM note_legacy_fields;
#   DROP TRIGGER IF EXISTS note_legacy_fields_follow_note_delete;
#
# That restores the columns as they were at migration time; edits made to
# those notes afterwards are lost, so it is a rollback, not a merge.
NOTE_LEGACY_FIELDS_DDL = (
    "CREATE TABLE IF NOT EXISTS note_legacy_fields ("
    "note_id TEXT PRIMARY KEY, content TEXT, items TEXT, image_url TEXT, "
    "note_type TEXT, migrated_at TEXT NOT NULL)"
)


# A backup row is only useful while its note exists. Every delete path (the
# route, the agent tool, calendar deletes, the CLI, the admin wipe, account
# deletion) goes through the `notes` table, so one trigger removes the row
# with its note instead of each path having to remember it.
NOTE_LEGACY_FIELDS_TRIGGER = "note_legacy_fields_follow_note_delete"
NOTE_LEGACY_FIELDS_TRIGGER_DDL = (
    f"CREATE TRIGGER IF NOT EXISTS {NOTE_LEGACY_FIELDS_TRIGGER} AFTER DELETE ON notes "
    "BEGIN DELETE FROM note_legacy_fields WHERE note_id = OLD.id; END"
)

def _note_migration_db_path() -> Optional[str]:
    """The SQLite file the note migrations open, or None.

    Resolved through `_sqlite_db_path`, so a driver-qualified URL such as
    `sqlite+pysqlite:///...` migrates like `sqlite:///...`. None for another
    backend, an in-memory database, or a file that does not exist yet.
    """
    try:
        path = _sqlite_db_path(make_url(DATABASE_URL))
    except Exception:
        return None
    if not path or not os.path.exists(path):
        return None
    return path


def _backup_note_legacy_fields(conn, note_id, content, items, image_url, note_type):
    conn.execute(
        "INSERT OR IGNORE INTO note_legacy_fields "
        "(note_id, content, items, image_url, note_type, migrated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (note_id, content, items, image_url, note_type, datetime.now(timezone.utc).isoformat()),
    )


def _migrate_unify_notes():
    """Fold the legacy `items` checklist into markdown task lines in `content`.

    A note is one markdown document now; the API derives `items` from the task
    lines. Every row that still has a non-empty `items` array gets the items
    appended to its content (see `merge_items_into_content`), then `items` is
    cleared. The original columns go to `note_legacy_fields` first, in the same
    transaction as the rewrite.

    Each row commits or rolls back on its own: one malformed legacy row is
    skipped, keeps its `items` for the next boot, and does not stop the rows
    after it. Idempotent: a converted row has `items` NULL and is not selected
    again.
    """
    import sqlite3
    from core.notes_markdown import load_legacy_items, merge_items_into_content
    db_path = _note_migration_db_path()
    if not db_path:
        return
    log = logging.getLogger(__name__)
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=_SQLITE_BUSY_TIMEOUT_SECONDS)
        conn.isolation_level = None
        columns = [row[1] for row in conn.execute("PRAGMA table_info(notes)").fetchall()]
        if not columns or "items" not in columns:
            return
        conn.execute(NOTE_LEGACY_FIELDS_DDL)
        candidate_ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM notes "
                "WHERE items IS NOT NULL AND items != '' AND items != '[]'"
            ).fetchall()
        ]
        converted = skipped = 0
        for note_id in candidate_ids:
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    row = conn.execute(
                        "SELECT id, content, items, image_url, note_type FROM notes "
                        "WHERE id = ? AND items IS NOT NULL AND items != '' AND items != '[]'",
                        (note_id,),
                    ).fetchone()
                    if not row:
                        conn.execute("COMMIT")
                        continue
                    _, content, items_raw, image_url, note_type = row
                    items = load_legacy_items(items_raw)
                    if items is None:
                        raise ValueError("items is not a JSON array")
                    new_content = merge_items_into_content(content, items)
                    _backup_note_legacy_fields(conn, note_id, content, items_raw, image_url, note_type)
                    conn.execute(
                        "UPDATE notes SET content = ?, items = NULL WHERE id = ?",
                        (new_content, note_id),
                    )
                    conn.execute("COMMIT")
                    converted += 1
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            except Exception as row_err:
                skipped += 1
                log.warning(f"notes unify migration: skipped note {note_id}: {row_err}")
        if skipped:
            log.warning(f"notes unify migration: {skipped} note(s) kept their items for a retry")
        if converted:
            log.info(f"Migrated: folded checklist items into content for {converted} note(s)")
    except Exception as e:
        log.warning(f"notes unify migration skipped: {e}")
    finally:
        if conn is not None:
            conn.close()


def _migrate_fold_image_url():
    """Move the legacy single `image_url` into content as `![](image_url)`.

    Keep the column as the identity of the legacy attachment for old writers.
    Skip content that already references the URL. `gallery_id` is left alone.
    Same backup, per-row isolation and idempotency as
    `_migrate_unify_notes`.
    """
    import sqlite3
    from core.notes_markdown import fold_image_url
    db_path = _note_migration_db_path()
    if not db_path:
        return
    log = logging.getLogger(__name__)
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=_SQLITE_BUSY_TIMEOUT_SECONDS)
        conn.isolation_level = None
        columns = [row[1] for row in conn.execute("PRAGMA table_info(notes)").fetchall()]
        if not columns or "image_url" not in columns:
            return
        conn.execute(NOTE_LEGACY_FIELDS_DDL)
        candidate_ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM notes "
                "WHERE image_url IS NOT NULL AND TRIM(image_url) != ''"
            ).fetchall()
        ]
        converted = skipped = 0
        for note_id in candidate_ids:
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    row = conn.execute(
                        "SELECT id, content, items, image_url, note_type FROM notes "
                        "WHERE id = ? AND image_url IS NOT NULL AND TRIM(image_url) != ''",
                        (note_id,),
                    ).fetchone()
                    if not row:
                        conn.execute("COMMIT")
                        continue
                    _, content, items_raw, image_url, note_type = row
                    new_content = fold_image_url(content, image_url)
                    if new_content == content:
                        conn.execute("COMMIT")
                        continue
                    _backup_note_legacy_fields(conn, note_id, content, items_raw, image_url, note_type)
                    conn.execute(
                        "UPDATE notes SET content = ? WHERE id = ?",
                        (new_content, note_id),
                    )
                    conn.execute("COMMIT")
                    converted += 1
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            except Exception as row_err:
                skipped += 1
                log.warning(f"notes image migration: skipped note {note_id}: {row_err}")
        if converted:
            log.info(f"Migrated: moved image_url into content for {converted} note(s)")
    except Exception as e:
        log.warning(f"notes image migration skipped: {e}")
    finally:
        if conn is not None:
            conn.close()


def _migrate_note_legacy_fields_cleanup():
    """Tie `note_legacy_fields` rows to their note's lifetime.

    Installs `NOTE_LEGACY_FIELDS_TRIGGER` once the backup table exists and
    drops the rows whose note was deleted before the trigger was there.
    Idempotent; a database without the backup table is left alone.
    """
    import sqlite3
    db_path = _note_migration_db_path()
    if not db_path:
        return
    log = logging.getLogger(__name__)
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "note_legacy_fields" not in tables or "notes" not in tables:
            return
        with conn:
            conn.execute(NOTE_LEGACY_FIELDS_TRIGGER_DDL)
            dropped = conn.execute(
                "DELETE FROM note_legacy_fields WHERE note_id NOT IN (SELECT id FROM notes)"
            ).rowcount
        if dropped:
            log.info(f"Cleaned up: dropped {dropped} note_legacy_fields row(s) of deleted notes")
    except Exception as e:
        log.warning(f"note_legacy_fields cleanup skipped: {e}")
    finally:
        if conn is not None:
            conn.close()


def _migrate_note_shares_cascade():
    """Rebuild a `note_shares` table that predates the `ON DELETE CASCADE`.

    Test builds of an earlier sharing design created `note_shares` with a
    plain `REFERENCES notes (id)` and a differently named unique index.
    `create_all` skips an existing table, so on those DBs deleting a shared
    note raised an IntegrityError. When the foreign key lacks the cascade,
    the table is recreated from the current model (columns, FK, indexes) and
    its rows copied, in one transaction. A table that already cascades is
    left alone.

    The copy is defensive about what those builds may have left: a missing
    `id`, timestamp or `permission` column, or a NULL in one, gets a default
    (`view` for the permission, the least access); an unknown permission
    becomes `view`; usernames are trimmed and lowercased; duplicate grants
    for one account collapse into one, keeping `edit` over `view`. Only rows
    that cannot be kept (no note, no username, a duplicate) are dropped, and
    each reason is counted in the log. `PRAGMA foreign_key_check` runs before
    the commit, so a rebuild that would leave a dangling row rolls back.
    """
    import sqlite3
    from sqlalchemy.dialects import sqlite as sqlite_dialect
    from sqlalchemy.schema import CreateIndex, CreateTable
    db_path = _note_migration_db_path()
    if not db_path:
        return
    log = logging.getLogger(__name__)
    conn = None
    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
        fks = conn.execute("PRAGMA foreign_key_list(note_shares)").fetchall()
        # (id, seq, table, from, to, on_update, on_delete, match)
        note_fk = [fk for fk in fks if fk[2] == "notes" and fk[3] == "note_id"]
        if not note_fk or all(fk[6].upper() == "CASCADE" for fk in note_fk):
            return
        table = NoteShare.__table__
        dialect = sqlite_dialect.dialect()
        create_sql = str(CreateTable(table).compile(dialect=dialect)).strip()
        if not create_sql.startswith("CREATE TABLE note_shares ("):
            raise RuntimeError("unexpected note_shares DDL")
        create_sql = create_sql.replace("CREATE TABLE note_shares (", "CREATE TABLE note_shares_new (", 1)
        index_sqls = [str(CreateIndex(ix).compile(dialect=dialect)) for ix in table.indexes]
        old_cols = {row[1] for row in conn.execute("PRAGMA table_info(note_shares)").fetchall()}
        if not {"note_id", "shared_with"} <= old_cols:
            raise RuntimeError("note_shares has no note_id/shared_with columns")
        now = "strftime('%Y-%m-%d %H:%M:%f', 'now')"
        source = {
            "id": "COALESCE(NULLIF(TRIM(id), ''), lower(hex(randomblob(16))))" if "id" in old_cols else "lower(hex(randomblob(16)))",
            "note_id": "note_id",
            "shared_with": "lower(trim(shared_with))",
            "permission": (
                "CASE WHEN lower(trim(permission)) IN ('view', 'edit') THEN lower(trim(permission)) ELSE 'view' END"
                if "permission" in old_cols else "'view'"
            ),
            "created_at": f"COALESCE(created_at, {now})" if "created_at" in old_cols else now,
            "updated_at": (
                f"COALESCE(updated_at, created_at, {now})" if "updated_at" in old_cols and "created_at" in old_cols
                else f"COALESCE(updated_at, {now})" if "updated_at" in old_cols
                else f"COALESCE(created_at, {now})" if "created_at" in old_cols
                else now
            ),
        }
        cols = [c.name for c in table.columns]
        missing = [c for c in cols if c not in source]
        if missing:
            raise RuntimeError(f"no copy rule for note_shares column(s) {missing}")
        ordered = ", ".join(f"{source[c]} AS {c}" for c in cols)
        rank_order = "CASE permission WHEN 'edit' THEN 0 ELSE 1 END, created_at, id"
        copy_sql = (
            f"INSERT INTO note_shares_new ({', '.join(cols)}) "
            f"SELECT {', '.join(cols)} FROM ("
            f"  SELECT *, ROW_NUMBER() OVER (PARTITION BY note_id, shared_with ORDER BY {rank_order}) AS rn"
            f"  FROM (SELECT {ordered} FROM note_shares"
            f"        WHERE note_id IN (SELECT id FROM notes) AND trim(COALESCE(shared_with, '')) != '')"
            f") WHERE rn = 1"
        )
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN")
        try:
            total = conn.execute("SELECT COUNT(*) FROM note_shares").fetchone()[0]
            orphans = conn.execute(
                "SELECT COUNT(*) FROM note_shares WHERE note_id IS NULL OR note_id NOT IN (SELECT id FROM notes)"
            ).fetchone()[0]
            no_user = conn.execute(
                "SELECT COUNT(*) FROM note_shares WHERE note_id IN (SELECT id FROM notes) "
                "AND trim(COALESCE(shared_with, '')) = ''"
            ).fetchone()[0]
            conn.execute("DROP TABLE IF EXISTS note_shares_new")
            conn.execute(create_sql)
            conn.execute(copy_sql)
            copied = conn.execute("SELECT COUNT(*) FROM note_shares_new").fetchone()[0]
            conn.execute("DROP TABLE note_shares")
            conn.execute("ALTER TABLE note_shares_new RENAME TO note_shares")
            for sql in index_sqls:
                conn.execute(sql)
            dangling = conn.execute("PRAGMA foreign_key_check(note_shares)").fetchall()
            if dangling:
                raise RuntimeError(f"{len(dangling)} note_shares row(s) would point at a missing note")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        duplicates = total - orphans - no_user - copied
        dropped = total - copied
        detail = f"{copied} row(s) kept, {dropped} dropped"
        if dropped:
            detail += f": {orphans} without a note, {no_user} without a username, {duplicates} duplicate(s)"
        log.info(f"Migrated: rebuilt note_shares with ON DELETE CASCADE ({detail})")
        if dropped:
            log.warning(f"note_shares cascade migration dropped {dropped} row(s) ({detail})")
    except Exception as e:
        log.warning(f"note_shares cascade migration skipped: {e}")
    finally:
        if conn is not None:
            try:
                conn.execute("PRAGMA foreign_keys=ON")
            except Exception:
                pass
            conn.close()


def _migrate_add_mode_column():
    """Add mode column to sessions table if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "mode" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN mode TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'mode' column to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration check for mode failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_folder_column():
    """Add folder column to sessions table if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "folder" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN folder TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'folder' column to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration check for folder failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_session_cwd_column():
    """Add cwd column to sessions table if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "cwd" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN cwd TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'cwd' column to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration check for cwd failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_session_is_incognito_column(target_engine=None):
    """Add explicit `is_incognito` metadata column + index on sessions (SQLite & PostgreSQL).

    NEVER infers incognito state from historical session display names (`Nobody`
    or `Incognito`); all pre-existing sessions safely default to False.
    """
    eff_engine = target_engine if target_engine is not None else engine
    with eff_engine.begin() as connection:
        schema = inspect(connection)
        if not schema.has_table("sessions"):
            return
        columns = {column["name"] for column in schema.get_columns("sessions")}
        if "is_incognito" not in columns:
            if connection.dialect.name == "postgresql":
                connection.execute(
                    text("ALTER TABLE sessions ADD COLUMN is_incognito BOOLEAN NOT NULL DEFAULT FALSE")
                )
            else:
                connection.execute(
                    text("ALTER TABLE sessions ADD COLUMN is_incognito BOOLEAN NOT NULL DEFAULT 0")
                )
            logger.info("Migrated: added 'is_incognito' column to sessions")
        index = next(
            (idx for idx in Session.__table__.indexes if idx.name == "ix_sessions_is_incognito"),
            None,
        )
        if index is not None:
            index.create(bind=connection, checkfirst=True)


def _migrate_add_session_endpoint_id_column():
    """Add the nullable binding and index without rewriting existing sessions."""
    with engine.begin() as connection:
        schema = inspect(connection)
        if not schema.has_table("sessions"):
            return
        columns = {column["name"] for column in schema.get_columns("sessions")}
        if "endpoint_id" not in columns:
            connection.execute(text("ALTER TABLE sessions ADD COLUMN endpoint_id VARCHAR"))
        index = next(index for index in Session.__table__.indexes if index.name == "ix_sessions_endpoint_id")
        index.create(bind=connection, checkfirst=True)


def _migrate_add_token_columns():
    """Add cumulative token tracking columns to sessions table."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "total_input_tokens" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN total_input_tokens INTEGER DEFAULT 0")
            conn.execute("ALTER TABLE sessions ADD COLUMN total_output_tokens INTEGER DEFAULT 0")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added token tracking columns to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration check for token columns failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_total_cost_usd():
    """Add cumulative USD cost column to sessions table."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "total_cost_usd" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN total_cost_usd REAL DEFAULT 0.0")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added total_cost_usd column to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration check for total_cost_usd failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_owner_to_table(table_name: str, index_name: str):
    """Generic helper: add owner TEXT column + index to a table if missing."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute(f"PRAGMA table_info({table_name})")
        columns = [row[1] for row in cursor.fetchall()]
        if "owner" not in columns:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN owner TEXT")
            conn.execute(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name}(owner)")
            conn.commit()
            logging.getLogger(__name__).info(f"Migrated: added 'owner' column to {table_name}")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration owner column for {table_name} failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_multiuser_owner_columns():
    """Add owner column to gallery_images, user_tools, comparisons."""
    _migrate_add_owner_to_table("gallery_images", "ix_gallery_images_owner")
    _migrate_add_owner_to_table("user_tools", "ix_user_tools_owner")
    _migrate_add_owner_to_table("comparisons", "ix_comparisons_owner")
    _migrate_add_owner_to_table("api_tokens", "ix_api_tokens_owner")
    # documents derived ownership from their session join until this column
    # existed; the legacy-owner sweep (below) backfills it on the next boot.
    _migrate_add_owner_to_table("documents", "ix_documents_owner")
    # Outgoing webhooks deliver only their owner's events; legacy rows are
    # assigned to the admin by _migrate_assign_legacy_owner.
    _migrate_add_owner_to_table("webhooks", "ix_webhooks_owner")


def _migrate_add_gallery_caption_column():
    """Add OCR/vision caption storage for gallery images."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(gallery_images)").fetchall()]
        if columns and "caption" not in columns:
            conn.execute("ALTER TABLE gallery_images ADD COLUMN caption TEXT DEFAULT ''")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added caption column to gallery_images")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration gallery caption column failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_api_token_scopes_column():
    """Add API token scopes for existing installs.

    Existing tokens get the current only-supported scope (`chat`) so they keep
    working after the schema migration, but route checks no longer treat tokens
    as an unscoped bearer credential.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(api_tokens)").fetchall()]
        if columns and "scopes" not in columns:
            conn.execute("ALTER TABLE api_tokens ADD COLUMN scopes TEXT NOT NULL DEFAULT 'chat'")
            conn.execute("UPDATE api_tokens SET scopes = 'chat' WHERE scopes IS NULL OR scopes = ''")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added scopes column to api_tokens")
    except Exception as e:
        logging.getLogger(__name__).warning(f"api_tokens.scopes migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_assign_legacy_owner():
    """Assign all null-owner data to the first (admin) user.

    Runs at boot AND periodically (sweep_null_owners) so that data created
    while auth is disabled / middleware is bypassed via localhost doesn't
    sit in the DB as world-visible. Previously only swept 5 tables; the
    actual set of owner-bearing tables is much larger.
    """
    import sqlite3
    import json as _json

    # Find admin user from auth.json. The auth schema uses `is_admin: True`,
    # not `role: "admin"` — old code looked for the wrong field and silently
    # fell through to "first user" every time.
    auth_path = os.path.join(os.path.dirname(DATABASE_URL.replace("sqlite:///", "")), "auth.json")
    if not os.path.isabs(auth_path):
        auth_path = AUTH_FILE
    admin_user = None
    try:
        with open(auth_path, "r", encoding="utf-8") as f:
            auth_data = _json.load(f)
        users = auth_data.get("users", {})
        if users:
            for uname, udata in users.items():
                if udata.get("is_admin") is True:
                    admin_user = uname
                    break
            if not admin_user:
                admin_user = next(iter(users))
    except Exception:
        pass

    if not admin_user:
        return

    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return

    logger = logging.getLogger(__name__)
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        # Every table with an `owner` column. New tables added later will be
        # picked up automatically because we only UPDATE when the column
        # exists; the explicit list documents intent.
        tables = [
            "sessions", "gallery_images", "user_tools",
            "comparisons", "documents", "signatures", "notes",
            "calendars", "calendar_events", "integrations",
            "scheduled_tasks", "task_runs", "crew_members",
            "gallery_albums", "gallery_people", "user_tool_data",
            "api_tokens", "webhooks",
        ]
        for table in tables:
            try:
                cursor = conn.execute(f"PRAGMA table_info({table})")
                columns = [row[1] for row in cursor.fetchall()]
                if "owner" in columns:
                    res = conn.execute(f"UPDATE {table} SET owner = ? WHERE owner IS NULL", (admin_user,))
                    if res.rowcount > 0:
                        logger.info(f"Assigned {res.rowcount} legacy rows in {table} to '{admin_user}'")
            except Exception as e:
                logger.warning(f"Legacy owner assignment for {table} failed: {e}")
        conn.commit()
    except Exception as e:
        logger.warning(f"Legacy owner migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

    # Memories without an owner. Not on an upgrade's first start, where the
    # table is still empty: they get the same owner when they are moved.
    try:
        from core.memory_move import give_ownerless_to
        claimed = give_ownerless_to(admin_user)
        if claimed:
            logger.info("Assigned %d memories without an owner to '%s'", claimed, admin_user)
    except Exception as e:
        logger.warning("Assigning memories without an owner failed: %s", e)

    # Also migrate user_prefs.json to per-user format
    prefs_path = USER_PREFS_FILE
    try:
        if os.path.exists(prefs_path):
            from core.optional_json import read_optional_json, write_optional_json
            prefs = read_optional_json(prefs_path)
            if "_users" not in prefs and prefs:
                # Flat format → nest ordinary preferences under the admin
                # user. Foreground fallback is an explicit per-owner opt-in,
                # so auth-disabled consent must remain inert at the flat root
                # rather than becoming consent for the first named owner.
                foreground_keys = {
                    "foreground_fallback_enabled",
                    "foreground_model_fallbacks",
                }
                named_prefs = {
                    key: value
                    for key, value in prefs.items()
                    if key not in foreground_keys
                }
                new_prefs = {
                    key: prefs[key]
                    for key in foreground_keys
                    if key in prefs
                }
                new_prefs["_users"] = {admin_user: named_prefs}
                write_optional_json(prefs_path, new_prefs, indent=2)
                logger.info(f"Migrated user_prefs.json to per-user format under '{admin_user}'")
    except Exception as e:
        logger.warning(f"user_prefs.json migration failed: {e}")


def _migration_columns(conn, table_name: str) -> dict[str, dict]:
    """Return portable column metadata for an existing migration table."""
    schema = inspect(conn)
    if not schema.has_table(table_name):
        return {}
    return {column["name"]: column for column in schema.get_columns(table_name)}


def _migration_add_columns(conn, table_name: str, columns: dict[str, str]) -> set[str]:
    """Add missing columns and return the names created in this transaction."""
    if not inspect(conn).has_table(table_name):
        return set()
    existing = _migration_columns(conn, table_name)
    added = set()
    for column_name, column_definition in columns.items():
        if column_name not in existing:
            conn.execute(text(
                f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}"
            ))
            added.add(column_name)
    return added


def _migrate_backfill_document_owner_from_session():
    """Backfill documents.owner from the owner of the linked chat session.

    Must run AFTER the owner column is added and BEFORE the blanket
    legacy-owner sweep, so session-linked docs get their *true* owner
    while only genuinely orphaned (sessionless) docs fall through to the
    admin assignment. Idempotent — only touches NULL-owner rows."""
    with engine.begin() as conn:
        columns = _migration_columns(conn, "documents")
        if not {"owner", "session_id"}.issubset(columns):
            return
        res = conn.execute(text(
            "UPDATE documents SET owner = ("
            "  SELECT s.owner FROM sessions s WHERE s.id = documents.session_id"
            ") WHERE owner IS NULL AND session_id IS NOT NULL "
            "AND EXISTS (SELECT 1 FROM sessions s WHERE s.id = documents.session_id "
            "            AND s.owner IS NOT NULL)"
        ))
        if res.rowcount:
            logging.getLogger(__name__).info(
                f"Backfilled owner on {res.rowcount} session-linked documents")


def _migrate_add_tidy_verdict():
    """Add tidy_verdict column to documents table if missing."""
    with engine.begin() as conn:
        added = _migration_add_columns(conn, "documents", {"tidy_verdict": "VARCHAR"})
        if added:
            logging.getLogger(__name__).info("Added tidy_verdict column to documents")


def _migrate_add_doc_source_email_cols():
    """Add source-email provenance columns to documents (for the Sign-and-Reply flow)."""
    cols_to_add = {
        "source_email_uid":        "VARCHAR",
        "source_email_folder":     "VARCHAR",
        "source_email_account_id": "VARCHAR",
        "source_email_message_id": "VARCHAR",
    }
    with engine.begin() as conn:
        if not _migration_columns(conn, "documents"):
            return
        added = _migration_add_columns(conn, "documents", cols_to_add)
        for column_name in sorted(added):
            logging.getLogger(__name__).info(
                f"Added {column_name} column to documents"
            )
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_documents_source_email_message_id "
            "ON documents (source_email_message_id)"
        ))


def _migrate_add_calendar_source_email_cols():
    """Add provenance fields so email-created events can link back to the email."""
    cols_to_add = {
        "source_email_uid": "VARCHAR",
        "source_email_folder": "VARCHAR",
        "source_email_account_id": "VARCHAR",
        "source_email_message_id": "VARCHAR",
    }
    with engine.begin() as conn:
        if not _migration_columns(conn, "calendar_events"):
            return
        _migration_add_columns(conn, "calendar_events", cols_to_add)
        for column_name in (
            "source_email_uid", "source_email_account_id", "source_email_message_id"
        ):
            conn.execute(text(
                f"CREATE INDEX IF NOT EXISTS ix_calendar_events_{column_name} "
                f"ON calendar_events ({column_name})"
            ))

def _migrate_add_task_automation_columns():
    """Add automation columns to scheduled_tasks table if missing."""
    new_cols = {
        "task_type": "VARCHAR DEFAULT 'llm'",
        "action": "VARCHAR",
        "trigger_type": "VARCHAR DEFAULT 'schedule'",
        "trigger_event": "VARCHAR",
        "trigger_count": "INTEGER",
        "trigger_counter": "INTEGER DEFAULT 0",
    }
    try:
        with engine.begin() as conn:
            columns = _migration_columns(conn, "scheduled_tasks")
            if not columns:
                return
            _migration_add_columns(conn, "scheduled_tasks", new_cols)

            # Check if prompt/schedule/scheduled_time are still NOT NULL — need table rebuild
            columns = _migration_columns(conn, "scheduled_tasks")
            constrained_columns = [
                column_name
                for column_name in ("prompt", "schedule", "scheduled_time")
                if column_name in columns and not columns[column_name].get("nullable", True)
            ]
            if constrained_columns and conn.dialect.name == "postgresql":
                for column_name in constrained_columns:
                    conn.execute(text(
                        f"ALTER TABLE scheduled_tasks ALTER COLUMN {column_name} DROP NOT NULL"
                    ))
            elif constrained_columns and conn.dialect.name != "sqlite":
                raise RuntimeError(
                    "scheduled_tasks nullable migration is unsupported for database "
                    f"dialect {conn.dialect.name}"
                )
            needs_rebuild = bool(
                constrained_columns and conn.dialect.name == "sqlite"
            )
            if needs_rebuild:
                logging.getLogger(__name__).info("Rebuilding scheduled_tasks to make prompt/schedule/scheduled_time nullable")
                conn.execute(text("ALTER TABLE scheduled_tasks RENAME TO _old_scheduled_tasks"))
                conn.execute(text("""
                    CREATE TABLE scheduled_tasks (
                        id VARCHAR PRIMARY KEY,
                        owner VARCHAR,
                        name VARCHAR NOT NULL,
                        prompt TEXT,
                        schedule VARCHAR,
                        scheduled_time VARCHAR,
                        scheduled_day INTEGER,
                        scheduled_date DATETIME,
                        next_run DATETIME,
                        last_run DATETIME,
                        status VARCHAR,
                        output_target VARCHAR,
                        session_id VARCHAR,
                        model VARCHAR,
                        endpoint_url VARCHAR,
                        run_count INTEGER,
                        created_at DATETIME NOT NULL,
                        updated_at DATETIME NOT NULL,
                        task_type VARCHAR DEFAULT 'llm',
                        action VARCHAR,
                        trigger_type VARCHAR DEFAULT 'schedule',
                        trigger_event VARCHAR,
                        trigger_count INTEGER,
                        trigger_counter INTEGER DEFAULT 0
                    )
                """))
                conn.execute(text("""
                    INSERT INTO scheduled_tasks
                    SELECT id, owner, name, prompt, schedule, scheduled_time,
                           scheduled_day, scheduled_date, next_run, last_run,
                           status, output_target, session_id, model, endpoint_url,
                           run_count, created_at, updated_at,
                           task_type, action, trigger_type, trigger_event,
                           trigger_count, trigger_counter
                    FROM _old_scheduled_tasks
                """))
                conn.execute(text("DROP TABLE _old_scheduled_tasks"))

            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_scheduled_tasks_due "
                "ON scheduled_tasks (status, next_run)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_scheduled_tasks_event "
                "ON scheduled_tasks (trigger_type, trigger_event, status)"
            ))
            logging.getLogger(__name__).info("Task automation columns migration complete")
    except Exception as e:
        logging.getLogger(__name__).exception(f"task automation migration failed: {e}")
        raise

def _migrate_add_email_oauth_columns():
    """Add Google OAuth and display_name columns to email_accounts if missing."""
    with engine.begin() as conn:
        _migration_add_columns(conn, "email_accounts", {
            "oauth_provider": "TEXT",
            "oauth_access_token": "TEXT",
            "oauth_refresh_token": "TEXT",
            "oauth_token_expiry": "TEXT",
            "display_name": "TEXT",
        })


def _migrate_add_oauth_config():
    """Add oauth_config column to mcp_servers table if missing."""
    with engine.begin() as conn:
        added = _migration_add_columns(conn, "mcp_servers", {"oauth_config": "TEXT"})
        if added:
            logging.getLogger(__name__).info("Added oauth_config column to mcp_servers")

def _migrate_add_disabled_tools():
    """Add disabled_tools column to mcp_servers table if missing."""
    with engine.begin() as conn:
        added = _migration_add_columns(conn, "mcp_servers", {"disabled_tools": "TEXT"})
        if added:
            logging.getLogger(__name__).info("Added disabled_tools column to mcp_servers")

def _migrate_add_mcp_oauth_tokens_column():
    """Add oauth_tokens column to mcp_servers table if missing.

    The model declares this column as EncryptedText, but the SQL type is plain
    TEXT on purpose: EncryptedText is a SQLAlchemy TypeDecorator that encrypts at
    the Python layer and stores the ciphertext as TEXT, so the DB column type is
    TEXT. This matches the existing encrypted columns (see _migrate_encrypt_*)."""
    with engine.begin() as conn:
        added = _migration_add_columns(conn, "mcp_servers", {"oauth_tokens": "TEXT"})
        if added:
            logging.getLogger(__name__).info("Added oauth_tokens column to mcp_servers")

def _migrate_add_task_v2_columns():
    """Add cron_expression, then_task_id, webhook_token to scheduled_tasks."""
    new_cols = {
        "cron_expression": "VARCHAR",
        "then_task_id": "VARCHAR",
        "webhook_token": "VARCHAR",
    }
    with engine.begin() as conn:
        if not _migration_columns(conn, "scheduled_tasks"):
            return
        _migration_add_columns(conn, "scheduled_tasks", new_cols)
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_scheduled_tasks_webhook "
            "ON scheduled_tasks (webhook_token)"
        ))
        if conn.dialect.name == "postgresql":
            then_task_fk = any(
                fk.get("constrained_columns") == ["then_task_id"]
                and fk.get("referred_table") == "scheduled_tasks"
                for fk in inspect(conn).get_foreign_keys("scheduled_tasks")
            )
            if not then_task_fk:
                conn.execute(text(
                    "ALTER TABLE scheduled_tasks "
                    "ADD CONSTRAINT fk_scheduled_tasks_then_task_id "
                    "FOREIGN KEY (then_task_id) REFERENCES scheduled_tasks(id) "
                    "ON DELETE SET NULL"
                ))
        logging.getLogger(__name__).info("Task v2 columns migration complete")

def _migrate_drop_ping_notes_tasks():
    """One-time cleanup: ping_notes and ping_events used to be seeded as
    user-facing tasks. They're now pure background scanners inside the
    scheduler (no LLM, don't belong in the Tasks UI). Remove existing rows
    + their runs for both. (tidy_sessions/documents/research stay as tasks.)"""
    targets = ("ping_notes", "ping_events")
    try:
        with engine.connect() as conn:
            for action in targets:
                conn.execute(text(
                    "DELETE FROM task_runs WHERE task_id IN "
                    "(SELECT id FROM scheduled_tasks WHERE action=:a)"
                ), {"a": action})
                r = conn.execute(text("DELETE FROM scheduled_tasks WHERE action=:a"), {"a": action})
                if r.rowcount:
                    logging.getLogger(__name__).info(f"Dropped {r.rowcount} {action} task row(s)")
            conn.commit()
    except Exception as e:
        logging.getLogger(__name__).debug(f"drop_ping_notes_tasks: {e}")


def _migrate_add_notifications_enabled():
    """Per-task notification on/off toggle (default ON)."""
    with engine.begin() as conn:
        added = _migration_add_columns(
            conn, "scheduled_tasks", {"notifications_enabled": "BOOLEAN DEFAULT TRUE"}
        )
        if added:
            logging.getLogger(__name__).info(
                "Added notifications_enabled column to scheduled_tasks"
            )


def _migrate_add_task_trigger_input_and_precheck():
    """Webhook payload opt-in and pre-run check columns on scheduled_tasks."""
    with engine.begin() as conn:
        added = _migration_add_columns(conn, "scheduled_tasks", {
            "webhook_pass_payload": "BOOLEAN DEFAULT FALSE",
            "precheck_command": "TEXT",
            "precheck_authority_json": "TEXT",
        })
        if added:
            logging.getLogger(__name__).info(
                "Added trigger-input/pre-check columns to scheduled_tasks"
            )


def _migrate_add_crew_member_id():
    """Add crew_member_id column to sessions and scheduled_tasks tables if missing."""
    with engine.begin() as conn:
        session_added = _migration_add_columns(
            conn, "sessions", {"crew_member_id": "TEXT"}
        )
        task_added = _migration_add_columns(
            conn, "scheduled_tasks", {"crew_member_id": "TEXT"}
        )
        if session_added:
            logging.getLogger(__name__).info("Added crew_member_id column to sessions")
        if task_added:
            logging.getLogger(__name__).info(
                "Added crew_member_id column to scheduled_tasks"
            )

def _migrate_add_assistant_columns():
    """Add is_default_assistant + timezone columns to crew_members for the personal-assistant feature."""
    with engine.begin() as conn:
        added = _migration_add_columns(conn, "crew_members", {
            "is_default_assistant": "BOOLEAN DEFAULT FALSE",
            "timezone": "TEXT",
        })
        if "is_default_assistant" in added:
            logging.getLogger(__name__).info(
                "Added is_default_assistant column to crew_members"
            )
        if "timezone" in added:
            logging.getLogger(__name__).info("Added timezone column to crew_members")





class Note(TimestampMixin, Base):
    """A Google Keep-style note or checklist."""
    __tablename__ = "notes"

    id         = Column(String, primary_key=True, index=True)
    owner      = Column(String, nullable=True, index=True)
    title      = Column(String, default="")
    content    = Column(Text, nullable=True)
    items      = Column(Text, nullable=True)       # JSON string of [{text, done}]
    note_type  = Column(String, default="note")     # "note" or "checklist"
    color      = Column(String, nullable=True)
    label      = Column(String, nullable=True)
    pinned     = Column(Boolean, default=False)
    archived   = Column(Boolean, default=False)
    due_date   = Column(String, nullable=True)
    # IANA zone the wall-clock due_date was written in (core/note_reminders.py).
    due_tz     = Column(String, nullable=True)
    source     = Column(String, default="user")     # "user" or "agent"
    session_id = Column(String, nullable=True)
    sort_order = Column(Integer, default=0)
    image_url  = Column(String, nullable=True)      # uploaded image URL (relative path)
    gallery_id = Column(String, nullable=True, index=True)  # stable Gallery image for drawings
    repeat     = Column(String, default="none")     # none, daily, weekly, monthly, yearly
    # What a repeating reminder steps on from: None/"due" (its due date, once
    # delivered) or "completion" (when its tasks are all ticked); see
    # core/note_reminders.py.
    repeat_from = Column(String, nullable=True)
    # Auto-AI fields — populated by /api/notes/{id}/classify. The classification
    # JSON shape is { kind, solvable, confidence, task_prompt, tools, items?: [...] }.
    # Content hash gates re-classification (avoid LLM spend on every save).
    ai_classification = Column(Text, nullable=True)
    ai_content_hash   = Column(String, nullable=True)
    # Chat session spawned by the note's "Agent" button (solve-this-todo).
    # The note shows a clickable tag that opens this session for review.
    agent_session_id  = Column(String, nullable=True)
    # The note as it was before the last agent edit (JSON: title, content,
    # items as stored, plus a digest of what the agent wrote), so the owner
    # can undo it while nobody has changed the note since.
    agent_undo        = Column(Text, nullable=True)
    # When the note went to the Trash (core/note_trash.py); None for a live
    # note. Trashed notes are hidden everywhere until restored or purged.
    deleted_at        = Column(DateTime, nullable=True, index=True)
    # The calendar event (CalendarEvent.uid) a calendar reminder note belongs
    # to. NULL for other notes and for reminders made before the link; those
    # are matched by title once and then linked (routes/calendar_routes.py).
    event_uid         = Column(String, nullable=True, index=True)


class NoteShare(TimestampMixin, Base):
    """Another account's access to a note: `view` (read) or `edit` (content,
    title and tasks). The owner stays on `Note.owner`; one row per
    collaborator."""
    __tablename__ = "note_shares"
    __table_args__ = (
        Index("ux_note_shares_note_user", "note_id", "shared_with", unique=True),
    )

    id          = Column(String, primary_key=True, index=True)
    note_id     = Column(String, ForeignKey("notes.id", ondelete="CASCADE"), nullable=False, index=True)
    shared_with = Column(String, nullable=False, index=True)  # username, lowercased
    permission  = Column(String, nullable=False, default="view")  # "view" | "edit"


class NoteVersion(Base):
    """An earlier state of a note, kept so its owner can go back to it.

    `fields` is the note's `core.note_agent_scope.UNDO_FIELDS` as stored just
    before a change (JSON), `source` what made that change: `agent`, `user`
    (a save in the window, a tick, an added task) or `restore`. `author` is
    the account that saved (a collaborator's edit stays in the owner's
    history); `session_id` the chat, for an agent edit. Written and read by
    core.note_versions only.
    """
    __tablename__ = "note_versions"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    note_id    = Column(String, ForeignKey("notes.id", ondelete="CASCADE"), nullable=False, index=True)
    owner      = Column(String, nullable=True, index=True)
    created_at = Column(DateTime, default=utcnow_naive, nullable=False)
    source     = Column(String, nullable=False)
    session_id = Column(String, nullable=True)
    author     = Column(String, nullable=True)
    fields     = Column(Text, nullable=False)
    digest     = Column(String, nullable=False)


class NoteCompletion(Base):
    """One finished round of a repeat-from-completion note.

    Ticking the last open task of such a note moves its reminder to the next
    occurrence and unticks the checklist for the next round. This row keeps
    what was finished: the occurrence's due date (`due_date`), the date the
    reminder moved to (`next_due_date`), and the checklist as ticked
    (`tasks`, JSON list of {text, done, indent}). `completed_by` is the
    account that ticked the last task. Written in the same transaction as the
    advance and the reset (core.note_completions), so all three land together
    or not at all.
    """
    __tablename__ = "note_completions"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    note_id       = Column(String, ForeignKey("notes.id", ondelete="CASCADE"), nullable=False, index=True)
    owner         = Column(String, nullable=True, index=True)
    completed_at  = Column(DateTime, default=utcnow_naive, nullable=False)
    completed_by  = Column(String, nullable=True)
    due_date      = Column(String, nullable=True)
    next_due_date = Column(String, nullable=True)
    due_tz        = Column(String, nullable=True)
    tasks         = Column(Text, nullable=False, default="[]")


class ReminderDelivery(Base):
    """One delivered (or being delivered) reminder occurrence: the receipt.

    Written by src.reminders.receipts for every provider that schedules
    through the shared reminder service (calendar events, email reply
    reminders). The unique key on (owner, source, source_id, occurrence_key)
    makes a second send of the same occurrence impossible, from a second
    process or a second scan. `status` is `sending` while a delivery is in
    flight and `sent` once it went out; a failed send removes its row so the
    next scan retries.
    """
    __tablename__ = "reminder_deliveries"
    __table_args__ = (
        Index("ux_reminder_deliveries_occurrence", "owner", "source", "source_id", "occurrence_key", unique=True),
    )

    id             = Column(Integer, primary_key=True, autoincrement=True)
    owner          = Column(String, nullable=False, default="")
    source         = Column(String, nullable=False)
    source_id      = Column(String, nullable=False)
    occurrence_key = Column(String, nullable=False)
    channel        = Column(String, nullable=True)
    status         = Column(String, nullable=False, default="sending")
    created_at     = Column(DateTime, default=utcnow_naive, nullable=False, index=True)
    delivered_at   = Column(DateTime, nullable=True)


class EmailReplyReminder(Base):
    """A "remind me to reply" set on one email message.

    Owned by the mail app (src/email_reply_reminders.py): the reminder lives
    with the message it is about, not in a note. `remind_at` is UTC. The
    shared reminder service delivers it once; `done_at` is set then, or when
    the owner clears it, and a message already answered by then is not
    reminded about.
    """
    __tablename__ = "email_reply_reminders"

    id         = Column(String, primary_key=True)
    owner      = Column(String, nullable=False, default="", index=True)
    account_id = Column(String, nullable=True)
    folder     = Column(String, nullable=False, default="INBOX")
    uid        = Column(String, nullable=True)
    message_id = Column(String, nullable=True, index=True)
    subject    = Column(String, nullable=False, default="")
    sender     = Column(String, nullable=False, default="")
    text       = Column(Text, nullable=True)
    remind_at  = Column(DateTime, nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow_naive, nullable=False)
    done_at    = Column(DateTime, nullable=True, index=True)
    outcome    = Column(String, nullable=True)  # delivered | answered | cleared


class CalendarCal(TimestampMixin, Base):
    """A calendar (e.g. 'Personal', 'TimeTree')."""
    __tablename__ = "calendars"

    id    = Column(String, primary_key=True, index=True)
    owner = Column(String, nullable=True, index=True)
    name  = Column(String, nullable=False)
    color = Column(String, default="#5b8abf")
    source = Column(String, default="local")  # "local" or "caldav"
    # UUID of the CalDAV account in user prefs that owns this calendar.
    # NULL for local calendars and for CalDAV calendars created before
    # multi-account support was added (treated as "use any configured account").
    account_id = Column(String, nullable=True, index=True)
    caldav_base_url = Column(String, nullable=True)

    events = relationship("CalendarEvent", back_populates="calendar", cascade="all, delete-orphan")


class CalendarEvent(TimestampMixin, Base):
    """A calendar event."""
    __tablename__ = "calendar_events"

    uid         = Column(String, primary_key=True, index=True)
    calendar_id = Column(String, ForeignKey("calendars.id"), nullable=False, index=True)
    summary     = Column(String, nullable=False, default="")
    description = Column(Text, default="")
    location    = Column(String, default="")
    dtstart     = Column(DateTime, nullable=False, index=True)
    dtend       = Column(DateTime, nullable=False)
    all_day     = Column(Boolean, default=False)
    # True when dtstart/dtend are stored as UTC instants (set on import paths
    # that preserve the source TZID). False = legacy naive-local. Drives the
    # `Z`-suffix on serialization so the frontend interprets correctly.
    is_utc      = Column(Boolean, default=False, nullable=False)
    rrule       = Column(String, default="")
    recurrence_exdates = Column(Text, default="")  # JSON list of skipped occurrence starts
    tzid        = Column(String, nullable=True)
    color       = Column(String, nullable=True)  # per-event color override
    status      = Column(String, default="confirmed")  # confirmed, cancelled
    importance  = Column(String, default="normal")    # low | normal | high | critical
    event_type  = Column(String, nullable=True)        # work | personal | health | travel | meal | social | admin | other
    last_pinged = Column(DateTime, nullable=True)      # last time the assistant pinged about this event
    # "caldav" = pulled from a CalDAV server (so the sync may prune it when it
    # vanishes upstream). NULL/local = created locally (agent, email triage, or
    # a UI event whose write-back failed) and must NOT be pruned by the sync.
    origin      = Column(String, nullable=True, index=True)
    remote_href = Column(String, nullable=True)        # CalDAV object URL for updates/deletes
    remote_etag = Column(String, nullable=True)        # Last seen CalDAV ETag, when available
    # Full iCalendar text of the remote object as last pulled/pushed. Write-back
    # patches this in place so properties Theseus does not model (attendees,
    # alarms, overrides, categories, TZID) survive an edit.
    ical_raw    = Column(Text, nullable=True)
    caldav_sync_pending = Column(String, nullable=True) # create | update | delete retry marker
    # Minutes before the start the event's reminder fires; NULL = none set.
    # Mirrors one VALARM of ical_raw (src/calendar_alarms.py) and is
    # delivered as a linked Note reminder.
    reminder_minutes = Column(Integer, nullable=True)
    # Provenance for events extracted from email. UID/folder form the frontend
    # deep link: #email=<folder>:<imap uid>.
    source_email_uid = Column(String, nullable=True, index=True)
    source_email_folder = Column(String, nullable=True)
    source_email_account_id = Column(String, nullable=True, index=True)
    source_email_message_id = Column(String, nullable=True, index=True)

    calendar = relationship("CalendarCal", back_populates="events")


class EmailCalendarInvitation(TimestampMixin, Base):
    """Revision/tombstone state for one owner's email invitation source."""
    __tablename__ = "email_calendar_invitations"

    id = Column(String, primary_key=True)
    owner = Column(String, nullable=False, index=True)
    sender = Column(String, nullable=False)
    source_uid = Column(String, nullable=False)
    recurrence_id = Column(String, nullable=False, default="")
    event_uid = Column(String, nullable=True)
    sequence = Column(Integer, nullable=False, default=0)
    stamp = Column(String, nullable=False, default="")
    cancelled = Column(Boolean, nullable=False, default=False)


class CalendarDeletedEvent(TimestampMixin, Base):
    """Hidden CalDAV delete tombstone retained until remote delete succeeds."""
    __tablename__ = "caldav_deleted_events"

    uid = Column(String, primary_key=True, index=True)
    owner = Column(String, nullable=True, index=True)
    calendar_id = Column(String, nullable=True, index=True)
    remote_href = Column(String, nullable=True)
    remote_etag = Column(String, nullable=True)
    caldav_base_url = Column(String, nullable=True)
    summary = Column(String, nullable=True)
    last_error = Column(Text, nullable=True)


class Integration(TimestampMixin, Base):
    """An external service connection (email, RSS, webhook, etc.)."""
    __tablename__ = "integrations"

    id     = Column(String, primary_key=True, index=True)
    owner  = Column(String, nullable=True, index=True)
    name   = Column(String, nullable=False)
    type   = Column(String, nullable=False)  # "email", "rss", "webhook"
    config = Column(JSON, nullable=True)     # type-specific config
    enabled = Column(Boolean, default=True)





def _migrate_email_account_default_invariant():
    """Normalize legacy duplicates and install durable at-most-one enforcement.

    Older databases only had a non-unique ``(owner, is_default)`` lookup index.
    Keep the oldest default deterministically in each normalized owner scope,
    then add the same partial functional unique index used for fresh schemas.
    """
    dialect_name = engine.dialect.name
    index_ddl = _EMAIL_ACCOUNT_DEFAULT_INDEX_DDL.get(dialect_name)
    if index_ddl is None:
        logger.warning(
            "Email-account default uniqueness is not available for database "
            "dialect %s; mutations remain serialized but are not protected by "
            "a database constraint",
            dialect_name,
        )
        return

    try:
        with engine.begin() as conn:
            if not inspect(conn).has_table(EmailAccount.__tablename__):
                return
            default_rows = conn.execute(text("""
                SELECT id, owner
                FROM email_accounts
                WHERE is_default IS TRUE
                ORDER BY
                    COALESCE(owner, ''),
                    CASE WHEN created_at IS NULL THEN 1 ELSE 0 END,
                    created_at,
                    id
            """)).mappings()
            seen_owner_keys = set()
            duplicate_ids = []
            for row in default_rows:
                owner_key = row["owner"] or ""
                if owner_key in seen_owner_keys:
                    duplicate_ids.append(row["id"])
                else:
                    seen_owner_keys.add(owner_key)

            for account_id in duplicate_ids:
                conn.execute(
                    text("UPDATE email_accounts SET is_default = :value WHERE id = :id"),
                    {"value": False, "id": account_id},
                )
            conn.execute(text(index_ddl))

        if duplicate_ids:
            logger.warning(
                "Normalized %d duplicate default email account(s) before "
                "installing %s",
                len(duplicate_ids),
                _EMAIL_ACCOUNT_DEFAULT_INDEX,
            )
    except Exception:
        # Starting without the constraint would silently retain the race this
        # migration is intended to close.  Fail startup so an operator sees and
        # can repair an incompatible schema instead of accepting unsafe writes.
        logger.exception("Failed to enforce the email-account default invariant")
        raise


def _migrate_seed_email_account():
    """Atomically seed one legacy default account when no account exists.

    Reading settings is intentionally done before taking the owner mutex.  The
    decisive emptiness check and insert share one locked transaction, so two
    application workers starting together cannot both seed a default row.
    """
    import json as _json
    import uuid as _uuid

    settings_file = Path(SETTINGS_FILE)
    if not settings_file.exists():
        return
    try:
        from core.optional_json import read_optional_json
        s = read_optional_json(settings_file, store="settings")
    except Exception:
        return

    imap_host = (s.get("imap_host") or "").strip()
    smtp_host = (s.get("smtp_host") or "").strip()
    if not imap_host and not smtp_host:
        return

    db = None
    try:
        if not inspect(engine).has_table(EmailAccount.__tablename__):
            return
        db = SessionLocal()
        lock_email_account_owner_mutations(db, "")
        if db.get(EmailLegacyMigrationState, "settings-import-v1") is not None:
            return
        existing = db.execute(text("SELECT COUNT(*) FROM email_accounts")).scalar() or 0
        # A previously configured account already supersedes flat settings.
        # Mark the import even then, so later deletion cannot resurrect it.
        db.add(EmailLegacyMigrationState(name="settings-import-v1"))
        if existing > 0:
            db.commit()
            return

        now = utcnow_naive()
        db.execute(text("""
            INSERT INTO email_accounts
              (id, owner, name, is_default, enabled,
               imap_host, imap_port, imap_user, imap_password, imap_starttls,
               smtp_host, smtp_port, smtp_user, smtp_password,
               from_address, created_at, updated_at)
            VALUES
              (:id, :owner, :name, :is_default, :enabled,
               :imap_host, :imap_port, :imap_user, :imap_password, :imap_starttls,
               :smtp_host, :smtp_port, :smtp_user, :smtp_password,
               :from_address, :created_at, :updated_at)
        """), {
            "id": _uuid.uuid4().hex,
            "owner": None,
            "name": "Default",
            "is_default": True,
            "enabled": True,
            "imap_host": imap_host,
            "imap_port": int(s.get("imap_port") or _DEFAULT_IMAP_PORT),
            "imap_user": s.get("imap_user") or "",
            "imap_password": s.get("imap_password") or "",
            "imap_starttls": bool(s.get("imap_starttls", True)),
            "smtp_host": smtp_host,
            "smtp_port": int(s.get("smtp_port") or _DEFAULT_SMTP_PORT),
            "smtp_user": s.get("smtp_user") or "",
            "smtp_password": s.get("smtp_password") or "",
            "from_address": s.get("email_from") or "",
            "created_at": now,
            "updated_at": now,
        })
        db.commit()
        logger.info("Seeded email_accounts 'Default' from settings.json")
    except Exception as e:
        if db is not None:
            db.rollback()
        logger.warning("seed email account migration: %s", e)
    finally:
        if db is not None:
            db.close()


def _legacy_single_user_owner(auth_file):
    """Only the historical top-level single-user format proves sole identity."""
    import re
    import stat
    from src.owner_identity import RESERVED_AUTH_USERNAMES

    from src.constants import USERNAME_MAX_LENGTH

    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate authentication key")
            result[key] = value
        return result

    path = Path(auth_file)
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            return ""
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
                return ""
            data = json.load(handle, object_pairs_hook=unique_keys)
            after = os.fstat(handle.fileno())
            if not os.path.samestat(after, path.lstat()) or (
                opened.st_size, opened.st_mtime_ns
            ) != (after.st_size, after.st_mtime_ns):
                return ""
    except (OSError, ValueError, RecursionError):
        return ""
    if not isinstance(data, dict) or "users" in data or "deleting" in data:
        return ""
    username = data.get("username")
    hashed = data.get("password_hash")
    if not isinstance(username, str) or not isinstance(hashed, str):
        return ""
    owner = username.strip().lower()
    if not owner or len(owner) > USERNAME_MAX_LENGTH or owner in RESERVED_AUTH_USERNAMES or owner in (".", "..") or any(
        c in "/\\" or not c.isprintable() for c in owner
    ):
        return ""
    if not re.fullmatch(r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}", hashed):
        return ""
    return owner


def _assign_legacy_mailbox(db, row, owner, source):
    """Assign one unresolved row under both owner mutexes; audit atomically."""
    if str(row.owner or "").strip():
        raise ValueError("Mailbox already has an explicit owner")
    existing_default = db.query(EmailAccount.id).filter(
        func.lower(func.trim(EmailAccount.owner)) == owner,
        EmailAccount.is_default.is_(True),
    ).first()
    if existing_default:
        row.is_default = False
    row.owner = owner
    db.add(EmailAccountOwnershipResolution(
        account_id=row.id, assigned_owner=owner, source=source,
        resolved_at=utcnow_naive(),
    ))
    db.flush()


def _migrate_assign_ownerless_email_accounts(target_engine=None, *, auth_file=None) -> int:
    """Assess ownership once, before the historical auth format is upgraded.

    A current sole user, first admin or mailbox address is not evidence.
    If no trustworthy old single-user record exists, retain unresolved rows.
    The assessment and any assignments commit together, so restart cannot
    rerun the automatic policy against a different set of accounts.
    """
    eff_engine = target_engine if target_engine is not None else engine
    if not inspect(eff_engine).has_table("email_accounts"):
        return 0
    owner = _legacy_single_user_owner(auth_file or AUTH_FILE)
    factory = sessionmaker(bind=eff_engine)
    migrated = 0
    with factory.begin() as db:
        lock_email_account_owner_mutations(db, "", owner)
        if db.get(EmailLegacyMigrationState, "ownership-v1") is not None:
            return 0
        # Explicit evidence of another identity contradicts single-user
        # provenance, even if the old authentication file still exists.
        if owner and db.query(EmailAccount.id).filter(
            func.trim(func.coalesce(EmailAccount.owner, "")) != "",
            func.lower(func.trim(EmailAccount.owner)) != owner,
        ).first():
            owner = ""
        if owner:
            rows = db.query(EmailAccount).filter(
                func.trim(func.coalesce(EmailAccount.owner, "")) == "",
            ).order_by(EmailAccount.is_default.desc(), EmailAccount.id).all()
            for row in rows:
                _assign_legacy_mailbox(db, row, owner, "legacy-single-user")
                migrated += 1
        db.add(EmailLegacyMigrationState(name="ownership-v1"))
    if migrated:
        logger.info("Restored %d legacy mailbox ownership bindings from historical single-user auth", migrated)
    return migrated



# WARNING: Foreign-key enforcement is enabled globally for all SQLite connections.
# Any future migrations or schema changes that temporarily violate foreign-key
# constraints will fail. To perform such operations, foreign_keys must be
# temporarily disabled around the migration workflow.
def _migrate_add_task_authority_column():
    """Retain snapshots after legacy task-table rebuilds; support all DBs."""
    from sqlalchemy import inspect
    with engine.begin() as conn:
        columns = {column["name"] for column in inspect(conn).get_columns("scheduled_tasks")}
        if "request_authority_json" not in columns:
            conn.execute(text("ALTER TABLE scheduled_tasks ADD COLUMN request_authority_json TEXT"))


def _migrate_add_task_timezone_column():
    """Add the nullable per-task IANA timezone. Existing rows stay NULL (legacy UTC)."""
    from sqlalchemy import inspect
    with engine.begin() as conn:
        columns = {column["name"] for column in inspect(conn).get_columns("scheduled_tasks")}
        if "timezone" not in columns:
            conn.execute(text("ALTER TABLE scheduled_tasks ADD COLUMN timezone VARCHAR"))


def _migrate_add_task_run_slot_column():
    """Add TaskRun.scheduled_for and its unique (task_id, scheduled_for) index.

    Existing rows stay NULL; NULLs never collide in a unique index on SQLite
    or Postgres, so the index only constrains new scheduled runs.
    """
    from sqlalchemy import inspect
    with engine.begin() as conn:
        columns = {column["name"] for column in inspect(conn).get_columns("task_runs")}
        if "scheduled_for" not in columns:
            column_type = "TIMESTAMP" if conn.dialect.name == "postgresql" else "DATETIME"
            conn.execute(text(f"ALTER TABLE task_runs ADD COLUMN scheduled_for {column_type}"))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_runs_task_slot "
            "ON task_runs (task_id, scheduled_for)"
        ))


def _migrate_add_task_run_retry_columns():
    """Add TaskRun.attempt and TaskRun.retry_at. Existing rows stay NULL."""
    from sqlalchemy import inspect
    with engine.begin() as conn:
        columns = {column["name"] for column in inspect(conn).get_columns("task_runs")}
        if "attempt" not in columns:
            conn.execute(text("ALTER TABLE task_runs ADD COLUMN attempt INTEGER"))
        if "retry_at" not in columns:
            column_type = "TIMESTAMP" if conn.dialect.name == "postgresql" else "DATETIME"
            conn.execute(text(f"ALTER TABLE task_runs ADD COLUMN retry_at {column_type}"))


def _migrate_add_webhook_deliveries_table():
    """Create the outgoing-webhook delivery log (and its index) if missing.

    ``create_all`` normally makes it already; this keeps the step explicit and
    idempotent for databases whose metadata pass was skipped or partial.
    """
    WebhookDelivery.__table__.create(bind=engine, checkfirst=True)


def init_db():
    """
    Initialize the database by creating all tables.
    Should be called when starting the application.
    """
    # Before anything can call secret_storage.encrypt(), which would create a
    # throwaway .app_key and hide the loss of the real one.
    key_evidence = _preflight_app_key_for_encrypted_rows()
    _migrate_model_endpoints()
    Base.metadata.create_all(bind=engine)
    # Lock the DB file (and any SQLite sidecars) to 0o600 — it holds bearer-token
    # + bcrypt hashes and encrypted provider keys. POSIX only; safe_chmod no-ops
    # on Windows (ACL-restricted profile dir) and the path helper returns None for
    # Postgres / in-memory. Must stay AFTER create_all: the file is born here at
    # the umask default, and nothing below resets the mode. The path comes from
    # engine.url (SQLAlchemy's parsed URL), so a driver-qualified or query-tagged
    # DATABASE_URL still resolves to the real file instead of slipping through.
    db_path = _sqlite_db_path(engine.url)
    if db_path is not None:
        # Fail closed-loud on the main file: this is the only access control on
        # it, so if the chmod genuinely fails (read-only FS, foreign owner) an
        # operator should hear about it. safe_chmod also returns False as a
        # Windows no-op, so guard on IS_WINDOWS to avoid a spurious warning there.
        if not safe_chmod(db_path, 0o600) and not IS_WINDOWS:
            logger.warning(
                "Could not restrict %s to 0o600; it holds secrets and may be "
                "world-readable. Check filesystem permissions and ownership.",
                db_path,
            )
        # Re-lock any sidecars present at startup. New ones inherit the main
        # file's mode (now 0o600, since we set it first), and they're usually
        # absent here, but a stale -wal/-shm/-journal left by an older 0o644
        # install could still expose secret pages. Absent sidecars are the
        # normal case, not an error — only a failed chmod warrants a warning.
        for suffix in _SQLITE_SIDECARS:
            sidecar = db_path + suffix
            if (
                os.path.exists(sidecar)
                and not safe_chmod(sidecar, 0o600)
                and not IS_WINDOWS
            ):
                logger.warning(
                    "Could not restrict %s to 0o600; it may expose DB pages.",
                    sidecar,
                )
    # Preserve the SQLite permission boundary before writing recovery data.
    _migrate_encrypt_session_headers(verified_key_digest=key_evidence)
    _migrate_add_hidden_models_column()
    _migrate_add_cached_models_column()
    _migrate_add_pinned_models_column()
    _migrate_add_cookbook_serve_session_id_column()
    _migrate_add_notes_sort_order()
    _migrate_unify_notes()
    _migrate_fold_image_url()
    _migrate_note_legacy_fields_cleanup()
    _migrate_note_shares_cascade()
    _migrate_add_model_type_column()
    _migrate_add_model_endpoint_refresh_columns()
    _migrate_add_model_endpoint_owner_column()
    _migrate_add_provider_auth_id_column()
    _migrate_add_supports_tools_column()
    _migrate_add_model_tool_modes_column()
    _migrate_add_task_run_model_column()
    _migrate_add_owner_column()
    _migrate_add_document_archived_column()
    _migrate_document_version_number_unique()
    _migrate_add_last_message_at_column()
    _migrate_add_memory_extraction_enabled_column()
    _migrate_add_memory_injection_enabled_column()
    _migrate_add_skill_injection_enabled_column()
    _migrate_add_session_generation_settings_columns()
    _migrate_add_folder_column()
    _migrate_add_session_cwd_column()
    _migrate_add_session_endpoint_id_column()
    _migrate_add_session_is_incognito_column()
    _migrate_add_token_columns()
    _migrate_add_total_cost_usd()
    _migrate_add_mode_column()
    _migrate_add_multiuser_owner_columns()
    _migrate_add_gallery_caption_column()
    _migrate_add_api_token_scopes_column()
    _migrate_backfill_document_owner_from_session()
    _migrate_assign_legacy_owner()
    _migrate_add_tidy_verdict()
    _migrate_add_doc_source_email_cols()
    _migrate_add_calendar_source_email_cols()
    _migrate_add_oauth_config()
    _migrate_add_email_oauth_columns()
    _migrate_add_task_automation_columns()
    _migrate_add_task_authority_column()
    _migrate_add_task_timezone_column()
    _migrate_add_task_run_slot_column()
    _migrate_add_task_run_retry_columns()
    _migrate_add_webhook_deliveries_table()
    _migrate_add_disabled_tools()
    _migrate_add_mcp_oauth_tokens_column()
    _migrate_add_task_v2_columns()
    _migrate_add_notifications_enabled()
    _migrate_add_task_trigger_input_and_precheck()
    _migrate_drop_ping_notes_tasks()
    _migrate_add_crew_member_id()
    _migrate_add_assistant_columns()
    _migrate_add_email_smtp_security()
    _migrate_email_account_default_invariant()
    _migrate_seed_email_account()
    _migrate_assign_ownerless_email_accounts()
    _migrate_add_calendar_metadata()
    _migrate_add_calendar_is_utc()
    _migrate_add_calendar_origin()
    _migrate_add_calendar_account_id()
    _migrate_add_caldav_sync_columns()
    _migrate_add_calendar_recurrence_exdates()
    _migrate_add_calendar_tzid()
    _migrate_add_note_gallery_id()
    _migrate_add_contact_usage_table()
    _migrate_add_note_deleted_at()
    _migrate_add_calendar_reminder_link()
    _migrate_calendar_reminder_notes()
    _migrate_chat_messages_fts()
    _migrate_notes_fts()
    _migrate_encrypt_email_passwords()
    _migrate_encrypt_signatures()
    _migrate_encrypt_endpoint_keys()
    _migrate_backfill_task_folders()


def _migrate_backfill_task_folders():
    """Backfill folder='Tasks' on pre-existing task/research sessions.

    Sessions created by the task scheduler (LLM tasks, action tasks, research
    runs) now set folder='Tasks' at creation time.  This migration tags any
    older sessions that predate that assignment.  Idempotent — only touches
    rows where folder is NULL or empty and the title matches known prefixes.
    """
    with engine.begin() as conn:
        columns = _migration_columns(conn, "sessions")
        if not {"folder", "name"}.issubset(columns):
            return
        res = conn.execute(text(
            "UPDATE sessions SET folder = 'Tasks' "
            "WHERE (folder IS NULL OR folder = '') "
            "AND (name LIKE '[Task] %' OR name LIKE '[Research] %')"
        ))
        if res.rowcount:
            logging.getLogger(__name__).info(
                f"Backfilled folder='Tasks' on {res.rowcount} task/research sessions")


def _migrate_chat_messages_fts():
    """Create and backfill the session transcript FTS index for SQLite."""
    if not DATABASE_URL.startswith("sqlite"):
        return

    db_path = DATABASE_URL.replace("sqlite:///", "")
    if db_path == ":memory:":
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        fts_content_expr_new = (
            "CASE WHEN instr(COALESCE(new.content, ''), ';base64,') > 0 "
            "OR instr(COALESCE(new.content, ''), 'data:image/') > 0 "
            "OR instr(COALESCE(new.content, ''), 'data:audio/') > 0 "
            "THEN '[inline media omitted from search index]' "
            "ELSE COALESCE(new.content, '') END"
        )
        fts_content_expr_cm = (
            "CASE WHEN instr(COALESCE(cm.content, ''), ';base64,') > 0 "
            "OR instr(COALESCE(cm.content, ''), 'data:image/') > 0 "
            "OR instr(COALESCE(cm.content, ''), 'data:audio/') > 0 "
            "THEN '[inline media omitted from search index]' "
            "ELSE COALESCE(cm.content, '') END"
        )
        try:
            conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._odysseus_fts5_probe USING fts5(content)")
            conn.execute("DROP TABLE IF EXISTS temp._odysseus_fts5_probe")
        except Exception as e:
            logging.getLogger(__name__).warning(f"chat_messages FTS migration skipped; FTS5 unavailable: {e}")
            return

        conn.executescript(
            f"""
            CREATE VIRTUAL TABLE IF NOT EXISTS chat_messages_fts USING fts5(
                content,
                message_id UNINDEXED,
                session_id UNINDEXED,
                role UNINDEXED
            );

            DROP TRIGGER IF EXISTS chat_messages_fts_ai;
            DROP TRIGGER IF EXISTS chat_messages_fts_ad;
            DROP TRIGGER IF EXISTS chat_messages_fts_au;

            CREATE TRIGGER IF NOT EXISTS chat_messages_fts_ai
            AFTER INSERT ON chat_messages BEGIN
                INSERT INTO chat_messages_fts(content, message_id, session_id, role)
                VALUES ({fts_content_expr_new}, new.id, new.session_id, new.role);
            END;

            CREATE TRIGGER IF NOT EXISTS chat_messages_fts_ad
            AFTER DELETE ON chat_messages BEGIN
                DELETE FROM chat_messages_fts WHERE message_id = old.id;
            END;

            CREATE TRIGGER IF NOT EXISTS chat_messages_fts_au
            AFTER UPDATE ON chat_messages BEGIN
                DELETE FROM chat_messages_fts WHERE message_id = old.id;
                INSERT INTO chat_messages_fts(content, message_id, session_id, role)
                VALUES ({fts_content_expr_new}, new.id, new.session_id, new.role);
            END;
            """
        )
        # message_id is deliberately UNINDEXED in the FTS table.  A correlated
        # NOT EXISTS against it therefore becomes quadratic once the transcript
        # grows large, even when there is nothing left to backfill.  Build a
        # temporary indexed set only when the row counts show that reconciliation
        # is needed.  Normal inserts/updates/deletes stay synchronized by the
        # triggers above.
        chat_count = conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
        fts_count = conn.execute("SELECT COUNT(*) FROM chat_messages_fts").fetchone()[0]
        if chat_count != fts_count:
            conn.execute(
                "CREATE TEMP TABLE IF NOT EXISTS _odysseus_fts_message_ids "
                "(message_id TEXT PRIMARY KEY) WITHOUT ROWID"
            )
            conn.execute("DELETE FROM temp._odysseus_fts_message_ids")
            conn.execute(
                "INSERT OR IGNORE INTO temp._odysseus_fts_message_ids(message_id) "
                "SELECT message_id FROM chat_messages_fts"
            )
            conn.execute(
                f"""
                INSERT INTO chat_messages_fts(content, message_id, session_id, role)
                SELECT {fts_content_expr_cm}, cm.id, cm.session_id, cm.role
                FROM chat_messages cm
                LEFT JOIN temp._odysseus_fts_message_ids known ON known.message_id = cm.id
                WHERE known.message_id IS NULL
                """
            )
        _scrub_legacy_chat_message_fts_media(conn)
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"chat_messages FTS migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_note_deleted_at():
    """Add notes.deleted_at, the Trash marker (core/note_trash.py)."""
    try:
        with engine.begin() as conn:
            if _migration_add_columns(conn, "notes", {"deleted_at": "TIMESTAMP"}):
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_notes_deleted_at ON notes (deleted_at)"))
    except Exception as e:
        logging.getLogger(__name__).warning(f"notes deleted_at migration failed: {e}")


def _migrate_calendar_reminder_notes():
    """Move calendar reminders off notes, onto their events.

    Calendar reminders used to be note rows (`source=calendar`, `calendar`
    tag) the calendar wrote for each event; the shared reminder service now
    reminds from the event's own `reminder_minutes`. For each such note:

    * untouched (its generated title, one task line and nothing else, never
      edited, never shared): its offset becomes the event's reminder when the
      event has none, and the note is removed with its versions and
      completion rounds;
    * edited by hand, or its event cannot be found: kept as an ordinary note
      (`source` becomes `note`, the event link is dropped), still reminding
      on its own due date.

    Runs at each start and finds nothing once done; nothing writes such
    notes any more.
    """
    log = logging.getLogger(__name__)
    db = SessionLocal()
    try:
        from core.note_tags import label_has_tag
        from core.notes_markdown import has_non_task_text, parse_task_lines
        notes = (db.query(Note)
                 .filter(Note.source == "calendar", label_has_tag(Note.label, "calendar"))
                 .all())
        if not notes:
            return
        moved = kept = 0
        for note in notes:
            title = (note.title or "").strip()
            summary = None
            for prefix in ("Calendar reminder: ", "Reminder: "):
                if title.startswith(prefix):
                    summary = title[len(prefix):].strip()
                    break
            event = None
            if note.event_uid:
                event = db.get(CalendarEvent, note.event_uid)
            if event is None and summary:
                q = (db.query(CalendarEvent).join(CalendarCal, CalendarEvent.calendar_id == CalendarCal.id)
                     .filter(CalendarEvent.summary == summary))
                q = q.filter(CalendarCal.owner == note.owner) if note.owner else q.filter(CalendarCal.owner.is_(None))
                found = q.limit(2).all()
                event = found[0] if len(found) == 1 else None
            content = note.content or ""
            edited = (
                summary is None
                or len(parse_task_lines(content)) != 1
                or has_non_task_text(content)
                or db.query(NoteVersion.id).filter(NoteVersion.note_id == note.id).first() is not None
                or db.query(NoteShare.id).filter(NoteShare.note_id == note.id).first() is not None
            )
            minutes = None
            if event is not None and note.due_date:
                try:
                    text_due = note.due_date.strip()
                    if text_due.endswith("Z"):
                        text_due = text_due[:-1] + "+00:00"
                    due = datetime.fromisoformat(text_due)
                    if due.tzinfo is not None:
                        due = due.astimezone(timezone.utc).replace(tzinfo=None)
                    start = event.dtstart
                    span = round((start - due).total_seconds() / 60)
                    minutes = span if 0 <= span <= 7 * 24 * 60 else None
                except (TypeError, ValueError):
                    minutes = None
            if edited or event is None or (minutes is None and event.reminder_minutes is None):
                note.source = "note"
                note.event_uid = None
                kept += 1
                continue
            if event.reminder_minutes is None:
                event.reminder_minutes = minutes
            db.query(NoteShare).filter(NoteShare.note_id == note.id).delete(synchronize_session=False)
            db.query(NoteVersion).filter(NoteVersion.note_id == note.id).delete(synchronize_session=False)
            db.query(NoteCompletion).filter(NoteCompletion.note_id == note.id).delete(synchronize_session=False)
            db.delete(note)
            moved += 1
        db.commit()
        log.info("calendar reminders: %d moved onto their events, %d kept as notes", moved, kept)
    except Exception as e:
        db.rollback()
        log.warning(f"calendar reminder note migration failed: {e}")
    finally:
        db.close()


def _migrate_add_calendar_reminder_link():
    """Add notes.event_uid (a reminder note's event) and
    calendar_events.reminder_minutes, and fill the new column from each
    event's stored VALARM so a write-back before the next pull does not read
    a missing value as a cleared reminder."""
    try:
        with engine.begin() as conn:
            if _migration_add_columns(conn, "notes", {"event_uid": "TEXT"}):
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_notes_event_uid ON notes (event_uid)"))
            if not _migration_add_columns(conn, "calendar_events", {"reminder_minutes": "INTEGER"}):
                return
            from src.calendar_alarms import raw_reminder_minutes
            rows = conn.execute(text(
                "SELECT uid, ical_raw FROM calendar_events WHERE ical_raw IS NOT NULL AND ical_raw != ''"
            )).fetchall()
            for uid, raw in rows:
                minutes = raw_reminder_minutes(raw, uid)
                if minutes is not None:
                    conn.execute(
                        text("UPDATE calendar_events SET reminder_minutes = :m WHERE uid = :u"),
                        {"m": minutes, "u": uid},
                    )
    except Exception as e:
        logging.getLogger(__name__).warning(f"calendar reminder link migration failed: {e}")


def _migrate_notes_fts():
    """Create and backfill the notes full-text index for SQLite (core/note_search.py)."""
    if not DATABASE_URL.startswith("sqlite"):
        return
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if db_path == ":memory:" or not os.path.exists(db_path):
        return
    conn = None
    try:
        from core.note_search import install_notes_fts
        conn = sqlite3.connect(db_path)
        if install_notes_fts(conn):
            conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"notes FTS migration failed: {e}")
    finally:
        if conn is not None:
            conn.close()


def _scrub_legacy_chat_message_fts_media(conn) -> None:
    """Replace already-indexed inline media rows with searchable text only."""
    try:
        from src.attachment_refs import search_index_text
    except Exception as e:
        logging.getLogger(__name__).warning(f"chat_messages FTS media scrub skipped: {e}")
        return

    try:
        rows = conn.execute(
            """
            SELECT id, session_id, role, content
            FROM chat_messages
            WHERE instr(COALESCE(content, ''), ';base64,') > 0
               OR instr(COALESCE(content, ''), 'data:image/') > 0
               OR instr(COALESCE(content, ''), 'data:audio/') > 0
            """
        ).fetchall()
        for message_id, session_id, role, content in rows:
            conn.execute("DELETE FROM chat_messages_fts WHERE message_id = ?", (message_id,))
            conn.execute(
                """
                INSERT INTO chat_messages_fts(content, message_id, session_id, role)
                VALUES (?, ?, ?, ?)
                """,
                (search_index_text(content), message_id, session_id, role),
            )
    except Exception as e:
        logging.getLogger(__name__).warning(f"chat_messages FTS media scrub failed: {e}")


def _migrate_add_email_smtp_security():
    """Add explicit SMTP security mode for Proton Bridge/custom local SMTP."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(email_accounts)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "smtp_security" not in columns:
            conn.execute("ALTER TABLE email_accounts ADD COLUMN smtp_security TEXT DEFAULT 'ssl'")
            conn.execute(
                "UPDATE email_accounts SET smtp_security = CASE "
                "WHEN COALESCE(smtp_port, 465) = 587 THEN 'starttls' "
                "WHEN COALESCE(smtp_port, 465) = 465 THEN 'ssl' "
                "ELSE 'ssl' END "
                "WHERE smtp_security IS NULL OR smtp_security = ''"
            )
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added smtp_security column to email_accounts")
    except Exception as e:
        logging.getLogger(__name__).warning(f"smtp_security migration skipped: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


# String columns that hold secret_storage ciphertext without an Encrypted*
# column type. EncryptedText / EncryptedJSON columns are found from the models.
_PLAIN_TYPED_ENCRYPTED_COLUMNS = (
    ("sessions", "headers_quarantine"),
    ("email_accounts", "imap_password"),
    ("email_accounts", "smtp_password"),
    ("email_accounts", "oauth_access_token"),
    ("email_accounts", "oauth_refresh_token"),
)


def _encrypted_columns() -> list[tuple[str, str]]:
    """Every (table, column) whose values may carry the `enc:` prefix."""
    columns = set(_PLAIN_TYPED_ENCRYPTED_COLUMNS)
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if isinstance(column.type, (EncryptedText, EncryptedJSON)):
                columns.add((table.name, column.name))
    return sorted(columns)


def _app_key_file_paths() -> dict[str, Path]:
    """Persistent JSON stores whose selected fields use the application key."""
    from src.constants import (
        COOKBOOK_STATE_FILE,
        EMBEDDING_ENDPOINT_FILE,
        INTEGRATIONS_FILE,
        VAULT_FILE,
    )

    return {
        "vault": Path(VAULT_FILE),
        "settings": Path(SETTINGS_FILE),
        "integrations": Path(INTEGRATIONS_FILE),
        "embedding": Path(EMBEDDING_ENDPOINT_FILE),
        "cookbook": Path(COOKBOOK_STATE_FILE),
        "prefs": Path(USER_PREFS_FILE),
    }


def _file_app_key_values(store: str, data) -> list[tuple[str, object]]:
    """Inspect known credential locations, including malformed reserved subtrees."""
    from core.optional_json import inspect_store_credentials

    values, problems = inspect_store_credentials(store, data)
    if problems:
        logger.warning(
            "Retained unexpected credential-store shapes at %s; repair the original configuration offline.",
            ", ".join(sorted(problems)),
        )
    return values





def _iter_file_app_key_ciphertexts(file_paths=None):
    from src.secret_storage import SecretStorageError, is_encrypted

    paths = _app_key_file_paths() if file_paths is None else file_paths
    for store, raw_path in paths.items():
        path = Path(raw_path)
        try:
            from core.optional_json import read_optional_json

            data = read_optional_json(path, list if store == "integrations" else dict, warn_empty=True)
            candidates = _file_app_key_values(store, data)
        except Exception as exc:
            # Unknown or inaccessible state is not equivalent to a missing
            # optional file. Do not follow symlinks or replace it with defaults.
            raise SecretStorageError(
                f"Cannot inspect encrypted store {store} at {path} ({type(exc).__name__}). "
                "Keep the original file and app key; repair permissions or restore "
                "a verified regular JSON file from backup before restarting."
            ) from None
        for context, value in candidates:
            if isinstance(value, str) and is_encrypted(value):
                yield context, value


def _preflight_app_key_for_encrypted_rows(target_engine=None, *, file_paths=None) -> bytes | None:
    """Verify the key against persistent app-key ciphertext before writes.

    Must run before any migration that encrypts: secret_storage.encrypt()
    creates a new key when none exists, after which a missing key looks like a
    wrong key and every value encrypted during that boot is lost once the
    original key is restored. A present key must also decrypt stored
    ciphertext, so migrations never write under an unintended replacement key.

    Startup is refused when Fernet-shaped ciphertext exists and the key is
    missing, or when none of it decrypts with the present key. Values that
    only carry the `enc:` marker are not ciphertext under any key. Mixed
    failures do not establish which key belongs to unreadable values; retain
    them and report their locations. Return evidence of the exact key that
    authenticated at least one stored token, not proof it decrypts every value.
    """
    from src import secret_storage
    from src.secret_storage import (
        SecretDecryptionError,
        SecretStorageError,
        decrypt_strict,
        is_encrypted,
        is_fernet_shaped,
    )

    eff_engine = target_engine if target_engine is not None else engine
    plain_pattern = secret_storage._PREFIX + "%"
    json_pattern = '"' + secret_storage._PREFIX + '%"'
    verified = 0
    undecryptable: dict[str, int] = {}
    first_failure: SecretDecryptionError | None = None
    not_ciphertext: dict[str, int] = {}

    def verify(value: str, context: str) -> None:
        nonlocal verified, first_failure
        if not is_fernet_shaped(value):
            not_ciphertext[context] = not_ciphertext.get(context, 0) + 1
            return
        if not secret_storage.key_exists():
            raise SecretStorageError(
                f"Encrypted values exist in {context}, but the encryption key is missing at "
                f"{secret_storage._KEY_PATH}. Refusing to generate a new mismatched key; "
                "restore the original key file."
            )
        try:
            decrypt_strict(value, context=context)
        except SecretDecryptionError as exc:
            undecryptable[context] = undecryptable.get(context, 0) + 1
            if first_failure is None:
                first_failure = exc
            return
        verified += 1

    with eff_engine.connect() as conn:
        inspector = inspect(conn)
        for table, column in _encrypted_columns():
            if not inspector.has_table(table):
                continue
            if column not in {c["name"] for c in inspector.get_columns(table)}:
                continue
            if (table, column) == ("sessions", "headers_quarantine"):
                from core.session_header_migration import _check_quarantine

                for sid, raw in conn.execute(text(
                    "SELECT id, headers_quarantine FROM sessions WHERE headers_quarantine IS NOT NULL"
                ).execution_options(yield_per=_MIGRATION_YIELD_PER)):
                    if _check_quarantine(raw, sid):
                        verified += 1
                continue
            if (table, column) == ("sessions", "headers"):
                from core.session_header_migration import iter_session_header_ciphertexts

                for _, value in iter_session_header_ciphertexts(conn):
                    verify(value, f"{table}.{column}")
                continue
            # The second pattern covers a legacy PostgreSQL JSON/JSONB scalar,
            # whose text representation wraps the ciphertext in JSON quotes.
            rows = conn.execute(
                text(
                    f'SELECT CAST("{column}" AS TEXT) FROM "{table}" '
                    f'WHERE CAST("{column}" AS TEXT) LIKE :plain '
                    f'OR CAST("{column}" AS TEXT) LIKE :json'
                ).execution_options(yield_per=_MIGRATION_YIELD_PER),
                {"plain": plain_pattern, "json": json_pattern},
            )
            for (raw_value,) in rows:
                value = raw_value
                if isinstance(raw_value, str) and not is_encrypted(raw_value):
                    try:
                        decoded = json.loads(raw_value)
                    except (TypeError, ValueError):
                        decoded = None
                    if isinstance(decoded, str):
                        value = decoded
                if isinstance(value, str) and is_encrypted(value):
                    verify(value, f"{table}.{column}")

    for context, value in _iter_file_app_key_ciphertexts(file_paths):
        verify(value, context)

    if first_failure is not None and not verified:
        raise first_failure
    if undecryptable:
        logger.warning(
            "Left %d encrypted value(s) that do not decrypt with the active key unchanged: %s",
            sum(undecryptable.values()),
            ", ".join(f"{name} ({count})" for name, count in sorted(undecryptable.items())),
        )
    if not_ciphertext:
        logger.warning(
            "Left %d stored value(s) that carry the encryption marker but are not ciphertext unchanged: %s",
            sum(not_ciphertext.values()),
            ", ".join(f"{name} ({count})" for name, count in sorted(not_ciphertext.items())),
        )
    return secret_storage.existing_key_digest() if verified else None


def _migrate_encrypt_session_headers(
    target_engine=None, *, batch_size: int = _MIGRATION_BATCH_SIZE, verified_key_digest: bytes | None = None
):
    """Encrypt any plaintext session headers in `sessions.headers`.

    Idempotent, dialect-aware (SQLite and PostgreSQL), and resumable in bounded
    batches. Refuses missing or unverified keys; preserves mixed unreadable
    headers in an encrypted same-row quarantine instead of discarding them.
    """
    from core.session_header_migration import migrate_encrypt_session_headers
    eff_engine = target_engine if target_engine is not None else engine
    return migrate_encrypt_session_headers(
        eff_engine, batch_size=batch_size, verified_key_digest=verified_key_digest
    )


def _migrate_encrypt_endpoint_keys():
    """Encrypt any plaintext provider API keys in model_endpoints. Idempotent;
    raw SQL so the EncryptedText decorator isn't applied twice."""
    try:
        from src.secret_storage import encrypt, is_encrypted
    except Exception as e:
        logger.warning(f"secret_storage import failed; skipping endpoint-key migration: {e}")
        return
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT id, api_key FROM model_endpoints")).fetchall()
            migrated = 0
            for rid, key in rows:
                if key and not is_encrypted(key):
                    conn.execute(text("UPDATE model_endpoints SET api_key = :k WHERE id = :id"),
                                 {"k": encrypt(key), "id": rid})
                    migrated += 1
            if migrated:
                conn.commit()
                logger.info(f"Encrypted plaintext API key on {migrated} endpoint row(s)")
    except Exception as e:
        logger.warning(f"Endpoint-key encryption migration skipped: {e}")


def _migrate_encrypt_signatures():
    """Encrypt any plaintext signature images still in the signatures table.
    Idempotent — rows already prefixed with `enc:` are skipped. Uses raw SQL
    so the EncryptedText type decorator isn't applied twice."""
    try:
        from src.secret_storage import encrypt, is_encrypted
    except Exception as e:
        logger.warning(f"secret_storage import failed; skipping signature migration: {e}")
        return
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT id, data_png, svg FROM signatures"
            )).fetchall()
            migrated = 0
            for rid, data_png, svg in rows:
                updates = {}
                if data_png and not is_encrypted(data_png):
                    updates["data_png"] = encrypt(data_png)
                if svg and not is_encrypted(svg):
                    updates["svg"] = encrypt(svg)
                if updates:
                    sets = ", ".join(f"{k} = :{k}" for k in updates)
                    conn.execute(text(f"UPDATE signatures SET {sets} WHERE id = :id"), {**updates, "id": rid})
                    migrated += 1
            if migrated:
                conn.commit()
                logger.info(f"Encrypted plaintext signature(s) on {migrated} row(s)")
    except Exception as e:
        logger.warning(f"Signature encryption migration skipped: {e}")


def _migrate_encrypt_email_passwords():
    """Encrypt any plaintext IMAP/SMTP passwords still in the email_accounts
    table. Idempotent — rows already prefixed with `enc:` are skipped.
    Safe to run on every startup."""
    try:
        from src.secret_storage import encrypt, is_encrypted
    except Exception as e:
        logger.warning(f"secret_storage import failed; skipping password migration: {e}")
        return
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT id, imap_password, smtp_password FROM email_accounts"
            )).fetchall()
            migrated = 0
            for row in rows:
                rid, imap_pw, smtp_pw = row
                updates = {}
                if imap_pw and not is_encrypted(imap_pw):
                    updates["imap_password"] = encrypt(imap_pw)
                if smtp_pw and not is_encrypted(smtp_pw):
                    updates["smtp_password"] = encrypt(smtp_pw)
                if updates:
                    sets = ", ".join(f"{k} = :{k}" for k in updates)
                    params = {**updates, "id": rid}
                    conn.execute(text(f"UPDATE email_accounts SET {sets} WHERE id = :id"), params)
                    migrated += 1
            if migrated:
                conn.commit()
                logger.info(f"Encrypted plaintext passwords on {migrated} email account row(s)")
    except Exception as e:
        logger.warning(f"Password migration failed (will retry next start): {e}")


def _migrate_add_calendar_is_utc():
    """Add is_utc column to calendar_events so imported events can preserve
    their original UTC timestamps (Z-suffix on the wire) without touching
    legacy naive-local rows."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(calendar_events)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "is_utc" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN is_utc BOOLEAN DEFAULT 0 NOT NULL")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'is_utc' column to calendar_events")
    except Exception as e:
        logging.getLogger(__name__).warning(f"is_utc migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_calendar_origin():
    """Add `origin` to calendar_events so the CalDAV sync can tell server-pulled
    rows (prunable when they vanish upstream) from locally-created ones (agent /
    email triage / failed write-back), which must never be pruned. Idempotent."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(calendar_events)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "origin" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN origin TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_calendar_events_origin ON calendar_events(origin)")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'origin' column to calendar_events")
    except Exception as e:
        logging.getLogger(__name__).warning(f"calendar_events.origin migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_calendar_account_id():
    """Add `account_id` to calendars so each CalDAV-backed calendar knows which
    credential set (from caldav_accounts in user prefs) owns it. Idempotent."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(calendars)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "account_id" not in columns:
            conn.execute("ALTER TABLE calendars ADD COLUMN account_id TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_calendars_account_id ON calendars(account_id)")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'account_id' column to calendars")
    except Exception as e:
        logging.getLogger(__name__).warning(f"calendars.account_id migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_caldav_sync_columns():
    """Add remote CalDAV metadata used for bidirectional sync."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    try:
        conn = sqlite3.connect(db_path)
        ev_columns = [row[1] for row in conn.execute("PRAGMA table_info(calendar_events)").fetchall()]
        if ev_columns and "remote_href" not in ev_columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN remote_href TEXT")
        if ev_columns and "remote_etag" not in ev_columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN remote_etag TEXT")
        if ev_columns and "caldav_sync_pending" not in ev_columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN caldav_sync_pending TEXT")
        if ev_columns and "ical_raw" not in ev_columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN ical_raw TEXT")

        cal_columns = [row[1] for row in conn.execute("PRAGMA table_info(calendars)").fetchall()]
        if cal_columns and "caldav_base_url" not in cal_columns:
            conn.execute("ALTER TABLE calendars ADD COLUMN caldav_base_url TEXT")
        conn.commit()
        conn.close()
    except Exception as e:
        logging.getLogger(__name__).warning(f"CalDAV sync metadata migration failed: {e}")


def _migrate_add_calendar_metadata():
    """Add importance/event_type/last_pinged columns to calendar_events table."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(calendar_events)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "importance" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN importance TEXT DEFAULT 'normal'")
        if columns and "event_type" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN event_type TEXT")
        if columns and "last_pinged" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN last_pinged DATETIME")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"calendar_events migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_calendar_recurrence_exdates():
    """Add skipped recurrence occurrences for deleting one instance of a series."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(calendar_events)").fetchall()]
        if columns and "recurrence_exdates" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN recurrence_exdates TEXT DEFAULT ''")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"calendar_events recurrence_exdates migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_calendar_tzid():
    """Store the source TZID so imported recurring events expand in their own zone."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(calendar_events)").fetchall()]
        if columns and "tzid" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN tzid TEXT")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"calendar_events tzid migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_contact_usage_table():
    """Collected recipients for compose autocomplete (``ContactUsage``).

    ``create_all`` makes the table on every start; this keeps the unique
    (owner, address) index in place on a database where the table was made
    without it, so the send-path upsert stays one row per address.
    """
    try:
        ContactUsage.__table__.create(bind=engine, checkfirst=True)
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_contact_usage_owner_address "
                "ON contact_usage (owner, address)"
            ))
    except Exception as e:
        logging.getLogger(__name__).warning(f"contact_usage migration failed: {e}")


def _migrate_add_note_gallery_id():
    """Keep a drawn note linked to one Gallery image across edits."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(notes)").fetchall()]
        if columns and "gallery_id" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN gallery_id VARCHAR")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_notes_gallery_id ON notes(gallery_id)")
            conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"notes gallery_id migration failed: {e}")
    finally:
        if conn is not None:
            conn.close()


def get_db():
    """
    Dependency to get a database session.
    Used in FastAPI routes to inject database sessions.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

from contextlib import contextmanager
from typing import Generator

@contextmanager
def get_db_session() -> Generator:
    """Context manager for database sessions"""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

def bulk_insert_messages(session_id: str, messages: list):
    """Efficiently insert multiple messages"""
    with get_db_session() as db:
        db.bulk_insert_mappings(
            ChatMessage,
            [
                {
                    'session_id': session_id,
                    'role': msg['role'],
                    'content': msg['content'],
                    'timestamp': utcnow_naive()
                }
                for msg in messages
            ]
        )

def cleanup_old_sessions(days: int = _DEFAULT_SESSION_CLEANUP_DAYS):
    """Remove sessions older than specified days"""
    from datetime import timedelta
    
    with get_db_session() as db:
        cutoff_date = utcnow_naive() - timedelta(days=days)
        
        deleted_count = db.query(Session).filter(
            Session.archived == True,
            Session.last_accessed < cutoff_date,
            Session.is_important == False
        ).delete()
        
        return deleted_count

def get_session_stats():
    """Get database statistics"""
    with get_db_session() as db:
        stats = {
            'total_sessions': db.query(Session).count(),
            'active_sessions': db.query(Session).filter(Session.archived == False).count(),
            'archived_sessions': db.query(Session).filter(Session.archived == True).count(),
            'total_messages': db.query(ChatMessage).count(),
            'total_memories': db.query(MemoryItem).filter(MemoryItem.replaced_at.is_(None)).count()
        }
        return stats

def get_detailed_stats():
    """Get comprehensive database statistics including file size"""
    stats = get_session_stats()  # Use existing function
    
    # Add database file size
    db_size_mb = 0.0
    if "sqlite" in DATABASE_URL:
        db_path = DATABASE_URL.replace("sqlite:///", "")
        if not os.path.isabs(db_path):
            db_path = os.path.abspath(db_path)
        
        if os.path.exists(db_path):
            db_size = os.path.getsize(db_path)
            db_size_mb = round(db_size / (1024 * 1024), 2)
    
    stats['database_size_mb'] = db_size_mb
    return stats

def update_session_last_accessed(session_id: str):
    """Update the last_accessed timestamp for a session"""
    with get_db_session() as db:
        db_session = db.query(Session).filter(Session.id == session_id).first()
        if db_session:
            db_session.last_accessed = utcnow_naive()
            db.commit()
            return True
    return False

def get_session_mode(session_id: str):
    """Return a session's persisted `mode`, or None if unset/unknown.

    Best-effort: never raises (returns None on any DB error) so callers on hot
    request paths needn't guard it. Routed through get_db_session() so the
    connection is always returned to the pool."""
    try:
        with get_db_session() as db:
            return db.query(Session.mode).filter(Session.id == session_id).scalar()
    except Exception:
        logger.warning("Failed to read mode for session %s", session_id)
        return None

def set_session_mode(session_id: str, mode: str) -> bool:
    """Persist a session's `mode`. Best-effort: never raises, returns success.

    Routed through get_db_session() so a failure mid-write (e.g. a SQLite
    'database is locked' under concurrent streams) still returns the connection
    to the pool instead of leaking it — repeated leaks would exhaust it."""
    try:
        with get_db_session() as db:
            db.query(Session).filter(Session.id == session_id).update({"mode": mode})
        return True
    except Exception:
        logger.warning("Failed to persist mode %r for session %s", mode, session_id)
        return False

def get_session_by_id(session_id: str):
    """Get a session by ID"""
    with get_db_session() as db:
        return db.query(Session).filter(Session.id == session_id).first()

def get_upcoming_events(owner, horizon_days: int = _UPCOMING_EVENTS_HORIZON_DAYS, limit: int = _UPCOMING_EVENTS_LIMIT):
    """Upcoming, non-cancelled events as {uid, title, start} dicts, soonest first.

    owner=None means NO owner scoping (single-user / legacy). Multi-user callers
    MUST pass the owning username — otherwise they read every tenant's events.
    The autonomous email->calendar pass relies on this to avoid disclosing (and
    acting on) other users' calendars."""
    from datetime import timedelta
    now = utcnow_naive()
    with get_db_session() as db:
        q = db.query(CalendarEvent).join(CalendarCal).filter(
            CalendarEvent.dtstart >= now,
            CalendarEvent.dtstart <= now + timedelta(days=horizon_days),
            CalendarEvent.status != "cancelled",
        )
        if owner is not None:
            q = q.filter(CalendarCal.owner == owner)
        return [
            {
                "uid": e.uid,
                "title": e.summary or "",
                "start": e.dtstart.isoformat() if e.dtstart else "",
            }
            for e in q.order_by(CalendarEvent.dtstart).limit(limit).all()
        ]

def archive_session(session_id: str):
    """Archive a session"""
    with get_db_session() as db:
        session = db.query(Session).filter(Session.id == session_id).first()
        if session:
            session.archived = True
            db.commit()
            return True
    return False

def _move_background_tool_jobs(conn):
    """Move research started from a chat into the job tables.

    Every old row becomes a finished job, so the chat keeps its card and an
    answer that was waiting is still delivered. The old table is then dropped,
    because two records of one job could disagree.
    """
    if "background_tool_jobs" not in inspect(conn).get_table_names():
        return
    chats = {row[0] for row in conn.execute(text("SELECT id FROM sessions"))}
    rows = conn.execute(text(
        "SELECT id, session_id, owner, tool, query, rounds, status, payload, summary, "
        "message_id, created_at FROM background_tool_jobs"
    )).mappings().all()
    for row in rows:
        try:
            payload = json.loads(row["payload"] or "{}")
        except ValueError:
            payload = {}
        status, error = row["status"], None
        if status == "running":
            # It lived in the memory of the process that is gone.
            error = "Research was interrupted by a server restart."
        elif payload.get("error"):
            error = str(payload.get("report") or "Research failed.")
        phase = "interrupted" if status == "running" else "failed" if error else (
            "cancelled" if status == "discarded" else "succeeded")
        created = row["created_at"] or utcnow_naive()
        if isinstance(created, str):
            created = datetime.fromisoformat(created)
        objective = row["query"] or "(not recorded)"
        job_input = {"objective": objective, "options": {"max_rounds": row["rounds"]}}
        task_id = f"task-{row['id']}"
        stamps = {"created_at": created, "updated_at": created}
        conn.execute(ExecutionTask.__table__.insert().values(
            id=task_id, owner=row["owner"], kind=row["tool"], subject=row["id"],
            objective=objective, **stamps))
        conn.execute(ExecutionJob.__table__.insert().values(
            id=row["id"], task_id=task_id, owner=row["owner"], kind=row["tool"], kind_version=1,
            subject=row["id"], caller={"kind": "agent", "permissions": []}, caller_kind="agent",
            input=job_input, input_hash="", phase=phase, claim_number=0, recoveries=0, event_number=0,
            result={"data": {"source_count": len(payload.get("sources") or [])}, "unavailable": []},
            error={"code": "unavailable", "message": error, "area": None, "detail": None} if error else None,
            chat_id=row["session_id"] if row["session_id"] in chats else None, delivery="summary",
            delivery_status="ready" if status == "running" else status,
            delivery_text=row["summary"], message_id=row["message_id"], finished_at=created, **stamps))
    conn.execute(text("DROP TABLE background_tool_jobs"))


# Record migrations in a versioned ledger (schema_migrations), refuse to open
# a database written by a newer build, back up before pending migrations and
# stop startup on a failed one. Must run after every _migrate_* is defined.
from core.migrations import install_ledger as _install_migration_ledger, register_migration  # noqa: E402

register_migration("2026_12_24_background_tool_jobs_to_execution_jobs")(_move_background_tool_jobs)
from core.memory_move import move_memories  # noqa: E402

register_migration("2026_12_25_memories_from_memory_json")(move_memories)
_install_migration_ledger(globals())

# Initialize the database by creating all tables


init_db()
