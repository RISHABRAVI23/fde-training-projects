"""PgUserStore / PgNoteStore against a real Postgres (notes_test).

The first part repeats test_store.py's behaviour tests: the Postgres stores must behave exactly
like the in-memory ones. The last part covers things only a database has (escaping, constraints, cascades).
"""

import uuid

import pytest
from notes_api.db import NoteTagRow, TagRow
from notes_api.store import Note, UsernameTakenError
from notes_api.store_pg import PgNoteStore, PgUserStore
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tests.helpers import frozen_clock, ticking_clock


@pytest.fixture
def notes(session: Session) -> PgNoteStore:
    users = PgUserStore(session)
    users.create("rishab")
    users.create("priya")
    return PgNoteStore(session, clock=ticking_clock())


def add(
    store: PgNoteStore,
    title: str,
    *tags: str,
    body: str = "",
    author: str = "rishab",
) -> uuid.UUID:
    return store.create(author=author, title=title, body=body, tags=tags).id


def titles(page: list[Note]) -> list[str]:
    return [n.title for n in page]


# ---------- users ----------


def test_user_create_and_get(session: Session) -> None:
    users = PgUserStore(session)
    user = users.create("rishab")
    assert users.get(user.id) == user
    assert user.id.version == 7


def test_username_stored_lowercase_and_unique_case_insensitively(
    session: Session,
) -> None:
    users = PgUserStore(session)
    assert users.create("Rishab").username == "rishab"
    with pytest.raises(UsernameTakenError):
        users.create("RISHAB")  # the UNIQUE constraint decides: no lock in our code
    # the session still works after the failure
    assert users.create("priya").username == "priya"


def test_get_unknown_user_is_none(session: Session) -> None:
    assert PgUserStore(session).get(uuid.uuid4()) is None


# ---------- create / get / delete ----------


def test_create_sets_server_fields(notes: PgNoteStore) -> None:
    note = notes.create(author="rishab", title="t", body="b", tags=["x"])
    assert note.created_at == note.updated_at
    assert note.tags == ("x",)
    assert note.author == "rishab"
    assert notes.get(note.id) == note


def test_delete_then_get_and_delete_again(notes: PgNoteStore) -> None:
    note_id = add(notes, "t")
    assert notes.delete(note_id) is True
    assert notes.get(note_id) is None
    assert notes.delete(note_id) is False


# ---------- update ----------


def test_update_changes_only_sent_fields_and_bumps_updated_at(
    notes: PgNoteStore,
) -> None:
    original = notes.create(author="rishab", title="old", body="keep", tags=["a"])
    updated = notes.update(original.id, title="new")
    assert (updated.title, updated.body, updated.tags) == ("new", "keep", ("a",))
    assert updated.created_at == original.created_at
    assert updated.updated_at > original.updated_at


def test_update_with_nothing_or_same_values_keeps_updated_at(
    notes: PgNoteStore,
) -> None:
    original = notes.create(author="rishab", title="same", body="", tags=["a"])
    assert notes.update(original.id) == original
    assert notes.update(original.id, title="same", tags=["a"]) == original


def test_update_empty_tags_clears_them(notes: PgNoteStore) -> None:
    note_id = add(notes, "t", "a", "b")
    assert notes.update(note_id, tags=[]).tags == ()


def test_update_missing_note_raises_key_error(notes: PgNoteStore) -> None:
    with pytest.raises(KeyError):
        notes.update(uuid.uuid4(), title="x")


# ---------- list: order and pagination ----------


def test_list_newest_first(notes: PgNoteStore) -> None:
    for t in ["first", "second", "third"]:
        add(notes, t)
    page, total = notes.list()
    assert titles(page) == ["third", "second", "first"]
    assert total == 3


def test_list_ties_broken_by_id_descending(session: Session) -> None:
    PgUserStore(session).create("rishab")
    ids = iter(uuid.UUID(int=i) for i in [5, 9, 1])
    store = PgNoteStore(session, clock=frozen_clock(), new_id=lambda: next(ids))
    for t in ["id5", "id9", "id1"]:
        add(store, t)
    page, _ = store.list()
    assert titles(page) == ["id9", "id5", "id1"]


