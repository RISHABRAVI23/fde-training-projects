"""The app's data classes, the store Protocols, and the original in-memory stores. No FastAPI here.

The app now uses the Postgres stores (store_pg.py); the in-memory ones are kept as the
reference implementation (test_store.py still runs against them).

Values passed in are assumed to be already validated (that's schemas.py's job).
"""

import builtins
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Literal, Protocol

Clock = Callable[[], datetime]
IdFactory = Callable[[], uuid.UUID]
ShareRole = Literal["viewer", "editor"]
Provider = Literal["google"]  # external logins; the db CHECK lists the same values
SHARE_ROLES: tuple[ShareRole, ...] = ("viewer", "editor")


def utc_now() -> datetime:
    """The current UTC time, truncated to whole seconds (the contract's timestamp format)."""
    return datetime.now(UTC).replace(microsecond=0)


@dataclass(frozen=True)
class User:
    id: uuid.UUID  # internal; appears only in the user's own access token
    username: str
    created_at: datetime
    role: str = "user"  # "user" or "admin"


@dataclass(frozen=True)
class Credentials:
    """What login needs. Kept apart from User so the hash never travels with it into routes."""

    user: User
    password_hash: str


@dataclass(frozen=True)
class Note:
    id: uuid.UUID
    author: str  # the author's username (never their secret id)
    title: str
    body: str
    tags: tuple[str, ...]  # a tuple, so a stored Note can't be changed from outside
    created_at: datetime
    updated_at: datetime
    version: int = (
        1  # starts at 1, +1 on every real change; the API sends it as the ETag
    )
    # Only on search hits (list with q): an excerpt with the matched words wrapped in « ».
    # PLAIN TEXT, not HTML. compare=False: a hit still equals the same note fetched normally.
    snippet: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class NoteAi:
    """What a model suggested for a note, and which text it read (tagging.text_hash)."""

    text_hash: str
    tags: tuple[str, ...]
    summary: str
    language: str


@dataclass(frozen=True)
class Share:
    """A note shared with one user (the owner is never listed: ownership is Note.author)."""

    username: str
    role: ShareRole


class UsernameTakenError(Exception):
    """A user with this username (compared case-insensitively) already exists."""


class EmailTakenError(Exception):
    """An account with this email (compared case-insensitively) already exists."""


class IdentityTakenError(Exception):
    """This external login (provider, subject) is already linked to a user."""


class VersionConflictError(Exception):
    """An edit was based on an older version of the note than the one stored (a lost update
    avoided): somebody else changed the note after the caller read it."""

    def __init__(self, note_id: uuid.UUID, expected: int, current: int) -> None:
        super().__init__(f"note {note_id}: expected version {expected}, is {current}")
        self.note_id = note_id
        self.expected = expected
        self.current = current


@dataclass(frozen=True)
class RefreshToken:
    """A stored refresh token (its hash lives only in the database, never here)."""

    id: uuid.UUID
    user_id: uuid.UUID
    family_id: uuid.UUID
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None
    replaced_by: uuid.UUID | None
    revoked_at: datetime | None


@dataclass(frozen=True)
class PasswordResetToken:
    """A stored reset token (its hash lives only in the database, never here)."""

    id: uuid.UUID
    user_id: uuid.UUID
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None


@dataclass(frozen=True)
class Export:
    """A request to export a user's notes. `status` is worked out, not stored: queued, running,
    done or failed (see db.ExportRow)."""

    id: uuid.UUID
    user_id: uuid.UUID
    created_at: datetime
    finished_at: datetime | None
    status: str


# ---------- the store "shapes" the routes depend on ----------
# Both the in-memory stores below and the Postgres stores (store_pg.py) match these,
# so routes can use either. A type checker (mypy) checks the match: nothing inherits from them.


