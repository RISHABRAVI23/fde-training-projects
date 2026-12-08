"""The service layer: the app's rules about notes and accounts. No FastAPI, HTTP or SQLAlchemy here."""

import builtins
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from notes_api import security
from notes_api.store import (
    Clock,
    EmailTakenError,
    Note,
    NoteRepo,
    RefreshToken,
    RefreshTokenRepo,
    User,
    UserRepo,
)


class InvalidCredentialsError(Exception):
    """Unknown email OR wrong password. Deliberately one error, so callers can't tell which."""


class InvalidRefreshTokenError(Exception):
    """Unknown, expired, revoked or reused refresh token. One error for every reason."""


@dataclass(frozen=True)
class IssuedTokens:
    access_token: str
    refresh_token: str  # the raw token: it goes into the cookie and nowhere else


class AuthService:
    def __init__(
        self,
        users: UserRepo,
        tokens: security.TokenCodec,
        refresh_tokens: RefreshTokenRepo,
        clock: Clock = security.now,
    ) -> None:
        self._users = users
        self._tokens = tokens
        self._refresh_tokens = refresh_tokens
        self._clock = clock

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

    def login(self, *, email: str, password: str) -> IssuedTokens:
        """An access token and a refresh token that starts a NEW family (one login = one device).

        InvalidCredentialsError for an unknown email or a wrong password.
        """
        credentials = self._users.get_credentials(email)
        if credentials is None:
            security.spend_password_check_time(password)  # equal timing (row 5)
            raise InvalidCredentialsError
        if not security.verify_password(credentials.password_hash, password):
            raise InvalidCredentialsError
        user_id = credentials.user.id
        refresh, _ = self._add_refresh_token(user_id, uuid.uuid7(), self._clock())
        self._refresh_tokens.commit()
        return IssuedTokens(self._tokens.issue(user_id), refresh)

    def refresh(self, refresh_token: str) -> IssuedTokens:
        """Exchange a refresh token for new tokens (rotation, threat model row 8).

        - unknown, revoked or expired → InvalidRefreshTokenError
        - never used → mark it used, issue the next token in the same family
        - used, but within the grace window and its replacement is still untouched
          → a network retry: cancel that replacement, issue a fresh one
        - used any other way → REUSE: revoke the whole family, InvalidRefreshTokenError
        """
        now = self._clock()
        repo = self._refresh_tokens
        token = repo.find_for_update(security.hash_refresh_token(refresh_token))
        if token is None or token.revoked_at is not None or token.expires_at <= now:
            repo.commit()  # nothing changed; just release the row lock
            raise InvalidRefreshTokenError

        if token.used_at is not None:
            replacement = (
                None if token.replaced_by is None else repo.get(token.replaced_by)
            )
            is_retry = (
                now - token.used_at <= security.REFRESH_GRACE_WINDOW
                and replacement is not None
                and replacement.used_at is None
                and replacement.revoked_at is None
            )
            if not is_retry or replacement is None:
                # Someone holds a copy of a token that was already exchanged: theft assumed.
                repo.revoke_family(token.family_id, at=now)
                repo.commit()  # the revocation must be saved even though we refuse
                raise InvalidRefreshTokenError
            repo.revoke(replacement.id, at=now)  # the one the client never received

        new_token, new_row = self._add_refresh_token(
            token.user_id, token.family_id, now
        )
        # keep the FIRST use time, so repeated retries can't stretch the grace window
        repo.mark_used(token.id, used_at=token.used_at or now, replaced_by=new_row.id)
        repo.commit()
        return IssuedTokens(self._tokens.issue(token.user_id), new_token)

    def logout(self, refresh_token: str | None) -> None:
        """Revoke this device's family. Unknown or missing token: nothing to do (not an error)."""
        if refresh_token is None:
            return
        repo = self._refresh_tokens
        token = repo.find_for_update(security.hash_refresh_token(refresh_token))
        if token is not None:
            repo.revoke_family(token.family_id, at=self._clock())
        repo.commit()

    def logout_everywhere(self, user: User) -> None:
        """Revoke every refresh token of the user (every device)."""
        self._refresh_tokens.revoke_user(user.id, at=self._clock())
        self._refresh_tokens.commit()

    def _add_refresh_token(
        self, user_id: uuid.UUID, family_id: uuid.UUID, now: datetime
    ) -> tuple[str, RefreshToken]:
        token = security.new_refresh_token()
        row = self._refresh_tokens.add(
            user_id=user_id,
            family_id=family_id,
            token_hash=security.hash_refresh_token(token),
            created_at=now,
            expires_at=now + security.REFRESH_TOKEN_LIFETIME,
        )
        return token, row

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
