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
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    sessionmaker,
)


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


def make_engine(url: str | None = None, *, echo: bool | None = None) -> Engine:
    """Create an engine (it owns a connection pool). SQL_ECHO=1 logs every SQL statement."""
    if echo is None:
        echo = os.environ.get("SQL_ECHO") == "1"
    return create_engine(url or database_url(), echo=echo)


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