class RefreshTokenRepo(Protocol):
    """Unlike the other stores, these methods do NOT commit: a rotation is several writes
    that must succeed or fail together, so the caller calls commit() once at the end."""

    def add(
        self,
        *,
        user_id: uuid.UUID,
        family_id: uuid.UUID,
        token_hash: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> RefreshToken: ...
    def find_for_update(self, token_hash: str) -> RefreshToken | None:
        """Find by hash and LOCK the row until commit, so two concurrent refreshes queue up."""
        ...

    def get(self, token_id: uuid.UUID) -> RefreshToken | None: ...
    def mark_used(
        self, token_id: uuid.UUID, *, used_at: datetime, replaced_by: uuid.UUID
    ) -> None: ...
    def revoke(self, token_id: uuid.UUID, *, at: datetime) -> None: ...
    def revoke_family(self, family_id: uuid.UUID, *, at: datetime) -> None: ...
    def revoke_user(self, user_id: uuid.UUID, *, at: datetime) -> None: ...
    def commit(self) -> None: ...


class PasswordResetRepo(Protocol):
    """Like RefreshTokenRepo, these methods do NOT commit: a reset changes the password,
    the reset tokens and the refresh tokens together, so the caller commits once at the end."""

    def add(
        self,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> PasswordResetToken: ...
    def find_for_update(self, token_hash: str) -> PasswordResetToken | None:
        """Find by hash and LOCK the row until commit, so the same token can't be used twice
        by two requests at once."""
        ...

    def use_all_for_user(self, user_id: uuid.UUID, *, at: datetime) -> None:
        """Mark every still-unused token of the user as used (the one just used included)."""
        ...

    def commit(self) -> None: ...


class UserRepo(Protocol):
    def create(
        self,
        username: str,
        *,
        email: str | None = None,
        password_hash: str | None = None,
    ) -> User: ...
    def get(self, user_id: uuid.UUID) -> User | None: ...
    def get_by_username(self, username: str) -> User | None: ...
    def get_credentials(self, email: str) -> Credentials | None: ...
    def set_password_hash(self, user_id: uuid.UUID, password_hash: str) -> None:
        """Does NOT commit (it's part of a password reset; see PasswordResetRepo)."""
        ...

    # ---------- external logins (sign in with Google) ----------
    def get_by_identity(self, provider: Provider, subject: str) -> User | None:
        """The user linked to this external login. Matched on the exact subject only."""
        ...

    def create_with_identity(
        self, username: str, *, email: str, provider: Provider, subject: str
    ) -> User:
        """A new user with NO password, linked to the external login, saved in one go.

        Raises UsernameTakenError, EmailTakenError (the email belongs to another account:
        it is never linked automatically) or IdentityTakenError (a race: someone else just
        created it). On any of these, nothing is saved.
        """
        ...


class NoteRepo(Protocol):
    # actor_id (create, update, delete): who is doing it, for the audit log. Only the Postgres
    # repo keeps an audit log; the in-memory one accepts the argument and ignores it.
    def create(
        self,
        *,
        author: str,
        title: str,
        body: str,
        tags: Iterable[str],
        actor_id: uuid.UUID | None = None,
    ) -> Note: ...
    def get(self, note_id: uuid.UUID) -> Note | None: ...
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
        """Raises KeyError if the note doesn't exist, VersionConflictError if its version is
        not `expected_version` (checked FIRST, even when nothing else would change)."""
        ...

    def delete(
        self, note_id: uuid.UUID, *, actor_id: uuid.UUID | None = None
    ) -> bool: ...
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
        """visible_to=username: only notes that user wrote or that are shared with them."""
        ...

    # ---------- shares (the caller has already checked the user exists) ----------
    def share_role(self, note_id: uuid.UUID, username: str) -> ShareRole | None: ...
    def put_share(self, note_id: uuid.UUID, username: str, role: ShareRole) -> None:
        """Share the note with the user, or change the role of an existing share."""
        ...

    def delete_share(self, note_id: uuid.UUID, username: str) -> bool:
        """Remove the share; False if there wasn't one."""
        ...

    def list_shares(self, note_id: uuid.UUID) -> builtins.list[Share]:
        """The note's shares, by username A-Z."""
        ...


class NoteAiRepo(Protocol):
    def get(self, note_id: uuid.UUID) -> NoteAi | None: ...


class UserStore:
    def __init__(self, clock: Clock = utc_now, new_id: IdFactory = uuid.uuid7) -> None:
        self._clock = clock
        self._new_id = new_id
        self._users: dict[uuid.UUID, User] = {}
        self._accounts: dict[str, Credentials] = {}  # by lowercase email
        self._emails: set[str] = set()  # every account's email, password or not
        self._identities: dict[tuple[str, str], uuid.UUID] = {}  # (provider, subject)
        self._lock = threading.Lock()  # routes run in a thread pool: guard the dict

    def create(
        self,
        username: str,
        *,
        email: str | None = None,
        password_hash: str | None = None,
    ) -> User:
        email = None if email is None else email.lower()
        with self._lock:
            user = self._insert(username, email)
            if email is not None and password_hash is not None:
                self._accounts[email] = Credentials(user, password_hash)
        return user

    def _insert(self, username: str, email: str | None) -> User:
        """Check-and-insert. The caller holds the lock, so two requests can't both take
        the same name."""
        username = username.lower()
        if any(u.username == username for u in self._users.values()):
            raise UsernameTakenError(username)
        if email is not None and email in self._emails:
            raise EmailTakenError(email)
        user = User(id=self._new_id(), username=username, created_at=self._clock())
        self._users[user.id] = user
        if email is not None:
            self._emails.add(email)
        return user

    def get(self, user_id: uuid.UUID) -> User | None:
        with self._lock:
            return self._users.get(user_id)

    def get_by_username(self, username: str) -> User | None:
        wanted = username.lower()
        with self._lock:
            return next((u for u in self._users.values() if u.username == wanted), None)

    def get_credentials(self, email: str) -> Credentials | None:
        with self._lock:
            return self._accounts.get(email.lower())

    def set_password_hash(self, user_id: uuid.UUID, password_hash: str) -> None:
        with self._lock:
            for email, credentials in self._accounts.items():
                if credentials.user.id == user_id:
                    self._accounts[email] = Credentials(credentials.user, password_hash)
                    return
        raise KeyError(user_id)

    def get_by_identity(self, provider: Provider, subject: str) -> User | None:
        with self._lock:
            user_id = self._identities.get((provider, subject))
            return None if user_id is None else self._users[user_id]

    def create_with_identity(
        self, username: str, *, email: str, provider: Provider, subject: str
    ) -> User:
        with self._lock:
            # checked BEFORE _insert, so a refused identity leaves no user behind
            if (provider, subject) in self._identities:
                raise IdentityTakenError(provider)
            user = self._insert(username, email.lower())
            self._identities[(provider, subject)] = user.id
        return user


class NoteStore:
    def __init__(self, clock: Clock = utc_now, new_id: IdFactory = uuid.uuid7) -> None:
        self._clock = clock
        self._new_id = new_id
        self._notes: dict[uuid.UUID, Note] = {}
        self._shares: dict[
            uuid.UUID, dict[str, ShareRole]
        ] = {}  # note id -> username -> role
        self._lock = threading.Lock()

    def create(
        self,
        *,
        author: str,
        title: str,
        body: str,
        tags: Iterable[str],
        actor_id: uuid.UUID | None = None,  # ignored: no audit log here
    ) -> Note:
        now = self._clock()
        note = Note(
            id=self._new_id(),
            author=author,
            title=title,
            body=body,
            tags=tuple(tags),
            created_at=now,
            updated_at=now,
        )
        with self._lock:
            self._notes[note.id] = note
        return note

    def get(self, note_id: uuid.UUID) -> Note | None:
        with self._lock:
            return self._notes.get(note_id)

    def update(
        self,
        note_id: uuid.UUID,
        *,
        expected_version: int,
        title: str | None = None,
        body: str | None = None,
        tags: Iterable[str] | None = None,
        actor_id: uuid.UUID | None = None,  # ignored: no audit log here
    ) -> Note:
        """Apply only the fields that were given (None = "not sent").

        updated_at and version change only if at least one value actually changed.
        Raises KeyError if the note doesn't exist, VersionConflictError if the stored version
        is not expected_version.
        """
        with self._lock:
            note = self._notes[note_id]
            if note.version != expected_version:
                raise VersionConflictError(note_id, expected_version, note.version)
            changes: dict[str, object] = {}
            if title is not None and title != note.title:
                changes["title"] = title
            if body is not None and body != note.body:
                changes["body"] = body
            if tags is not None:
                new_tags = tuple(tags)  # read once: `tags` may be a generator
                if new_tags != note.tags:
                    changes["tags"] = new_tags
            if not changes:
                return note
            # replace() builds a NEW frozen Note with some fields changed
            updated = replace(
                note,
                **changes,  # type: ignore[arg-type]
                updated_at=self._clock(),
                version=note.version + 1,
            )
            self._notes[note_id] = updated
            return updated

    def delete(self, note_id: uuid.UUID, *, actor_id: uuid.UUID | None = None) -> bool:
        """Remove the note; return False if it didn't exist. (actor_id is ignored here.)"""
        with self._lock:
            self._shares.pop(note_id, None)  # like ON DELETE CASCADE
            return self._notes.pop(note_id, None) is not None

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
        """Filter, sort and paginate. Returns (this page of notes, total number of matches).

        - visible_to: only notes this username wrote or that are shared with them
        - author: exact username, case-insensitive
        - q: substring of title OR body, case-insensitive
        - tags: keep notes with AT LEAST ONE of them; most matching tags first
        - order: newest first (created_at, then id, both descending)
        """
        with self._lock:
            notes = list(self._notes.values())  # a snapshot; filter outside the lock
            if visible_to is not None:
                notes = [
                    n
                    for n in notes
                    if n.author == visible_to
                    or visible_to in self._shares.get(n.id, {})
                ]

        if author is not None:
            wanted_author = author.lower()
            notes = [n for n in notes if n.author == wanted_author]

        if q is not None:
            needle = q.lower()
            notes = [
                n
                for n in notes
                if needle in n.title.lower() or needle in n.body.lower()
            ]

        wanted_tags = {
            t.lower() for t in tags
        }  # a set: duplicates in the query are ignored
        if wanted_tags:
            scored = [(len(wanted_tags.intersection(n.tags)), n) for n in notes]
            scored = [(count, n) for count, n in scored if count > 0]
            scored.sort(key=lambda p: (p[0], p[1].created_at, p[1].id), reverse=True)
            notes = [n for _, n in scored]
        else:
            notes.sort(key=lambda n: (n.created_at, n.id), reverse=True)

        return notes[offset : offset + limit], len(notes)

    # ---------- shares ----------

    def share_role(self, note_id: uuid.UUID, username: str) -> ShareRole | None:
        with self._lock:
            return self._shares.get(note_id, {}).get(username)

    def put_share(self, note_id: uuid.UUID, username: str, role: ShareRole) -> None:
        with self._lock:
            if note_id not in self._notes:
                raise KeyError(note_id)
            self._shares.setdefault(note_id, {})[username] = role

    def delete_share(self, note_id: uuid.UUID, username: str) -> bool:
        with self._lock:
            return self._shares.get(note_id, {}).pop(username, None) is not None

    def list_shares(self, note_id: uuid.UUID) -> builtins.list[Share]:
        with self._lock:
            shares = dict(self._shares.get(note_id, {}))
        return [Share(name, role) for name, role in sorted(shares.items())]


class ExportRepo(Protocol):
    """Export requests. start() does NOT commit: the caller queues the export's job in the same
    session, then commits once, so the export and its job are saved together (the outbox)."""

    def start(self, user_id: uuid.UUID) -> tuple[Export, bool]:
        """The user's export that is still queued or running, or a new one. The bool says
        whether it is new. Two requests at the same moment cannot both create one."""
        ...

    def get(self, export_id: uuid.UUID) -> Export | None: ...

    def mark_finished(self, export_id: uuid.UUID, *, at: datetime) -> None:
        """Commits at once: it is the worker's own step."""
        ...

    def commit(self) -> None: ...
