"""Database layer: the engine, sessions and the ORM table definitions (SQLAlchemy 2.0 style).

The ORM classes end in "Row" to keep them apart from store.py's User / Note dataclasses,
which are what the rest of the app works with.
"""

import os
import uuid
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    DateTime,
    Engine,
    ForeignKey,
    Identity,
    Index,
    MetaData,
    SmallInteger,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    sessionmaker,
)

# The text-search language: it decides stemming ("running" -> "run") and which filler words are
# dropped. The stored vector (notes.search_vec) and every search query MUST use the same one, or
# words silently stop matching. Changing it needs a migration that rebuilds search_vec.
SEARCH_CONFIG = "english"


def database_url() -> str:
    """DATABASE_URL from the environment. Missing → RuntimeError, never a built-in default.

    A default URL would put a password in the code, and a deployment that forgot the setting
    would quietly use it instead of failing (SECURITY_FINDINGS.md O3). README shows the
    local value to set.
    """
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Set it in the environment.")
    return url


POOL_SIZE = 20


def make_engine(url: str | None = None, *, echo: bool | None = None) -> Engine:
    """Create an engine (it owns a connection pool). SQL_ECHO=1 logs every SQL statement."""
    if echo is None:
        echo = os.environ.get("SQL_ECHO") == "1"
    # pool_size: connections kept open for reuse. The default (5) was too small for 20 users:
    # the extra ones were opened and thrown away, 17% of the time under load (docs/performance.md).
    # connect_timeout: a database that does not answer must fail a request, not hang it
    return create_engine(
        url or database_url(),
        echo=echo,
        pool_size=POOL_SIZE,
        connect_args={"connect_timeout": 5},
        # Database errors are logged. Without this they quote the values, such as the text of a note.
        hide_parameters=True,
    )


def make_session_factory(engine: Engine) -> sessionmaker:  # type: ignore[type-arg]
    # expire_on_commit=False: objects stay readable after commit (we convert them to dataclasses anyway)
    return sessionmaker(bind=engine, expire_on_commit=False)


# Predictable constraint names, so Alembic migrations and error messages name them clearly.
NAMING_CONVENTION = {
    "ix": "%(table_name)s_%(column_0_N_name)s_idx",
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
    "ck": "%(table_name)s_%(constraint_name)s",
    "fk": "%(table_name)s_%(column_0_name)s_fkey",
    "pk": "%(table_name)s_pkey",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    # TEXT and TIMESTAMPTZ for every str / datetime column. ClassVar: shared by the class, not per instance.
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        str: Text,
        datetime: DateTime(timezone=True),
    }


