"""NoteService rules, tested with the in-memory stores: no HTTP and no database.

The permission table itself is tested in test_permissions.py; these tests check that the
service APPLIES it, with the D1 rule: 403 if you can read the note, 404 if you can't.
"""

import logging
import uuid
from dataclasses import replace

import pytest
from notes_api.services import (
    CannotShareWithOwnerError,
    NotAllowedError,
    NoteNotFoundError,
    NoteService,
    UserNotFoundError,
)
from notes_api.store import Note, NoteStore, Share, UserStore

from tests.helpers import InMemoryJobQueue, ticking_clock


class World:
    """An in-memory service with four users: rishab (the author), priya, sam and an admin."""

    def __init__(self, notes: NoteStore | None = None) -> None:
        users = UserStore(clock=ticking_clock())
        self.jobs = InMemoryJobQueue()
        self.service = NoteService(
            notes or NoteStore(clock=ticking_clock()), users, self.jobs
        )
        self.rishab = users.create("rishab")
        self.priya = users.create("priya")
        self.sam = users.create("sam")
        # role is only ever set outside the API (README), so the test sets it directly
        self.admin = replace(users.create("boss"), role="admin")

    def note(self) -> Note:
        return self.service.create(self.rishab, title="t", body="secret", tags=["x"])


@pytest.fixture
def w() -> World:
    return World()


def test_create_uses_the_callers_username(w: World) -> None:
    note = w.note()
    assert note.author == "rishab"
    assert w.service.get(note.id, w.rishab) == note


def test_owner_can_do_everything(w: World) -> None:
    note = w.note()
    assert (
        w.service.update(
            note.id, w.rishab, expected_version=note.version, title="new"
        ).title
        == "new"
    )
    w.service.share(note.id, w.rishab, username="priya", role="viewer")
    assert w.service.shares(note.id, w.rishab) == [Share("priya", "viewer")]
    w.service.delete(note.id, w.rishab)
    with pytest.raises(NoteNotFoundError):
        w.service.get(note.id, w.rishab)


# ---------- D1: 404 when you can't see the note, 403 when you can ----------


def test_a_stranger_gets_not_found_for_everything(w: World) -> None:
    note = w.note()
    with pytest.raises(NoteNotFoundError):
        w.service.get(note.id, w.priya)
    with pytest.raises(NoteNotFoundError):
        w.service.update(
            note.id, w.priya, expected_version=note.version, title="hijacked"
        )
    with pytest.raises(NoteNotFoundError):
        w.service.delete(note.id, w.priya)
    with pytest.raises(NoteNotFoundError):
        w.service.shares(note.id, w.priya)
    with pytest.raises(NoteNotFoundError):
        w.service.share(note.id, w.priya, username="sam", role="viewer")
    assert w.service.get(note.id, w.rishab) == note  # untouched


def test_a_viewer_can_read_but_not_change(w: World) -> None:
    note = w.note()
    w.service.share(note.id, w.rishab, username="priya", role="viewer")
    assert w.service.get(note.id, w.priya) == note
    with pytest.raises(NotAllowedError):
        w.service.update(
            note.id, w.priya, expected_version=note.version, title="hijacked"
        )
    with pytest.raises(NotAllowedError):
        w.service.delete(note.id, w.priya)
    with pytest.raises(NotAllowedError):
        w.service.shares(note.id, w.priya)


def test_an_editor_can_edit_but_not_delete_or_share(w: World) -> None:
    note = w.note()
    w.service.share(note.id, w.rishab, username="priya", role="editor")
    assert (
        w.service.update(
            note.id, w.priya, expected_version=note.version, body="edited"
        ).body
        == "edited"
    )
    with pytest.raises(NotAllowedError):
        w.service.delete(note.id, w.priya)
    with pytest.raises(NotAllowedError):
        w.service.share(note.id, w.priya, username="sam", role="editor")


# ---------- D5: an admin may delete, but not read or edit ----------


