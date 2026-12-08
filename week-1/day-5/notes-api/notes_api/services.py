"""The service layer: the app's rules about notes and accounts. No FastAPI, HTTP or SQLAlchemy here."""

import builtins
import uuid
from collections.abc import Iterable

from notes_api import security
from notes_api.store import EmailTakenError, Note, NoteRepo, User, UserRepo


class InvalidCredentialsError(Exception):
    """Unknown email OR wrong password. Deliberately one error, so callers can't tell which."""


class AuthService:
    def __init__(self, users: UserRepo, tokens: security.TokenCodec) -> None:
        self._users = users
        self._tokens = tokens

    def register(self, *, email: str, username: str, password: str) -> None:
        """Create an account. A taken email is NOT an error to the caller (threat model D7).

        The hash is computed FIRST, so "email taken" and "new account" take the same time.
        A taken username still raises UsernameTakenError: usernames are public anyway.
        """
        password_hash = security.hash_password(password)
        try:
            self._users.create(username, email=email, password_hash=password_hash)
        except EmailTakenError:
            pass  # same outcome as success from the outside; the existing account is untouched

    def login(self, *, email: str, password: str) -> str:
        """An access token, or InvalidCredentialsError for an unknown email or a wrong password."""
        credentials = self._users.get_credentials(email)
        if credentials is None:
            security.spend_password_check_time(password)  # equal timing (row 5)
            raise InvalidCredentialsError
        if not security.verify_password(credentials.password_hash, password):
            raise InvalidCredentialsError
        return self._tokens.issue(credentials.user.id)

    def user_for_token(self, token: str) -> User:
        """The user a valid token belongs to. Raises security.InvalidTokenError otherwise,
        including when the token is genuine but its user no longer exists."""
        user = self._users.get(self._tokens.verify(token))
        if user is None:
            raise security.InvalidTokenError("unknown user")
        return user


class NoteNotFoundError(Exception):
    def __init__(self, note_id: uuid.UUID) -> None:
        super().__init__(note_id)
        self.note_id = note_id


class NotAuthorError(Exception):
    """Only a note's author may change or delete it."""


class NoteService:
    def __init__(self, notes: NoteRepo) -> None:
        self._notes = notes

    def create(self, user: User, *, title: str, body: str, tags: Iterable[str]) -> Note:
        return self._notes.create(
            author=user.username, title=title, body=body, tags=tags
        )

    def get(self, note_id: uuid.UUID) -> Note:
        note = self._notes.get(note_id)
        if note is None:
            raise NoteNotFoundError(note_id)
        return note

    def update(
        self,
        note_id: uuid.UUID,
        user: User,
        *,
        title: str | None = None,
        body: str | None = None,
        tags: Iterable[str] | None = None,
    ) -> Note:
        self._get_own(note_id, user)
        try:
            return self._notes.update(note_id, title=title, body=body, tags=tags)
        except KeyError:
            # deleted by another request after the check above
            raise NoteNotFoundError(note_id) from None

    def delete(self, note_id: uuid.UUID, user: User) -> None:
        self._get_own(note_id, user)
        self._notes.delete(note_id)

    def list(
        self,
        *,
        q: str | None = None,
        tags: Iterable[str] = (),
        author: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[builtins.list[Note], int]:
        return self._notes.list(
            q=q, tags=tags, author=author, offset=offset, limit=limit
        )

    def _get_own(self, note_id: uuid.UUID, user: User) -> Note:
        note = self.get(note_id)  # existence first, then authorship
        if note.author != user.username:
            raise NotAuthorError
        return note
