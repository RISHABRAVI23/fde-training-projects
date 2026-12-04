"""The service layer: the app's rules about notes. No FastAPI, HTTP or SQLAlchemy here."""

import builtins
import uuid
from collections.abc import Iterable

from notes_api.store import Note, NoteRepo, User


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
