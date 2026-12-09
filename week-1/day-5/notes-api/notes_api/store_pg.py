"""PostgreSQL-backed stores with the SAME interface as store.py's in-memory UserStore / NoteStore.

Routes only see these methods, so swapping storage needed (almost) no route changes:
that is Day 4's dependency injection paying off.

Each write method COMMITS its own transaction, so a 2xx response means the data is saved.
Values passed in are assumed to be validated already (schemas.py).
"""

import builtins
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from notes_api.db import (
    NoteRow,
    NoteShareRow,
    NoteTagRow,
    PasswordResetTokenRow,
    RefreshTokenRow,
    SocialIdentityRow,
    TagRow,
    UserRow,
)
from notes_api.store import (
    Clock,
    Credentials,
    EmailTakenError,
    IdentityTakenError,
    IdFactory,
    Note,
    PasswordResetToken,
    Provider,
    RefreshToken,
    Share,
    ShareRole,
    User,
    UsernameTakenError,
    utc_now,
)

USERNAME_UNIQUE = "users_username_key"  # the constraint names from the migrations
EMAIL_UNIQUE = "users_email_key"
IDENTITY_PK = "social_identities_pkey"

# EAGER LOADING: say up front which related rows we'll read, so SQLAlchemy fetches them in
# batches instead of one query per note (lazy loading = the N+1 problem).
# - joinedload(author): many-to-one, so a JOIN in the main query adds no extra rows.
# - selectinload(tag_links): one extra query "WHERE note_id IN (all ids on this page)";
#   a JOIN here would repeat each note once per tag and break LIMIT.
# - .joinedload(tag): each link's tag JOINed into that same extra query.
EAGER = (
    joinedload(NoteRow.author),
    selectinload(NoteRow.tag_links).joinedload(NoteTagRow.tag),
)


class PgUserStore:
    def __init__(
        self, session: Session, clock: Clock = utc_now, new_id: IdFactory = uuid.uuid7
    ) -> None:
        self._session = session
        self._clock = clock
        self._new_id = new_id

    def create(
        self,
        username: str,
        *,
        email: str | None = None,
        password_hash: str | None = None,
    ) -> User:
        row = self._new_row(username, email, password_hash)
        self._save_new_user(row, username, email)
        return _user(row)

    def _new_row(
        self, username: str, email: str | None, password_hash: str | None
    ) -> UserRow:
        return UserRow(
            id=self._new_id(),
            username=username.lower(),
            email=None if email is None else email.lower(),
            password_hash=password_hash,
            # set here, not left to the server default, so the row has it without a re-read
            role="user",
            created_at=self._clock(),
        )

    def _save_new_user(
        self,
        row: UserRow,
        username: str,
        email: str | None,
        identity: SocialIdentityRow | None = None,
    ) -> None:
        """Insert the user (and its identity) in ONE transaction, or nothing at all."""
        self._session.add(row)
        try:
            if identity is not None:
                # The users INSERT must reach the database first: the identity row's
                # foreign key points at it. Without a relationship() between the two
                # classes SQLAlchemy doesn't know that order, so we flush by hand.
                self._session.flush()
                self._session.add(identity)
            # No lock and no "check first": the UNIQUE constraint decides, atomically,
            # even with many app servers. A duplicate makes the INSERT fail with SQLSTATE 23505.
            self._session.commit()
        except IntegrityError as e:
            self._session.rollback()  # everything added since the last commit is undone
            # psycopg puts the violated constraint's name in e.orig.diag
            diag = getattr(e.orig, "diag", None)
            name = None if diag is None else diag.constraint_name
            if name == USERNAME_UNIQUE:
                raise UsernameTakenError(username) from None
            if name == EMAIL_UNIQUE:
                raise EmailTakenError(email) from None
            if name == IDENTITY_PK:
                raise IdentityTakenError(username) from None
            raise  # any other integrity error is a real bug: don't hide it

    def get(self, user_id: uuid.UUID) -> User | None:
        row = self._session.get(UserRow, user_id)
        return None if row is None else _user(row)

    def get_by_username(self, username: str) -> User | None:
        row = self._session.scalar(
            select(UserRow).where(UserRow.username == username.lower())
        )
        return None if row is None else _user(row)

    def get_credentials(self, email: str) -> Credentials | None:
        row = self._session.scalar(
            select(UserRow).where(UserRow.email == email.lower())
        )
        if row is None or row.password_hash is None:
            return None
        return Credentials(_user(row), row.password_hash)

    def set_password_hash(self, user_id: uuid.UUID, password_hash: str) -> None:
        """No commit here: the password reset commits everything at once."""
        result = self._session.execute(
            update(UserRow)
            .where(UserRow.id == user_id)
            .values(password_hash=password_hash)
        )
        if result.rowcount == 0:  # type: ignore[attr-defined]
            raise KeyError(user_id)

    def get_by_identity(self, provider: Provider, subject: str) -> User | None:
        row = self._session.scalar(
            select(UserRow)
            .join(SocialIdentityRow, SocialIdentityRow.user_id == UserRow.id)
            .where(
                SocialIdentityRow.provider == provider,
                SocialIdentityRow.subject == subject,
            )
        )
        return None if row is None else _user(row)

    def create_with_identity(
        self, username: str, *, email: str, provider: Provider, subject: str
    ) -> User:
        row = self._new_row(username, email, password_hash=None)
        identity = SocialIdentityRow(
            provider=provider,
            subject=subject,
            user_id=row.id,
            created_at=row.created_at,
        )
        self._save_new_user(row, username, email, identity)
        return _user(row)


