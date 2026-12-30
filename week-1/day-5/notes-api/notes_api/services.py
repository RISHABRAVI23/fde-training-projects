"""The service layer: the app's rules about notes and accounts. No FastAPI, HTTP or SQLAlchemy here."""

import builtins
import logging
import secrets
import string
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from notes_api import permissions, security
from notes_api.exports import export_job_key, export_path
from notes_api.jobs import BUILD_EXPORT, SEND_RESET_EMAIL, SEND_SHARE_EMAIL, JobQueue
from notes_api.store import (
    Clock,
    EmailTakenError,
    Export,
    ExportRepo,
    IdentityTakenError,
    Note,
    NoteAi,
    NoteAiRepo,
    NoteRepo,
    PasswordResetRepo,
    RefreshToken,
    RefreshTokenRepo,
    Share,
    ShareRole,
    User,
    UsernameTakenError,
    UserRepo,
)
from notes_api.tagging import text_hash
from notes_api.throttle import AuthThrottle

# A separate logger, so admin actions can be routed or kept apart from ordinary logs.
audit = logging.getLogger("notes_api.audit")


class InvalidCredentialsError(Exception):
    """Unknown email OR wrong password. Deliberately one error, so callers can't tell which."""


class InvalidResetTokenError(Exception):
    """Unknown, expired or already-used reset token. One error for every reason."""


class InvalidRefreshTokenError(Exception):
    """Unknown, expired, revoked or reused refresh token. One error for every reason."""


class AccountExistsError(Exception):
    """The Google account's email already belongs to an account here.

    It is NEVER linked automatically (threat model row 11): whoever registered that email
    first may not be the person who owns it now (pre-account takeover). The person signs
    in with their password instead.
    """


USERNAME_ALPHABET = string.ascii_lowercase + string.digits
USERNAME_ATTEMPTS = 5