def test_admin_cannot_read_or_edit_someone_elses_note(w: World) -> None:
    note = w.note()
    with pytest.raises(NoteNotFoundError):
        w.service.get(note.id, w.admin)
    with pytest.raises(NoteNotFoundError):
        w.service.update(
            note.id, w.admin, expected_version=note.version, title="moderated"
        )


def test_admin_can_delete_a_note_they_cannot_read(
    w: World, caplog: pytest.LogCaptureFixture
) -> None:
    """The cell most likely to be wrong: the action is allowed although reading isn't."""
    note = w.note()
    with caplog.at_level(logging.INFO, logger="notes_api.audit"):
        w.service.delete(note.id, w.admin)
    with pytest.raises(NoteNotFoundError):
        w.service.get(note.id, w.rishab)
    # the audit line names who and what, by id only: never the note's content
    assert f"admin_id={w.admin.id} note_id={note.id}" in caplog.text
    assert "secret" not in caplog.text


def test_owner_deleting_is_not_audited(
    w: World, caplog: pytest.LogCaptureFixture
) -> None:
    note = w.note()
    with caplog.at_level(logging.INFO, logger="notes_api.audit"):
        w.service.delete(note.id, w.rishab)
    assert caplog.text == ""


def test_admin_deleting_a_missing_note_is_not_found(w: World) -> None:
    with pytest.raises(NoteNotFoundError):
        w.service.delete(uuid.uuid4(), w.admin)


# ---------- the list ----------


def test_list_shows_only_own_and_shared_notes(w: World) -> None:
    mine = w.service.create(w.priya, title="priya's", body="", tags=[])
    shared = w.note()
    w.note()  # rishab's, not shared
    w.service.share(shared.id, w.rishab, username="priya", role="viewer")
    page, total = w.service.list(w.priya)
    assert ([n.id for n in page], total) == ([shared.id, mine.id], 2)


def test_admin_list_has_no_extra_notes(w: World) -> None:
    w.note()
    assert w.service.list(w.admin) == ([], 0)


# ---------- sharing rules ----------


def test_sharing_with_an_unknown_user_fails(w: World) -> None:
    note = w.note()
    with pytest.raises(UserNotFoundError):
        w.service.share(note.id, w.rishab, username="ghost", role="viewer")
    with pytest.raises(UserNotFoundError):
        w.service.unshare(note.id, w.rishab, username="ghost")


def test_sharing_with_the_owner_fails(w: World) -> None:
    note = w.note()
    with pytest.raises(CannotShareWithOwnerError):
        w.service.share(note.id, w.rishab, username="RISHAB", role="editor")


def test_usernames_in_shares_ignore_case(w: World) -> None:
    note = w.note()
    w.service.share(note.id, w.rishab, username="Priya", role="viewer")
    assert w.service.get(note.id, w.priya) == note


def test_unshare_removes_access(w: World) -> None:
    note = w.note()
    w.service.share(note.id, w.rishab, username="priya", role="editor")
    w.service.unshare(note.id, w.rishab, username="priya")
    with pytest.raises(NoteNotFoundError):
        w.service.get(note.id, w.priya)
    w.service.unshare(note.id, w.rishab, username="priya")  # again: no error


def test_missing_note_is_reported_before_permissions(w: World) -> None:
    with pytest.raises(NoteNotFoundError):
        w.service.update(uuid.uuid4(), w.priya, expected_version=1, title="x")
    with pytest.raises(NoteNotFoundError):
        w.service.delete(uuid.uuid4(), w.priya)


class VanishingStore(NoteStore):
    """Simulates another request deleting the note between the check and the update."""

    def get(self, note_id: uuid.UUID) -> Note | None:
        note = super().get(note_id)
        self.delete(note_id)
        return note


def test_note_deleted_during_update_is_not_found() -> None:
    w = World(VanishingStore(clock=ticking_clock()))
    note = w.note()
    with pytest.raises(NoteNotFoundError):
        w.service.update(note.id, w.rishab, expected_version=note.version, title="new")
