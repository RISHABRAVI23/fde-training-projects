"""NoteService rules, tested with the in-memory store: no HTTP and no database."""

import uuid

import pytest
from notes_api.services import NotAuthorError, NoteNotFoundError, NoteService
from notes_api.store import Note, NoteStore, User

from tests.helpers import ticking_clock


def person(name: str) -> User:
    return User(id=uuid.uuid7(), username=name, created_at=ticking_clock()())


RISHAB, PRIYA = person("rishab"), person("priya")


@pytest.fixture
def service() -> NoteService:
    return NoteService(NoteStore(clock=ticking_clock()))


def new_note(service: NoteService) -> Note:
    return service.create(RISHAB, title="t", body="b", tags=["x"])


def test_create_uses_the_callers_username(service: NoteService) -> None:
    note = new_note(service)
    assert note.author == "rishab"
    assert service.get(note.id) == note


def test_get_unknown_note_raises_not_found(service: NoteService) -> None:
    missing = uuid.uuid4()
    with pytest.raises(NoteNotFoundError) as caught:
        service.get(missing)
    assert caught.value.note_id == missing


def test_author_can_update_and_delete(service: NoteService) -> None:
    note = new_note(service)
    assert service.update(note.id, RISHAB, title="new").title == "new"
    service.delete(note.id, RISHAB)
    assert service.list() == ([], 0)


def test_someone_else_cannot_update_or_delete(service: NoteService) -> None:
    note = new_note(service)
    with pytest.raises(NotAuthorError):
        service.update(note.id, PRIYA, title="hijacked")
    with pytest.raises(NotAuthorError):
        service.delete(note.id, PRIYA)
    assert service.get(note.id) == note


def test_missing_note_is_reported_before_authorship(service: NoteService) -> None:
    with pytest.raises(NoteNotFoundError):
        service.update(uuid.uuid4(), PRIYA, title="x")
    with pytest.raises(NoteNotFoundError):
        service.delete(uuid.uuid4(), PRIYA)


class VanishingStore(NoteStore):
    """Simulates another request deleting the note between the check and the update."""

    def get(self, note_id: uuid.UUID) -> Note | None:
        note = super().get(note_id)
        self.delete(note_id)
        return note


def test_note_deleted_during_update_is_not_found() -> None:
    service = NoteService(VanishingStore(clock=ticking_clock()))
    note = new_note(service)
    with pytest.raises(NoteNotFoundError):
        service.update(note.id, RISHAB, title="new")