def random_username() -> str:
    """user_ + 8 random characters: 36**8 (about 2.8 million million) possibilities.

    Not derived from the email, so a Google sign-in doesn't publish the person's address
    as their username (usernames are visible when sharing).
    """
    return "user_" + "".join(secrets.choice(USERNAME_ALPHABET) for _ in range(8))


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
        reset_tokens: PasswordResetRepo,
        throttle: AuthThrottle,
        jobs: JobQueue,
        clock: Clock = security.now,
        new_username: Callable[[], str] = random_username,
    ) -> None:
        self._users = users
        self._tokens = tokens
        self._refresh_tokens = refresh_tokens
        self._reset_tokens = reset_tokens
        self._throttle = throttle
        self._jobs = jobs
        self._clock = clock
        self._new_username = new_username

    def register(self, *, email: str, username: str, password: str) -> None:
        """Create an account. A taken email is NOT an error to the caller (threat model D7).

        The hash is computed FIRST, so "email taken" and "new account" take the same time.
        A taken username still raises UsernameTakenError, which reveals that the username
        exists. Since phase 3 notes are private, so this 409 (and user_not_found when sharing)
        is how usernames leak; accepted, see CONTRACT.md "Known security limitations".
        """
        password_hash = security.hash_password(password)
        try:
            self._users.create(username, email=email, password_hash=password_hash)
        except EmailTakenError:
            pass  # same outcome as success from the outside; the existing account is untouched

    def login(self, *, email: str, password: str, ip: str) -> IssuedTokens:
        """An access token and a refresh token that starts a NEW family (one login = one device).

        TooManyAttemptsError when this email or IP failed too often recently (row 4): checked
        FIRST, so a blocked attacker costs no password-hashing time.
        InvalidCredentialsError for an unknown email or a wrong password.
        """
        self._throttle.check(email, ip)
        credentials = self._users.get_credentials(email)
        if credentials is None:
            security.spend_password_check_time(password)  # equal timing (row 5)
            self._throttle.failed(email, ip)  # unknown emails count too (row 5)
            raise InvalidCredentialsError
        if not security.verify_password(credentials.password_hash, password):
            self._throttle.failed(email, ip)
            raise InvalidCredentialsError
        self._throttle.succeeded(email)
        user_id = credentials.user.id
        refresh, _ = self._add_refresh_token(user_id, uuid.uuid7(), self._clock())
        self._refresh_tokens.commit()
        return IssuedTokens(self._tokens.issue(user_id), refresh)

    def login_with_google(self, *, subject: str, email: str) -> IssuedTokens:
        """Tokens for the user linked to this Google account, creating that user on first use.

        `subject` and `email` come from an ID token google.py has ALREADY verified.
        The user is found by subject only, never by email.
        AccountExistsError if the email belongs to another account (no automatic linking).
        """
        user = self._users.get_by_identity("google", subject)
        if user is None:
            user = self._create_google_user(subject, email)
        refresh, _ = self._add_refresh_token(user.id, uuid.uuid7(), self._clock())
        self._refresh_tokens.commit()
        return IssuedTokens(self._tokens.issue(user.id), refresh)

    def _create_google_user(self, subject: str, email: str) -> User:
        for _ in range(USERNAME_ATTEMPTS):
            try:
                return self._users.create_with_identity(
                    self._new_username(),
                    email=email,
                    provider="google",
                    subject=subject,
                )
            except UsernameTakenError:
                continue  # very unlikely; just pick another random name
            except (EmailTakenError, IdentityTakenError) as e:
                # Two cases. (1) Another request linked this Google account a moment ago
                # (two tabs finishing sign-in at once): same person, use that user. Its
                # users row has this email and is inserted first, so this race usually
                # shows up as EmailTakenError, not IdentityTakenError. (2) The email
                # belongs to a DIFFERENT account: refuse, never link it automatically.
                user = self._users.get_by_identity("google", subject)
                if user is not None:
                    return user
                if isinstance(e, EmailTakenError):
                    raise AccountExistsError from None
                raise  # identity taken, then deleted again in between: don't guess
        raise RuntimeError(f"no free username after {USERNAME_ATTEMPTS} attempts")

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
        token = repo.find_for_update(security.hash_random_token(refresh_token))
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
        token = repo.find_for_update(security.hash_random_token(refresh_token))
        if token is not None:
            repo.revoke_family(token.family_id, at=self._clock())
        repo.commit()

    def logout_everywhere(self, user: User) -> None:
        """Revoke every refresh token of the user (every device)."""
        self._refresh_tokens.revoke_user(user.id, at=self._clock())
        self._refresh_tokens.commit()

    # ---------- password reset (threat model rows 5, 9, 10; decision D6) ----------

    def request_password_reset(self, email: str) -> None:
        """Email a reset link if the account exists. Returns nothing either way: the caller
        must answer the same whether or not the email has an account (row 5)."""
        if not self._throttle.allow_reset_request(email):
            return  # silently: a different answer would reveal the limit was hit
        credentials = self._users.get_credentials(email)
        if credentials is None:
            return
        token = security.new_random_token()
        now = self._clock()
        reset = self._reset_tokens.add(
            user_id=credentials.user.id,
            token_hash=security.hash_random_token(token),
            created_at=now,
            expires_at=now + security.RESET_TOKEN_LIFETIME,
        )
        # The email is a JOB, queued in the same transaction as the token: one commit saves both
        # or neither. (Sending right here would be two steps that can disagree: a failed send
        # after the commit loses the email for good, and nothing would ever retry it.) The raw
        # token has to be in the job, because only its hash is stored anywhere else; the worker
        # wipes it once the email is sent.
        self._jobs.enqueue(
            kind=SEND_RESET_EMAIL,
            payload={"reset_token_id": str(reset.id), "token": token},
            idempotency_key=f"reset-email:{reset.id}",
        )
        self._reset_tokens.commit()

    def reset_password(self, token: str, new_password: str) -> None:
        """Set a new password with a reset token. In ONE transaction (all or nothing):
        - the new password hash is stored
        - this token and every other unused reset token of the user are used up
        - every refresh token of the user is revoked: all devices are logged out (D6)

        InvalidResetTokenError for an unknown, expired or already-used token.
        """
        now = self._clock()
        repo = self._reset_tokens
        row = repo.find_for_update(security.hash_random_token(token))
        if row is None or row.used_at is not None or row.expires_at <= now:
            repo.commit()  # nothing changed; release the row lock
            raise InvalidResetTokenError
        self._users.set_password_hash(row.user_id, security.hash_password(new_password))
        repo.use_all_for_user(row.user_id, at=now)
        self._refresh_tokens.revoke_user(row.user_id, at=now)
        repo.commit()  # one commit for all three: they share the request's session

    def _add_refresh_token(
        self, user_id: uuid.UUID, family_id: uuid.UUID, now: datetime
    ) -> tuple[str, RefreshToken]:
        token = security.new_random_token()
        row = self._refresh_tokens.add(
            user_id=user_id,
            family_id=family_id,
            token_hash=security.hash_random_token(token),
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
    """The note doesn't exist, OR the caller isn't allowed to know it exists (D1)."""

    def __init__(self, note_id: uuid.UUID) -> None:
        super().__init__(note_id)
        self.note_id = note_id


class NotAllowedError(Exception):
    """The caller can see the note but may not do this to it (403)."""


class UserNotFoundError(Exception):
    def __init__(self, username: str) -> None:
        super().__init__(username)
        self.username = username


class CannotShareWithOwnerError(Exception):
    """The owner already has full access; a share for them would mean nothing."""


Check = Callable[[User, str, ShareRole | None], bool]


class NoteService:
    """Every method that touches an existing note goes through _authorize (deny by default)."""

    def __init__(
        self,
        notes: NoteRepo,
        users: UserRepo,
        jobs: JobQueue,
        ai: NoteAiRepo | None = None,
    ) -> None:
        self._notes = notes
        self._users = users
        self._jobs = jobs
        self._ai = ai

    def create(self, user: User, *, title: str, body: str, tags: Iterable[str]) -> Note:
        return self._notes.create(
            author=user.username, title=title, body=body, tags=tags, actor_id=user.id
        )

    def get(self, note_id: uuid.UUID, user: User) -> Note:
        return self._authorize(note_id, user, permissions.can_read)

    def suggestions(self, note: Note, user: User) -> NoteAi | None:
        """What a model suggested for this note, or None if there is nothing for its current text.

        The owner only: suggested tags are chosen from the owner's own tags, and those of their
        other notes are nobody else's business.
        """
        if self._ai is None or not permissions.is_owner(user, note.author):
            return None
        found = self._ai.get(note.id)
        if found is None or found.text_hash != text_hash(note.title, note.body):
            return None
        return found

    def update(
        self,
        note_id: uuid.UUID,
        user: User,
        *,
        expected_version: int,
        title: str | None = None,
        body: str | None = None,
        tags: Iterable[str] | None = None,
    ) -> Note:
        """Raises NoteNotFoundError, NotAllowedError, and VersionConflictError (passed up
        from the store: the edit was based on an older version of the note)."""
        self._authorize(note_id, user, permissions.can_edit)
        try:
            return self._notes.update(
                note_id,
                expected_version=expected_version,
                title=title,
                body=body,
                tags=tags,
                actor_id=user.id,
            )
        except KeyError:
            # deleted by another request after the check above
            raise NoteNotFoundError(note_id) from None

    def delete(self, note_id: uuid.UUID, user: User) -> None:
        note = self._authorize(note_id, user, permissions.can_delete)
        deleted = self._notes.delete(note_id, actor_id=user.id)
        if deleted and not permissions.is_owner(user, note.author):
            # only an admin gets here (moderation). Ids only: never the note's content.
            # Logged AFTER the delete, so a delete that lost a race isn't recorded as done.
            audit.info("admin_deleted_note admin_id=%s note_id=%s", user.id, note_id)

    def list(
        self,
        user: User,
        *,
        q: str | None = None,
        tags: Iterable[str] = (),
        author: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[builtins.list[Note], int]:
        """Only notes the user can read: their own and those shared with them.
        Admins get no extra notes here (D5)."""
        return self._notes.list(
            q=q,
            tags=tags,
            author=author,
            visible_to=user.username,
            offset=offset,
            limit=limit,
        )

    # ---------- sharing (owner only) ----------

    def shares(self, note_id: uuid.UUID, user: User) -> builtins.list[Share]:
        self._authorize(note_id, user, permissions.can_manage_shares)
        return self._notes.list_shares(note_id)

    def share(
        self, note_id: uuid.UUID, user: User, *, username: str, role: ShareRole
    ) -> None:
        """Share the note with `username`, or change their role if already shared."""
        note = self._authorize(note_id, user, permissions.can_manage_shares)
        target = self._existing_user(username)
        if target.username == note.author:
            raise CannotShareWithOwnerError
        # Queue the email BEFORE the share is saved. put_share commits the request's database
        # session, and the job was written into that same session, so the share and its email
        # are saved together or (if put_share fails) neither is. That is the transactional outbox.
        # The key means sharing again with the SAME role queues nothing new: no repeat email.
        self._jobs.enqueue(
            kind=SEND_SHARE_EMAIL,
            payload={"note_id": str(note_id), "recipient_id": str(target.id)},
            idempotency_key=f"share-email:{note_id}:{target.id}:{role}",
        )
        try:
            self._notes.put_share(note_id, target.username, role)
        except KeyError:
            raise NoteNotFoundError(note_id) from None  # deleted meanwhile

    def unshare(self, note_id: uuid.UUID, user: User, *, username: str) -> None:
        """Remove `username`'s share. Not shared with them: nothing to do (not an error)."""
        self._authorize(note_id, user, permissions.can_manage_shares)
        target = self._existing_user(username)
        self._notes.delete_share(note_id, target.username)

    # ---------- helpers ----------

    def _authorize(self, note_id: uuid.UUID, user: User, allowed: Check) -> Note:
        """The note, if `allowed` says yes. Otherwise (threat model D1):
        403 if the user can at least READ the note, 404 if they can't even see it.

        The action is checked FIRST: an admin may delete a note they can't read.
        """
        note = self._notes.get(note_id)
        if note is None:
            raise NoteNotFoundError(note_id)
        share = self._notes.share_role(note_id, user.username)
        if allowed(user, note.author, share):
            return note
        if permissions.can_read(user, note.author, share):
            raise NotAllowedError
        raise NoteNotFoundError(note_id)  # same answer as a note that doesn't exist

    def _existing_user(self, username: str) -> User:
        target = self._users.get_by_username(username)
        if target is None:
            raise UserNotFoundError(username)
        return target


# ---------- exports ----------


class ExportNotFoundError(Exception):
    """No such export, or it belongs to someone else (the same answer: it does not leak that
    other people's export ids exist)."""

    def __init__(self, export_id: uuid.UUID) -> None:
        super().__init__(export_id)
        self.export_id = export_id


class ExportNotReadyError(Exception):
    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status  # queued, running or failed


class ExportGoneError(Exception):
    """The export is finished, but its file is no longer there (the folder was cleared)."""


class ExportService:
    def __init__(
        self,
        exports: ExportRepo,
        jobs: JobQueue,
        directory: Path,
    ) -> None:
        self._exports = exports
        self._jobs = jobs
        self._directory = directory

    def request(self, user: User) -> Export:
        """Start an export of the user's notes, or return the one already in progress.

        The export row and its job are written in one transaction (the outbox): either both
        exist or neither does. Nothing is built here; the worker does that.
        """
        export, created = self._exports.start(user.id)
        if created:
            self._jobs.enqueue(
                kind=BUILD_EXPORT,
                payload={"export_id": str(export.id)},
                idempotency_key=export_job_key(export.id),
            )
        self._exports.commit()
        return export

    def get(self, export_id: uuid.UUID, user: User) -> Export:
        export = self._exports.get(export_id)
        if export is None or export.user_id != user.id:
            raise ExportNotFoundError(export_id)
        return export

    def download_path(self, export_id: uuid.UUID, user: User) -> Path:
        export = self.get(export_id, user)
        if export.status != "done":
            raise ExportNotReadyError(export.status)
        path = export_path(self._directory, export.id)
        if not path.is_file():
            raise ExportGoneError
        return path
