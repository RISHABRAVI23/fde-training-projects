"""PostgreSQL-backed stores with the SAME interface as store.py's in-memory UserStore / NoteStore.

Routes only see these methods, so swapping storage needed (almost) no route changes:
that is Day 4's dependency injection paying off.

Each write method COMMITS its own transaction, so a 2xx response means the data is saved.
Values passed in are assumed to be validated already (schemas.py).
"""

import builtins
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import (
    ColumnClause,
    ColumnElement,
    Select,
    and_,
    delete,
    func,
    literal_column,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from notes_api import request_id
from notes_api.db import (
    SEARCH_CONFIG,
    AuditLogRow,
    ExportRow,
    JobRow,
    NoteAiRow,
    NoteRow,
    NoteShareRow,
    NoteTagRow,
    PasswordResetTokenRow,
    RefreshTokenRow,
    SocialIdentityRow,
    TagRow,
    UserRow,
)
from notes_api.exports import export_job_key
from notes_api.jobs import (
    DEAD,
    DEFAULT_LEASE,
    DEFAULT_MAX_ATTEMPTS,
    DONE,
    QUEUED,
    RUNNING,
    Job,
)
from notes_api.retry import run_with_retries
from notes_api.store import (
    Clock,
    Credentials,
    EmailTakenError,
    Export,
    IdentityTakenError,
    IdFactory,
    Note,
    NoteAi,
    PasswordResetToken,
    Provider,
    RefreshToken,
    Share,
    ShareRole,
    User,
    UsernameTakenError,
    VersionConflictError,
    utc_now,
)

USERNAME_UNIQUE = "users_username_key"  # the constraint names from the migrations
EMAIL_UNIQUE = "users_email_key"
IDENTITY_PK = "social_identities_pkey"

# The text-search language of every query: the SAME one notes.search_vec was built with.
# It is a constant from our own code (never user input), so writing it into the SQL is safe.
SEARCH_REGCONFIG: ColumnClause[Any] = literal_column(f"'{SEARCH_CONFIG}'::regconfig")
# Snippet options: matched words get « » around them. Plain characters, NOT HTML tags, so a
# note containing "<script>" can never turn into live markup just because it was searched.
HEADLINE_OPTIONS = "StartSel=«, StopSel=», MinWords=8, MaxWords=25"

# SQLSTATEs that mean "this transaction lost a collision with another one": 40P01 = deadlock
# detected, 40001 = serialization failure. The work is fine; running it again usually works.
COLLISION_SQLSTATES = frozenset({"40P01", "40001"})


def is_collision(error: Exception) -> bool:
    """Did Postgres abort this transaction only because it collided with another one?"""
    return (
        isinstance(error, DBAPIError)
        and getattr(error.orig, "sqlstate", None) in COLLISION_SQLSTATES
    )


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
        self,
        session: Session,
        clock: Clock = utc_now,
        new_id: IdFactory = uuid.uuid7,
        new_audit_id: IdFactory = uuid.uuid7,  # separate: audit rows must not use up note ids
        on_text_saved: Callable[[uuid.UUID, int], None] = lambda _id, _version: None,
    ) -> None:
        """on_text_saved(note_id, version) runs just BEFORE the commit of a new note or a changed
        title or body, so a job it enqueues is saved with the change or not at all. It is called
        here and not by the service, because update() may roll back and start over: a job queued
        before update() would be lost with the first attempt."""
        self._session = session
        self._clock = clock
        self._new_id = new_id
        self._new_audit_id = new_audit_id
        self._on_text_saved = on_text_saved

    # ---------- writes ----------

    def _audit(
        self,
        action: str,
        note_id: uuid.UUID,
        actor_id: uuid.UUID | None,
        fields: Iterable[str],
        at: datetime,
    ) -> None:
        """Add an audit row to the CURRENT transaction (the caller commits).

        Same session, same commit: the audit row and the change it describes are saved together
        or not at all. Which fields changed, never their values (see db.AuditLogRow).
        """
        self._session.add(
            AuditLogRow(
                id=self._new_audit_id(),
                created_at=at,
                actor_id=actor_id,
                note_id=note_id,
                action=action,
                fields=sorted(fields),
            )
        )

    def create(
        self,
        *,
        author: str,
        title: str,
        body: str,
        tags: Iterable[str],
        actor_id: uuid.UUID | None = None,
    ) -> Note:
        """actor_id: who is doing it (defaults to the author, who is the one creating the note)."""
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
            # set here, not left to the server default, so the row has it without a re-read
            version=1,
        )
        self._session.add(row)
        row.tag_links = self._links_for(list(tags))
        self._audit("create", row.id, actor_id or author_id, [], now)
        self._on_text_saved(row.id, row.version)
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
        expected_version: int,
        title: str | None = None,
        body: str | None = None,
        tags: Iterable[str] | None = None,
        actor_id: uuid.UUID | None = None,
    ) -> Note:
        """Apply only the fields that were given (None = "not sent").

        updated_at and version change only if at least one value actually changed, and only a
        real change is written to the audit log (actor_id = who did it).
        Raises KeyError if the note doesn't exist (e.g. deleted a moment ago by another request),
        VersionConflictError if the stored version is not expected_version, and
        RetriesExhaustedError if the database kept aborting us in collisions with other
        transactions (deadlock / serialization failure, retried up to 3 times).
        """
        # `tags` may be a generator, which can be read only once, and we may run twice.
        wanted_tags = None if tags is None else list(tags)
        return run_with_retries(
            lambda: self._update_once(
                note_id,
                expected_version=expected_version,
                title=title,
                body=body,
                tags=wanted_tags,
                actor_id=actor_id,
            ),
            is_retryable=is_collision,
            # the failed transaction is dead: roll it back, then start over from the read
            before_retry=self._session.rollback,
            what=f"update note {note_id}",
        )

    def _update_once(
        self,
        note_id: uuid.UUID,
        *,
        expected_version: int,
        title: str | None,
        body: str | None,
        tags: builtins.list[str] | None,
        actor_id: uuid.UUID | None,
    ) -> Note:
        """One attempt at update(): lock, check the version, write, audit, commit."""
        # FOR UPDATE locks the row until commit: a concurrent PATCH or DELETE waits instead of
        # racing. The lock only covers THIS request; what covers the gap between the client's
        # GET and its PATCH is the version check below.
        # populate_existing: always take the row's values from the database, even if this session
        # already loaded the note earlier (otherwise we could compare against a stale copy).
        row = self._session.scalar(
            select(NoteRow)
            .where(NoteRow.id == note_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise KeyError(note_id)
        if row.version != expected_version:
            current = row.version
            self._session.rollback()  # release the row lock now, not when the request ends
            raise VersionConflictError(note_id, expected_version, current)
        changed: builtins.list[str] = []  # the names of the fields that really changed
        if title is not None and title != row.title:
            row.title = title
            changed.append("title")
        if body is not None and body != row.body:
            row.body = body
            changed.append("body")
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
                changed.append("tags")
        if changed:
            now = self._clock()
            row.updated_at = now
            # Safe as plain Python arithmetic: we hold the row lock and just checked the value.
            row.version += 1
            self._audit("update", note_id, actor_id, changed, now)
            if "title" in changed or "body" in changed:
                self._on_text_saved(note_id, row.version)
        self._session.commit()
        return _note(row)

    def delete(self, note_id: uuid.UUID, *, actor_id: uuid.UUID | None = None) -> bool:
        """Remove the note (its tag links go with it: ON DELETE CASCADE). False if it didn't exist.

        Only a delete that really removed a note is written to the audit log (actor_id = who).
        """
        # Lock the row first, so a delete that lost a race to another delete sees "gone" (False)
        # instead of logging a second delete of the same note.
        row = self._session.scalar(
            select(NoteRow)
            .where(NoteRow.id == note_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is None:
            self._session.rollback()  # nothing to do: end the transaction
            return False
        self._session.delete(row)  # the tag links go with it (ON DELETE CASCADE)
        self._audit("delete", note_id, actor_id, [], self._clock())
        self._session.commit()
        return True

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
        - q: full-text search on title and body (websearch syntax: "milk -oat", "exact phrase").
          Matches WORDS after stemming, not fragments. Blank = no search. Every hit gets a
          `snippet` (matched words wrapped in « »).
        - tags: notes with AT LEAST ONE of them, most matching tags first
        - then, with q, best text match first (a title hit outweighs a body hit)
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
        search = None if q is None else q.strip()
        tsquery = None
        if search:  # blank = no search at all (a bare search box shows everything)
            # websearch_to_tsquery accepts what people type ("milk -oat", quotes for phrases) and
            # never raises a syntax error. q travels as a bound parameter: never part of the SQL.
            tsquery = func.websearch_to_tsquery(SEARCH_REGCONFIG, search)
            conditions.append(NoteRow.search_vec.bool_op("@@")(tsquery))

        # Any number of columns: they differ between the branches (note, or note + snippet)
        page_stmt: Select[*tuple[Any, ...]]
        if tsquery is None:
            page_stmt = select(NoteRow).where(*conditions)
        else:
            # ts_headline cuts an excerpt around the matches (title and body together)
            excerpt_of = func.concat_ws(
                ". ", NoteRow.title, func.nullif(NoteRow.body, "")
            )
            snippet = func.ts_headline(
                SEARCH_REGCONFIG, excerpt_of, tsquery, HEADLINE_OPTIONS
            ).label("snippet")
            page_stmt = select(NoteRow, snippet).where(*conditions)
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

        if tsquery is not None:
            # best match first (after tag matches): a title hit outweighs a body hit
            page_stmt = page_stmt.order_by(
                func.ts_rank(NoteRow.search_vec, tsquery).desc()
            )

        # EAGER: without it, this is N+1 (see tests/test_query_count.py)
        page_stmt = (
            page_stmt.options(*EAGER)
            .order_by(NoteRow.created_at.desc(), NoteRow.id.desc())
            .offset(offset)
            .limit(limit)
        )
        total = self._session.scalar(count_stmt) or 0
        if tsquery is None:
            return [_note(r) for r in self._session.scalars(page_stmt).all()], total
        hits = self._session.execute(page_stmt).all()  # (note row, snippet) pairs
        return [replace(_note(row), snippet=text) for row, text in hits], total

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
        # Inserted A to Z, whatever order the caller listed them in: two requests with the same
        # new tags in opposite order ([x, y] and [y, x]) could otherwise each lock one tag and
        # wait for the other (a deadlock). Same order everywhere = no cycle. The note's own tag
        # order (the `position` column) is untouched: that comes from `names` below.
        self._session.execute(
            insert(TagRow)
            .values([{"name": n} for n in sorted(set(names))])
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
        version=row.version,
    )


MAX_ERROR_CHARS = (
    1000  # an error message can be huge; the column is for a human to skim
)


class PgJobQueue:
    """The job queue, kept in the `jobs` table. Same promises as the JobQueue protocol:
    enqueue does NOT commit (the caller's commit saves the job with its cause); claim, complete
    and fail commit at once."""

    def __init__(
        self,
        session: Session,
        *,
        clock: Clock = utc_now,
        new_id: IdFactory = uuid.uuid7,
    ) -> None:
        self._session = session
        self._clock = clock
        self._new_id = new_id

    def enqueue(
        self,
        *,
        kind: str,
        payload: dict[str, Any],
        idempotency_key: str,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        run_after: datetime | None = None,
    ) -> bool:
        now = self._clock()
        # The request that caused this job leaves its id in the payload, so the worker's log lines
        # can carry it. (Not for scheduled jobs: no request, no id.)
        if request_id.current() != request_id.NO_REQUEST:
            payload = {"request_id": request_id.current(), **payload}
        # DO NOTHING on a repeated key: the second request for the same work adds no second job.
        # The statement runs inside the caller's open transaction; nothing is committed here.
        inserted = self._session.execute(
            insert(JobRow)
            .values(
                id=self._new_id(),
                kind=kind,
                payload=payload,
                idempotency_key=idempotency_key,
                status=QUEUED,
                attempts=0,
                max_attempts=max_attempts,
                run_after=run_after or now,
                created_at=now,
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
            .returning(JobRow.id)
        ).scalar_one_or_none()
        return inserted is not None

    def claim(self, *, lease: timedelta = DEFAULT_LEASE) -> Job | None:
        now = self._clock()
        due = or_(
            and_(JobRow.status == QUEUED, JobRow.run_after <= now),
            # still 'running' after its lease ran out: the worker that took it is presumed dead
            and_(JobRow.status == RUNNING, JobRow.locked_at <= now - lease),
        )
        # SKIP LOCKED: if another worker is claiming a row right now, pass over it and take the
        # next due one instead of waiting. Select-and-update is ONE statement, so no two workers
        # can end up with the same job.
        first_due = (
            select(JobRow.id)
            .where(due)
            .order_by(JobRow.run_after, JobRow.id)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        # RETURNING plain columns, not the whole JobRow: an entity could come back as a copy this
        # session loaded earlier, with the OLD attempts count (the identity map reuses it).
        claimed = self._session.execute(
            update(JobRow)
            .where(JobRow.id == first_due)
            .values(status=RUNNING, locked_at=now, attempts=JobRow.attempts + 1)
            .returning(
                JobRow.id,
                JobRow.kind,
                JobRow.payload,
                JobRow.idempotency_key,
                JobRow.attempts,
                JobRow.max_attempts,
            )
            .execution_options(synchronize_session=False)
        ).one_or_none()
        self._session.commit()
        if claimed is None:
            return None
        return Job(
            id=claimed.id,
            kind=claimed.kind,
            payload=claimed.payload,
            idempotency_key=claimed.idempotency_key,
            attempts=claimed.attempts,
            max_attempts=claimed.max_attempts,
        )

    def complete(self, job_id: uuid.UUID) -> None:
        self._session.execute(
            update(JobRow)
            .where(JobRow.id == job_id)
            .values(status=DONE, locked_at=None, finished_at=self._clock())
        )
        self._session.commit()

    def fail(
        self, job_id: uuid.UUID, error: str, *, retry_in: timedelta | None
    ) -> None:
        # A handler that failed in the middle of a database call may have left this session in a
        # broken, half-written state. Throw that away first, or recording the failure would fail too.
        self._session.rollback()
        now = self._clock()
        if retry_in is None:  # give up for good
            values: dict[str, Any] = {"status": DEAD, "finished_at": now}
        else:  # try again later
            values = {"status": QUEUED, "run_after": now + retry_in}
        self._session.execute(
            update(JobRow)
            .where(JobRow.id == job_id)
            .values(locked_at=None, last_error=error[:MAX_ERROR_CHARS], **values)
        )
        self._session.commit()


class PgNoteAiStore:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, note_id: uuid.UUID) -> NoteAi | None:
        row = self._session.get(NoteAiRow, note_id)
        if row is None:
            return None
        return NoteAi(row.text_hash, tuple(row.tags), row.summary, row.language)


class PgExportStore:
    """Export requests. start() does not commit (see ExportRepo); mark_finished and commit do."""

    def __init__(
        self,
        session: Session,
        *,
        clock: Clock = utc_now,
        new_id: IdFactory = uuid.uuid7,
    ) -> None:
        self._session = session
        self._clock = clock
        self._new_id = new_id

    def _export(self, row: ExportRow) -> Export:
        """The export with its status worked out from finished_at and the export's job."""
        job_status = self._session.scalar(
            select(JobRow.status).where(
                JobRow.idempotency_key == export_job_key(row.id)
            )
        )
        if row.finished_at is not None:
            status = "done"
        elif job_status == DEAD:
            status = "failed"
        elif job_status in (None, QUEUED):
            status = "queued"
        else:  # running, or done a moment before finished_at was saved
            status = "running"
        return Export(
            id=row.id,
            user_id=row.user_id,
            created_at=row.created_at,
            finished_at=row.finished_at,
            status=status,
        )

    def start(self, user_id: uuid.UUID) -> tuple[Export, bool]:
        # Lock the user's row until the caller commits. Without it, two clicks at the same
        # moment would both see "no active export" and each create one. The second request
        # waits here, then sees the first one's export.
        self._session.execute(
            select(UserRow.id).where(UserRow.id == user_id).with_for_update()
        )
        unfinished = self._session.scalars(
            select(ExportRow)
            .where(ExportRow.user_id == user_id, ExportRow.finished_at.is_(None))
            .order_by(ExportRow.created_at.desc())
        ).all()
        for row in unfinished:
            export = self._export(row)
            if export.status in ("queued", "running"):
                return (
                    export,
                    False,
                )  # (a failed one does not count: ask again to retry)
        row = ExportRow(id=self._new_id(), user_id=user_id, created_at=self._clock())
        self._session.add(row)
        self._session.flush()
        return self._export(row), True

    def get(self, export_id: uuid.UUID) -> Export | None:
        row = self._session.get(ExportRow, export_id)
        return self._export(row) if row is not None else None

    def mark_finished(self, export_id: uuid.UUID, *, at: datetime) -> None:
        self._session.execute(
            update(ExportRow).where(ExportRow.id == export_id).values(finished_at=at)
        )
        self._session.commit()

    def commit(self) -> None:
        self._session.commit()