class UserRow(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("username ~ '^[a-z0-9_]{3,20}$'", name="username_format"),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        # a password needs an email (login is by email). An email WITHOUT a password is a
        # Google-only account (phase 6); neither is a user from before accounts existed.
        CheckConstraint(
            "password_hash IS NULL OR email IS NOT NULL", name="password_needs_email"
        ),
        CheckConstraint("role IN ('user', 'admin')", name="role_values"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(unique=True)  # stored lowercase (schemas.py)
    email: Mapped[str | None] = mapped_column(unique=True)  # stored lowercase
    password_hash: Mapped[str | None]  # Argon2id string; the password is never stored
    role: Mapped[str] = mapped_column(server_default="user")
    created_at: Mapped[datetime]


class TagRow(Base):
    __tablename__ = "tags"
    __table_args__ = (
        # the contract: tags are stored lowercase, 1-30 characters
        CheckConstraint(
            "name = lower(name) AND length(name) BETWEEN 1 AND 30", name="name_format"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)


class NoteTagRow(Base):
    """Junction table: one row = "this note has this tag", at this position in its list."""

    __tablename__ = "note_tags"
    __table_args__ = (
        # the PK starts with note_id; this index serves "notes with tag X"
        Index(None, "tag_id"),
        # one tag per position in a note's list
        UniqueConstraint("note_id", "position"),
        CheckConstraint("position >= 0", name="position_non_negative"),
    )

    note_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notes.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tags.id", ondelete="RESTRICT"), primary_key=True
    )
    position: Mapped[int] = mapped_column(SmallInteger)  # keeps the client's tag order

    tag: Mapped[TagRow] = relationship()


class NoteRow(Base):
    __tablename__ = "notes"
    __table_args__ = (
        CheckConstraint("length(title) BETWEEN 1 AND 75", name="title_length"),
        CheckConstraint("length(body) <= 300", name="body_length"),
        CheckConstraint("version >= 1", name="version_positive"),
        # full-text search: GIN maps each word to the notes containing it (see search_vec below)
        Index("notes_search_vec_idx", "search_vec", postgresql_using="gin"),
        # the default sort, newest first (Postgres scans this index backwards)
        Index("notes_created_at_id_idx", "created_at", "id"),
        # the author filter: Postgres doesn't index foreign keys by itself
        Index(None, "author_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    author_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    title: Mapped[str]
    body: Mapped[str] = mapped_column(server_default="")
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    # Optimistic concurrency: bumped on every real change, exposed as the ETag. An edit must
    # send the version it read (If-Match), so a stale edit is refused instead of overwriting.
    version: Mapped[int] = mapped_column(server_default="1")
    # The searchable form of the note, kept up to date BY POSTGRES (a generated column): a title
    # match weighs more (A) than a body match (B). deferred: not loaded with the note, because
    # nobody reads it in Python, and it is big. Never set it from code: it is computed.
    search_vec: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            f"setweight(to_tsvector('{SEARCH_CONFIG}', title), 'A') || "
            f"setweight(to_tsvector('{SEARCH_CONFIG}', body), 'B')",
            persisted=True,
        ),
        deferred=True,
    )

    # Default loading is LAZY: touching note.author or note.tag_links runs a query
    # at that moment. That's what makes N+1 possible (see store_pg.list).
    author: Mapped[UserRow] = relationship()
    tag_links: Mapped[list[NoteTagRow]] = relationship(
        order_by=NoteTagRow.position,
        cascade="all, delete-orphan",  # removing a link from the list deletes its row
        passive_deletes=True,  # let ON DELETE CASCADE in the database remove links
    )


class NoteShareRow(Base):
    """One row = "this note is shared with this user, as viewer or editor".

    The owner is NOT stored here: ownership is notes.author_id.
    """

    __tablename__ = "note_shares"
    __table_args__ = (
        CheckConstraint("role IN ('viewer', 'editor')", name="role_values"),
        # the PK starts with note_id; this index serves "notes shared with user X" (the list)
        Index(None, "user_id"),
    )

    note_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notes.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str]

    user: Mapped[UserRow] = relationship()


class RefreshTokenRow(Base):
    """One refresh token. Only its SHA-256 hash is stored, never the token itself.

    A FAMILY is every token descended from one login (one device): rotation keeps the
    family_id, and revoking a family logs that one device out.
    """

    __tablename__ = "refresh_tokens"
    __table_args__ = (
        Index(None, "user_id"),  # "log out everywhere"
        Index(None, "family_id"),  # "revoke this family"
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    family_id: Mapped[uuid.UUID]
    token_hash: Mapped[str] = mapped_column(unique=True)  # hex SHA-256
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]  # set when it was exchanged for a new one
    # the token issued in exchange (the grace window needs to find it)
    replaced_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("refresh_tokens.id", ondelete="SET NULL")
    )
    revoked_at: Mapped[datetime | None]


class PasswordResetTokenRow(Base):
    """One password-reset token. Like refresh tokens, only its SHA-256 hash is stored."""

    __tablename__ = "password_reset_tokens"
    __table_args__ = (
        Index(None, "user_id"),
    )  # "cancel this user's other reset tokens"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    token_hash: Mapped[str] = mapped_column(unique=True)  # hex SHA-256
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]  # set once: the token is single-use (D6)