def test_pagination_and_total(notes: PgNoteStore) -> None:
    for i in range(5):
        add(notes, f"n{i}")
    page, total = notes.list(offset=1, limit=2)
    assert titles(page) == ["n3", "n2"]
    assert total == 5


def test_offset_past_the_end_is_empty(notes: PgNoteStore) -> None:
    add(notes, "only")
    assert notes.list(offset=50) == ([], 1)


def test_empty_store(session: Session) -> None:
    assert PgNoteStore(session).list() == ([], 0)


# ---------- list: filters ----------


def test_q_matches_title_or_body_case_insensitively(notes: PgNoteStore) -> None:
    add(notes, "Buy MILK")
    add(notes, "groceries", body="milk and eggs")
    add(notes, "unrelated")
    page, total = notes.list(q="milk")
    assert sorted(titles(page)) == ["Buy MILK", "groceries"]
    assert total == 2


def test_author_filter_case_insensitive(notes: PgNoteStore) -> None:
    add(notes, "mine", author="rishab")
    add(notes, "theirs", author="priya")
    assert titles(notes.list(author="RISHAB")[0]) == ["mine"]
    assert notes.list(author="nobody") == ([], 0)


def test_tags_ranked_by_match_count_then_newest(notes: PgNoteStore) -> None:
    add(notes, "one-old", "work")
    add(notes, "all-three", "work", "urgent", "q4")
    add(notes, "two", "work", "urgent")
    add(notes, "none", "home")
    add(notes, "one-new", "q4")
    page, total = notes.list(tags=["work", "urgent", "q4"])
    assert titles(page) == ["all-three", "two", "one-new", "one-old"]
    assert total == 4


def test_tag_query_lowercased_and_duplicates_ignored(notes: PgNoteStore) -> None:
    add(notes, "a", "work")
    add(notes, "b", "work", "urgent")
    page, _ = notes.list(tags=["WORK", "work", "Urgent"])
    assert titles(page) == ["b", "a"]


def test_filters_combine(notes: PgNoteStore) -> None:
    add(notes, "milk", "home", author="rishab")
    add(notes, "milk", "home", author="priya")
    add(notes, "bread", "home", author="rishab")
    page, total = notes.list(q="milk", tags=["home"], author="rishab")
    assert total == 1
    assert page[0].author == "rishab" and page[0].title == "milk"


# ---------- things only a database adds ----------


def test_q_wildcards_are_literal(notes: PgNoteStore) -> None:
    """Without escaping, q='%' would be a LIKE wildcard and match every note."""
    add(notes, "100% done")
    add(notes, "snake_case")
    add(notes, "plain")
    assert titles(notes.list(q="%")[0]) == ["100% done"]
    assert titles(notes.list(q="_")[0]) == ["snake_case"]


def test_tag_order_is_kept(notes: PgNoteStore) -> None:
    note_id = add(notes, "t", "zeta", "alpha", "mid")
    assert notes.get(note_id).tags == ("zeta", "alpha", "mid")  # type: ignore[union-attr]


def test_replacing_tags_reuses_existing_tag_rows(
    notes: PgNoteStore, session: Session
) -> None:
    note_id = add(notes, "t", "a", "b")
    add(notes, "u", "b")
    # same tags, new order, plus one new tag: must not hit the (note_id, position) constraint
    assert notes.update(note_id, tags=["b", "a", "c"]).tags == ("b", "a", "c")
    # a, b, c: no duplicate tag rows
    assert session.scalar(select(func.count()).select_from(TagRow)) == 3


def test_deleting_a_note_removes_its_tag_links(
    notes: PgNoteStore, session: Session
) -> None:
    note_id = add(notes, "t", "a", "b")
    notes.delete(note_id)
    links = session.scalar(select(func.count()).select_from(NoteTagRow))
    assert links == 0  # ON DELETE CASCADE did it