class PgPasswordResetStore:
    """Reset tokens. Writes are NOT committed here (see PasswordResetRepo)."""

    def __init__(self, session: Session, new_id: IdFactory = uuid.uuid7) -> None:
        self._session = session
        self._new_id = new_id

    def add(
        self,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> PasswordResetToken:
        row = PasswordResetTokenRow(
            id=self._new_id(),
            user_id=user_id,
            token_hash=token_hash,
            created_at=created_at,
            expires_at=expires_at,
        )
        self._session.add(row)
        self._session.flush()
        return _reset_token(row)

    def find_for_update(self, token_hash: str) -> PasswordResetToken | None:
        row = self._session.scalar(
            select(PasswordResetTokenRow)
            .where(PasswordResetTokenRow.token_hash == token_hash)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return None if row is None else _reset_token(row)

    def use_all_for_user(self, user_id: uuid.UUID, *, at: datetime) -> None:
        self._session.execute(
            update(PasswordResetTokenRow)
            .where(
                PasswordResetTokenRow.user_id == user_id,
                PasswordResetTokenRow.used_at.is_(None),
            )
            .values(used_at=at)
        )

    def commit(self) -> None:
        self._session.commit()


class PgRefreshTokenStore:
    """Refresh tokens. Writes are NOT committed here: the caller calls commit() once,
    so a rotation (mark old used + add new) is all-or-nothing."""

    def __init__(self, session: Session, new_id: IdFactory = uuid.uuid7) -> None:
        self._session = session
        self._new_id = new_id

    def add(
        self,
        *,
        user_id: uuid.UUID,
        family_id: uuid.UUID,
        token_hash: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> RefreshToken:
        row = RefreshTokenRow(
            id=self._new_id(),
            user_id=user_id,
            family_id=family_id,
            token_hash=token_hash,
            created_at=created_at,
            expires_at=expires_at,
        )
        self._session.add(row)
        self._session.flush()  # send the INSERT now (still uncommitted) so row.id is usable
        return _refresh_token(row)

    def find_for_update(self, token_hash: str) -> RefreshToken | None:
        # FOR UPDATE: a second refresh with the same token waits here until the first commits,
        # then sees used_at already set, instead of both rotating the same token.
        row = self._session.scalar(
            select(RefreshTokenRow)
            .where(RefreshTokenRow.token_hash == token_hash)
            .with_for_update()
            # re-read the row even if this session already holds a copy, so a value
            # changed by another request while we waited for the lock isn't missed
            .execution_options(populate_existing=True)
        )
        return None if row is None else _refresh_token(row)

    def get(self, token_id: uuid.UUID) -> RefreshToken | None:
        row = self._session.get(RefreshTokenRow, token_id)
        return None if row is None else _refresh_token(row)

    def mark_used(
        self, token_id: uuid.UUID, *, used_at: datetime, replaced_by: uuid.UUID
    ) -> None:
        self._session.execute(
            update(RefreshTokenRow)
            .where(RefreshTokenRow.id == token_id)
            .values(used_at=used_at, replaced_by=replaced_by)
        )

    def revoke(self, token_id: uuid.UUID, *, at: datetime) -> None:
        self._revoke_where(RefreshTokenRow.id == token_id, at)

    def revoke_family(self, family_id: uuid.UUID, *, at: datetime) -> None:
        self._revoke_where(RefreshTokenRow.family_id == family_id, at)

    def revoke_user(self, user_id: uuid.UUID, *, at: datetime) -> None:
        self._revoke_where(RefreshTokenRow.user_id == user_id, at)

    def commit(self) -> None:
        self._session.commit()

    def _revoke_where(self, condition: ColumnElement[bool], at: datetime) -> None:
        # only tokens not already revoked, so the FIRST revocation time is kept
        self._session.execute(
            update(RefreshTokenRow)
            .where(condition, RefreshTokenRow.revoked_at.is_(None))
            .values(revoked_at=at)
        )


class PgNoteStore:
    def __init__(
        self, session: Session, clock: Clock = utc_now, new_id: IdFactory = uuid.uuid7
    ) -> None:
        self._session = session
        self._clock = clock
        self._new_id = new_id

    # ---------- writes ----------

    def create(
        self, *, author: str, title: str, body: str, tags: Iterable[str]
    ) -> Note:
        author_id = self._session.scalar(
            select(UserRow.id).where(UserRow.username == author)
        )
        if author_id is None:
            raise KeyError(f"unknown author {author!r}")
        now = self._clock()
        row = NoteRow(
            id=self._new_id(),
            author_id=author_id,
            title=title,
            body=body,
            created_at=now,
            updated_at=now,
        )
        self._session.add(row)
        row.tag_links = self._links_for(list(tags))
        self._session.commit()
        return _note(row)

    def get(self, note_id: uuid.UUID) -> Note | None:
        # Eager too: otherwise a note with 10 tags costs 1 + 1 + 1 + 10 queries.
        row = self._session.get(NoteRow, note_id, options=EAGER)
        return None if row is None else _note(row)

    def update(
        self,
        note_id: uuid.UUID,
        *,
        title: str | None = None,
        body: str | None = None,
        tags: Iterable[str] | None = None,
    ) -> Note:
        """Apply only the fields that were given (None = "not sent").

        updated_at changes only if at least one value actually changed.
        Raises KeyError if the note doesn't exist (e.g. deleted a moment ago by another request).
        """
        # FOR UPDATE locks the row until commit: a concurrent PATCH or DELETE waits instead of racing.
        row = self._session.scalar(
            select(NoteRow).where(NoteRow.id == note_id).with_for_update()
        )
        if row is None:
            raise KeyError(note_id)
        changed = False
        if title is not None and title != row.title:
            row.title, changed = title, True
        if body is not None and body != row.body:
            row.body, changed = body, True
        if tags is not None:
            new_tags = list(tags)
            if new_tags != _tag_names(row):
                # Bulk-delete the old links first. Letting the ORM swap the collection would
                # INSERT the new links before DELETING the old ones, and hit the
                # (note_id, tag_id) / (note_id, position) unique constraints.
                self._session.execute(
                    delete(NoteTagRow).where(NoteTagRow.note_id == note_id)
                )
                self._session.expire(row, ["tag_links"])
                row.tag_links = self._links_for(new_tags)
                changed = True
        if changed:
            row.updated_at = self._clock()
        self._session.commit()
        return _note(row)

    def delete(self, note_id: uuid.UUID) -> bool:
        """Remove the note (its tag links go with it: ON DELETE CASCADE). False if it didn't exist."""
        result = self._session.execute(delete(NoteRow).where(NoteRow.id == note_id))
        self._session.commit()
        deleted: int = result.rowcount  # type: ignore[attr-defined]  # DELETE results have a rowcount
        return deleted > 0

    # ---------- reads ----------

    def list(
        self,
        *,
        q: str | None = None,
        tags: Iterable[str] = (),
        author: str | None = None,
        visible_to: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[Note], int]:
        """Filter, sort and paginate in SQL. Returns (this page of notes, total number of matches).

        - visible_to: only notes this username wrote or that are shared with them
        - author: exact username, case-insensitive
        - q: substring of title OR body, case-insensitive (ILIKE, with %, _ and \\ escaped)
        - tags: notes with AT LEAST ONE of them, most matching tags first
        - then newest first (created_at, then id, both descending)
        """
        conditions: builtins.list[ColumnElement[bool]] = []
        if visible_to is not None:
            viewer_id = select(UserRow.id).where(UserRow.username == visible_to)
            conditions.append(
                or_(
                    NoteRow.author_id.in_(viewer_id),
                    NoteRow.id.in_(
                        select(NoteShareRow.note_id).where(
                            NoteShareRow.user_id.in_(viewer_id)
                        )
                    ),
                )
            )
        if author is not None:
            conditions.append(
                NoteRow.author_id.in_(
                    select(UserRow.id).where(UserRow.username == author.lower())
                )
            )
        if q is not None:
            pattern = f"%{_escape_like(q)}%"
            conditions.append(
                or_(
                    NoteRow.title.ilike(pattern, escape="\\"),
                    NoteRow.body.ilike(pattern, escape="\\"),
                )
            )

        page_stmt = select(NoteRow).where(*conditions)
        count_stmt = select(func.count()).select_from(NoteRow).where(*conditions)

        wanted = sorted({t.lower() for t in tags})
        if wanted:
            # One row per note that has at least one wanted tag, with how many it has.
            matches = (
                select(NoteTagRow.note_id, func.count().label("matches"))
                .join(TagRow, TagRow.id == NoteTagRow.tag_id)
                .where(TagRow.name.in_(wanted))
                .group_by(NoteTagRow.note_id)
                .subquery()
            )
            page_stmt = page_stmt.join(
                matches, matches.c.note_id == NoteRow.id
            ).order_by(matches.c.matches.desc())
            count_stmt = count_stmt.join(matches, matches.c.note_id == NoteRow.id)

        # EAGER: without it, this is N+1 (see tests/test_query_count.py)
        page_stmt = (
            page_stmt.options(*EAGER)
            .order_by(NoteRow.created_at.desc(), NoteRow.id.desc())
            .offset(offset)
            .limit(limit)
        )
        rows = self._session.scalars(page_stmt).all()
        total = self._session.scalar(count_stmt) or 0
        return [_note(r) for r in rows], total

    # ---------- shares ----------

    def share_role(self, note_id: uuid.UUID, username: str) -> ShareRole | None:
        role = self._session.scalar(
            select(NoteShareRow.role)
            .join(UserRow, UserRow.id == NoteShareRow.user_id)
            .where(NoteShareRow.note_id == note_id, UserRow.username == username)
        )
        return _share_role(role) if role is not None else None

    def put_share(self, note_id: uuid.UUID, username: str, role: ShareRole) -> None:
        """Raises KeyError if the user doesn't exist (callers check first)."""
        user_id = self._session.scalar(
            select(UserRow.id).where(UserRow.username == username)
        )
        if user_id is None:
            raise KeyError(f"unknown user {username!r}")
        # Upsert: sharing twice changes the role instead of failing on the primary key.
        self._session.execute(
            insert(NoteShareRow)
            .values(note_id=note_id, user_id=user_id, role=role)
            .on_conflict_do_update(
                index_elements=["note_id", "user_id"], set_={"role": role}
            )
        )
        self._session.commit()

    def delete_share(self, note_id: uuid.UUID, username: str) -> bool:
        result = self._session.execute(
            delete(NoteShareRow).where(
                NoteShareRow.note_id == note_id,
                NoteShareRow.user_id.in_(
                    select(UserRow.id).where(UserRow.username == username)
                ),
            )
        )
        self._session.commit()
        deleted: int = result.rowcount  # type: ignore[attr-defined]
        return deleted > 0

    def list_shares(self, note_id: uuid.UUID) -> builtins.list[Share]:
        rows = self._session.execute(
            select(UserRow.username, NoteShareRow.role)
            .join(UserRow, UserRow.id == NoteShareRow.user_id)
            .where(NoteShareRow.note_id == note_id)
            .order_by(UserRow.username)
        ).all()
        return [Share(username, _share_role(role)) for username, role in rows]

    # ---------- helpers ----------

    # builtins.list: inside this class, plain `list` now means the list() METHOD above.
    def _links_for(self, names: Sequence[str]) -> builtins.list[NoteTagRow]:
        """Link rows for these tag names, creating any tags that don't exist yet."""
        if not names:
            return []
        # Upsert: concurrent requests adding the same new tag can't fail on the UNIQUE(name) constraint.
        self._session.execute(
            insert(TagRow)
            .values([{"name": n} for n in names])
            .on_conflict_do_nothing(index_elements=["name"])
        )
        # Load whole TagRow objects (not just ids), so link.tag is already set and
        # reading the names back afterwards needs no extra query per tag.
        by_name = {
            t.name: t
            for t in self._session.scalars(select(TagRow).where(TagRow.name.in_(names)))
        }
        return [
            NoteTagRow(tag=by_name[name], position=i) for i, name in enumerate(names)
        ]


# ---------- converting rows to the app's dataclasses ----------


def _user(row: UserRow) -> User:
    return User(
        id=row.id, username=row.username, created_at=row.created_at, role=row.role
    )


def _reset_token(row: PasswordResetTokenRow) -> PasswordResetToken:
    return PasswordResetToken(
        id=row.id,
        user_id=row.user_id,
        created_at=row.created_at,
        expires_at=row.expires_at,
        used_at=row.used_at,
    )


def _refresh_token(row: RefreshTokenRow) -> RefreshToken:
    return RefreshToken(
        id=row.id,
        user_id=row.user_id,
        family_id=row.family_id,
        created_at=row.created_at,
        expires_at=row.expires_at,
        used_at=row.used_at,
        replaced_by=row.replaced_by,
        revoked_at=row.revoked_at,
    )


def _share_role(role: str) -> ShareRole:
    """The database's CHECK constraint allows only these two; anything else is a bug."""
    if role == "viewer":
        return "viewer"
    if role == "editor":
        return "editor"
    raise ValueError(f"unexpected share role {role!r}")


def _tag_names(row: NoteRow) -> list[str]:
    # touching row.tag_links (and link.tag) LOADS them if they aren't loaded yet
    return [link.tag.name for link in row.tag_links]


def _note(row: NoteRow) -> Note:
    return Note(
        id=row.id,
        author=row.author.username,  # touching row.author loads the user if needed
        title=row.title,
        body=row.body,
        tags=tuple(_tag_names(row)),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _escape_like(text: str) -> str:
    """Make %, _ and \\ in user input literal characters for LIKE (not wildcards)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