class SocialIdentityRow(Base):
    """One external login linked to one user: "Google's user <subject> is our user <user_id>".

    Users are matched by (provider, subject), NEVER by email: an email address can change
    owners, but Google's `sub` for an account never changes (threat model row 11).
    """

    __tablename__ = "social_identities"
    __table_args__ = (
        CheckConstraint("provider IN ('google')", name="provider_values"),
        Index(None, "user_id"),
    )

    provider: Mapped[str] = mapped_column(primary_key=True)
    subject: Mapped[str] = mapped_column(primary_key=True)  # the ID token's `sub`
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    created_at: Mapped[datetime]


class AuditLogRow(Base):
    """One row = one real change to a note: who, what kind, which fields, when.

    Records WHICH fields changed, never their values: the note's text must not be copied into a
    log that lives for months and outlives the note. No foreign keys on purpose: the log must
    survive the deletion of the note and of the user.

    The table is PARTITIONED BY RANGE on created_at (one child table per month, created by
    notes_api.audit_log, not by the models). A primary key on a partitioned table must contain
    the partition key, hence (id, created_at).
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        CheckConstraint(
            "action IN ('create', 'update', 'delete')", name="action_values"
        ),
        # "the history of this note", newest last; also prunes by month through created_at
        Index("audit_log_note_id_created_at_idx", "note_id", "created_at"),
        {"postgresql_partition_by": "RANGE (created_at)"},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(primary_key=True)
    actor_id: Mapped[uuid.UUID | None]  # who did it (NULL = unknown, e.g. a script)
    note_id: Mapped[uuid.UUID]
    action: Mapped[str]
    fields: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")


def include_in_migrations(
    obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
) -> bool:
    """Alembic's include_object filter: ignore the monthly partitions (audit_log_2026_12, ...).

    They exist in the database but are created by notes_api.audit_log, not by migrations or models,
    so without this Alembic would see them as unknown tables that the models "forgot".
    """
    return not (
        type_ == "table"
        and reflected
        and name is not None
        and name.startswith("audit_log_")
    )


class JobRow(Base):
    """One background job (see jobs.py). Workers claim rows with FOR UPDATE SKIP LOCKED.

    idempotency_key is UNIQUE: enqueueing the same key twice keeps the first job only.
    A job is "due" when it is queued and run_after has passed, or when it is still running
    but its lease (locked_at + lease length) has run out, meaning its worker died.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'done', 'dead')", name="status_values"
        ),
        # serves the claim query: "the due jobs, earliest first"
        Index(None, "status", "run_after"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    kind: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    idempotency_key: Mapped[str] = mapped_column(unique=True)
    status: Mapped[str] = mapped_column(default="queued")
    attempts: Mapped[int] = mapped_column(default=0)
    max_attempts: Mapped[int]
    run_after: Mapped[datetime]
    locked_at: Mapped[
        datetime | None
    ]  # when the current attempt started (the lease start)
    last_error: Mapped[str | None]
    created_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]


class NoteAiRow(Base):
    """What a model suggested for a note. Kept apart from the note: it never changes the user's own
    tags, and saving it does not raise notes.version (which would refuse an edit in progress)."""

    __tablename__ = "note_ai"

    note_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notes.id", ondelete="CASCADE"), primary_key=True
    )
    # Which title and body this was made from (tagging.text_hash). No match = out of date.
    text_hash: Mapped[str]
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text))
    summary: Mapped[str]
    language: Mapped[str]
    model: Mapped[str]
    prompt_version: Mapped[str]
    created_at: Mapped[datetime]


class ExportRow(Base):
    """One request to export all of a user's notes as a zip of Markdown files.

    There is deliberately NO status column. "Done" is finished_at being set; every other state
    (queued, running, failed) is read from the export's job (jobs.idempotency_key =
    'export:<id>'), which already tracks it. Two copies of the same fact would sooner or later
    disagree.
    """

    __tablename__ = "exports"
    __table_args__ = (Index(None, "user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    created_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]  # set when the zip file is complete
