import uuid
from datetime import UTC

import pytest
from notes_api.store import Note, NoteStore, UsernameTakenError, UserStore, utc_now

from tests.helpers import frozen_clock, ticking_clock


@pytest.fixture
def notes() -> NoteStore:
    return NoteStore(clock=ticking_clock())


def add(
    store: NoteStore, title: str, *tags: str, body: str = "", author: str = "rishab"
) -> uuid.UUID:
    return store.create(author=author, title=title, body=body, tags=tags).id


# ---------- utc_now ----------


def test_utc_now_is_utc_and_whole_seconds() -> None:
    now = utc_now()
    assert now.tzinfo is UTC
    assert now.microsecond == 0


# ---------- users ----------


def test_user_create_and_get() -> None:
    users = UserStore()
    user = users.create("rishab")
    assert users.get(user.id) == user
    assert user.id.version == 7  # uuid7


def test_username_stored_lowercase_and_unique_case_insensitively() -> None:
    users = UserStore()
    assert users.create("Rishab").username == "rishab"
    with pytest.raises(UsernameTakenError):
        users.create("RISHAB")


def test_get_unknown_user_is_none() -> None:
    assert UserStore().get(uuid.uuid4()) is None


# ---------- create / get / delete ----------


def test_create_sets_server_fields(notes: NoteStore) -> None:
    note = notes.create(author="rishab", title="t", body="b", tags=["x"])
    assert note.created_at == note.updated_at
    assert note.tags == ("x",)
    assert notes.get(note.id) == note


def test_delete_then_get_and_delete_again(notes: NoteStore) -> None:
    note_id = add(notes, "t")
    assert notes.delete(note_id) is True
    assert notes.get(note_id) is None
    assert notes.delete(note_id) is False  # second delete: nothing there


# ---------- update ----------


def test_update_changes_only_sent_fields_and_bumps_updated_at(notes: NoteStore) -> None:
    original = notes.create(author="rishab", title="old", body="keep", tags=["a"])
    updated = notes.update(original.id, expected_version=original.version, title="new")
    assert (updated.title, updated.body, updated.tags) == ("new", "keep", ("a",))
    assert updated.created_at == original.created_at
    assert updated.updated_at > original.updated_at


def test_update_with_nothing_or_same_values_keeps_updated_at(notes: NoteStore) -> None:
    original = notes.create(author="rishab", title="same", body="", tags=["a"])
    assert (
        notes.update(original.id, expected_version=original.version) == original
    )  # {} -> unchanged
    # same values -> unchanged
    assert (
        notes.update(
            original.id, expected_version=original.version, title="same", tags=["a"]
        )
        == original
    )


def test_update_empty_tags_clears_them(notes: NoteStore) -> None:
    note_id = add(notes, "t", "a", "b")
    assert notes.update(note_id, expected_version=1, tags=[]).tags == ()


def test_update_missing_note_raises_key_error(notes: NoteStore) -> None:
    with pytest.raises(KeyError):
        notes.update(uuid.uuid4(), expected_version=1, title="x")


# ---------- list: order and pagination ----------


def titles(page: list[Note]) -> list[str]:
    return [n.title for n in page]


def test_list_newest_first(notes: NoteStore) -> None:
    for t in ["first", "second", "third"]:
        add(notes, t)
    page, total = notes.list()
    assert titles(page) == ["third", "second", "first"]
    assert total == 3


def test_list_ties_broken_by_id_descending() -> None:
    ids = iter(uuid.UUID(int=i) for i in [5, 9, 1])  # fake ids in a known order
    store = NoteStore(clock=frozen_clock(), new_id=lambda: next(ids))
    for t in ["id5", "id9", "id1"]:
        add(store, t)
    page, _ = store.list()
    assert titles(page) == ["id9", "id5", "id1"]  # same created_at -> higher id first


def test_pagination_and_total(notes: NoteStore) -> None:
    for i in range(5):
        add(notes, f"n{i}")  # newest first: n4 n3 n2 n1 n0
    page, total = notes.list(offset=1, limit=2)
    assert titles(page) == ["n3", "n2"]
    assert total == 5  # total counts ALL matches, not just this page


def test_offset_past_the_end_is_empty(notes: NoteStore) -> None:
    add(notes, "only")
    assert notes.list(offset=50) == ([], 1)


def test_empty_store() -> None:
    assert NoteStore().list() == ([], 0)


# ---------- list: filters ----------


def test_q_matches_title_or_body_case_insensitively(notes: NoteStore) -> None:
    add(notes, "Buy MILK")
    add(notes, "groceries", body="milk and eggs")
    add(notes, "unrelated")
    page, total = notes.list(q="milk")
    assert sorted(titles(page)) == ["Buy MILK", "groceries"]
    assert total == 2


def test_author_filter_case_insensitive(notes: NoteStore) -> None:
    add(notes, "mine", author="rishab")
    add(notes, "theirs", author="priya")
    assert titles(notes.list(author="RISHAB")[0]) == ["mine"]
    assert notes.list(author="nobody") == ([], 0)


def test_tags_ranked_by_match_count_then_newest(notes: NoteStore) -> None:
    add(notes, "one-old", "work")
    add(notes, "all-three", "work", "urgent", "q4")
    add(notes, "two", "work", "urgent")
    add(notes, "none", "home")
    add(notes, "one-new", "q4")
    page, total = notes.list(tags=["work", "urgent", "q4"])
    assert titles(page) == ["all-three", "two", "one-new", "one-old"]
    assert total == 4  # "none" is excluded


def test_tag_query_lowercased_and_duplicates_ignored(notes: NoteStore) -> None:
    add(notes, "a", "work")
    add(notes, "b", "work", "urgent")
    page, _ = notes.list(tags=["WORK", "work", "Urgent"])
    assert titles(page) == ["b", "a"]  # "work" counted once, not twice


def test_filters_combine(notes: NoteStore) -> None:
    add(notes, "milk", "home", author="rishab")
    add(notes, "milk", "home", author="priya")
    add(notes, "bread", "home", author="rishab")
    page, total = notes.list(q="milk", tags=["home"], author="rishab")
    assert total == 1
    assert page[0].author == "rishab" and page[0].title == "milk"
