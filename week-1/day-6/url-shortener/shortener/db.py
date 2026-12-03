"""Database layer: the engine, sessions and the ORM table definitions (SQLAlchemy 2.0 style).

The tables follow DESIGN.md section 3 exactly. The ORM classes end in "Row" to make clear
they are database rows, not the JSON the API sends.
"""

import os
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
    Text,
    create_engine,
    func,
    text,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    sessionmaker,
)

from shortener.config import database_url


def make_engine(url: str | None = None, *, echo: bool | None = None) -> Engine:
    """Create an engine (it owns a connection pool). SQL_ECHO=1 logs every SQL statement."""
    if echo is None:
        echo = os.environ.get("SQL_ECHO") == "1"
    return create_engine(url or database_url(), echo=echo)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


# Predictable constraint names, so migrations and IntegrityErrors name them clearly
# (repo.py checks for "links_code_key" to detect a code collision).
NAMING_CONVENTION = {
    "ix": "%(table_name)s_%(column_0_N_name)s_idx",
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
    "ck": "%(table_name)s_%(constraint_name)s",
    "fk": "%(table_name)s_%(column_0_name)s_fkey",
    "pk": "%(table_name)s_pkey",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    # TEXT and TIMESTAMPTZ for every str / datetime column.
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        str: Text,
        datetime: DateTime(timezone=True),
    }


class UserRow(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 100", name="name_length"),
        # Unique email, ignoring case, among ACTIVE users only:
        # an index on the expression lower(email), partial (WHERE deleted_at IS NULL),
        # so a soft-deleted user's email can be registered again.
        Index(
            "users_lower_email_key",
            text("lower(email)"),
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    email: Mapped[str]
    password_hash: Mapped[str]
    name: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    deleted_at: Mapped[datetime | None]


class SessionRow(Base):
    """One login. Only the SHA-256 of the token is stored, never the token itself."""

    __tablename__ = "sessions"

    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]


class LinkRow(Base):
    __tablename__ = "links"
    __table_args__ = (
        CheckConstraint("code ~ '^[A-Za-z0-9]{8}$'", name="code_format"),
        CheckConstraint("length(target_url) <= 2048", name="target_url_length"),
        CheckConstraint("length(title) BETWEEN 1 AND 100", name="title_length"),
        # "my links, newest first": filter by owner, already sorted, id as the tie-breaker.
        # It also covers the owner_id foreign key (Postgres doesn't index foreign keys by itself).
        Index(
            "links_owner_id_created_at_id_idx",
            "owner_id",
            text("created_at DESC"),
            text("id DESC"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    # unique=True creates the "links_code_key" constraint AND the index the redirect uses
    code: Mapped[str] = mapped_column(unique=True)
    target_url: Mapped[str]
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    title: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ClickRow(Base):
    """One row per redirect. Inserting new rows means clicks never wait for each other's locks."""

    __tablename__ = "clicks"
    __table_args__ = (
        # stats: WHERE link_id = .. AND clicked_at in a range. Also covers the link_id foreign key.
        Index(None, "link_id", "clicked_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    link_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("links.id"))
    clicked_at: Mapped[datetime] = mapped_column(server_default=func.now())
