"""The NoteRepo contract: every test here runs once against EACH implementation.

The promises are written out in week-2/day-1/note-repo-contract.md.
The "postgres" runs need the notes_test database; the "memory" runs need nothing.
"""

import uuid
from typing import Protocol

import pytest
from notes_api.store import (
    Clock,
    IdFactory,
    Note,
    NoteRepo,
    NoteStore,
    Share,
    VersionConflictError,
)
from notes_api.store_pg import PgNoteStore, PgUserStore

from tests.helpers import frozen_clock, ticking_clock


class MakeRepo(Protocol):
    def __call__(
        self, clock: Clock | None = None, new_id: IdFactory = uuid.uuid7
    ) -> NoteRepo: ...


@pytest.fixture(params=["memory", "postgres"])
def make_repo(request: pytest.FixtureRequest) -> MakeRepo:
    """Builds an empty repo in which the users "rishab", "priya" and "sam" exist."""
    kind: str = request.param

    def make(clock: Clock | None = None, new_id: IdFactory = uuid.uuid7) -> NoteRepo:
        clock = clock or ticking_clock()
        if kind == "memory":
            return NoteStore(clock=clock, new_id=new_id)
        # asked for here, not as a parameter, so memory runs never touch the database
        session = request.getfixturevalue("session")
        users = PgUserStore(session)
        users.create("rishab")
        users.create("priya")
        users.create("sam")
        return PgNoteStore(session, clock=clock, new_id=new_id)

    return make


@pytest.fixture
def repo(make_repo: MakeRepo) -> NoteRepo:
    return make_repo()


def add(
    repo: NoteRepo,
    title: str = "t",
    *tags: str,
    body: str = "",
    author: str = "rishab",
) -> Note:
    return repo.create(author=author, title=title, body=body, tags=tags)


def titles(page: list[Note]) -> list[str]:
    return [n.title for n in page]


# ---------- create ----------


def test_create_returns_the_given_values(repo: NoteRepo) -> None:
    note = repo.create(author="priya", title="T", body="B", tags=["x"])
    assert (note.author, note.title, note.body, note.tags) == (
        "priya",
        "T",
        "B",
        ("x",),
    )
    assert note.created_at == note.updated_at
    assert repo.get(note.id) == note


def test_create_gives_each_note_its_own_id(repo: NoteRepo) -> None:
    assert add(repo).id != add(repo).id


@pytest.mark.parametrize("tags", [[], ["b", "a"]])
def test_create_keeps_tags_in_the_given_order(repo: NoteRepo, tags: list[str]) -> None:
    note = repo.create(author="rishab", title="t", body="", tags=tags)
    assert note.tags == tuple(tags)
    assert repo.get(note.id) == note


def test_create_accepts_a_one_shot_iterable_of_tags(repo: NoteRepo) -> None:
    note = repo.create(author="rishab", title="t", body="", tags=(t for t in "ab"))
    assert note.tags == ("a", "b")


# ---------- get ----------


def test_get_returns_the_requested_note_and_changes_nothing(repo: NoteRepo) -> None:
    first, second = add(repo, "first"), add(repo, "second")
    assert repo.get(first.id) == first
    assert repo.get(first.id) == first
    assert repo.get(second.id) == second


def test_get_unknown_id_is_none(repo: NoteRepo) -> None:
    add(repo)
    assert repo.get(uuid.uuid4()) is None


# ---------- delete ----------


def test_delete_removes_only_that_note(repo: NoteRepo) -> None:
    doomed, kept = add(repo, "doomed", "shared"), add(repo, "kept", "shared")
    assert repo.delete(doomed.id) is True
    assert repo.get(doomed.id) is None
    assert repo.list() == ([kept], 1)
    assert repo.delete(doomed.id) is False


def test_delete_unknown_id_is_false(repo: NoteRepo) -> None:
    kept = add(repo)
    assert repo.delete(uuid.uuid4()) is False
    assert repo.list() == ([kept], 1)


# ---------- update ----------


@pytest.mark.parametrize(
    ("title", "body", "tags"),
    [("new", None, None), (None, "new", None), (None, "", None), (None, None, ["z"])],
)
def test_update_changes_only_the_sent_field(
    repo: NoteRepo, title: str | None, body: str | None, tags: list[str] | None
) -> None:
    original, other = add(repo, "old", "a", body="old"), add(repo, "other")
    updated = repo.update(
        original.id,
        expected_version=original.version,
        title=title,
        body=body,
        tags=tags,
    )
    assert updated.title == (original.title if title is None else title)
    assert updated.body == (original.body if body is None else body)
    assert updated.tags == (original.tags if tags is None else tuple(tags))
    assert (updated.id, updated.author) == (original.id, original.author)
    assert updated.created_at == original.created_at
    assert updated.updated_at > original.updated_at
    assert repo.get(original.id) == updated
    assert repo.get(other.id) == other


def test_update_without_a_real_change_changes_nothing(repo: NoteRepo) -> None:
    original = add(repo, "same", "a", body="b")
    assert repo.update(original.id, expected_version=original.version) == original
    assert (
        repo.update(
            original.id,
            expected_version=original.version,
            title="same",
            body="b",
            tags=["a"],
        )
        == original
    )
    assert repo.get(original.id) == original


@pytest.mark.parametrize("tags", [[], ["b", "a"]])
def test_update_replaces_or_reorders_tags(repo: NoteRepo, tags: list[str]) -> None:
    original = add(repo, "t", "a", "b")
    updated = repo.update(original.id, expected_version=original.version, tags=tags)
    assert updated.tags == tuple(tags)
    assert updated.updated_at > original.updated_at
    assert repo.get(original.id) == updated


def test_update_accepts_a_one_shot_iterable_of_tags(repo: NoteRepo) -> None:
    original = add(repo, "t", "x")
    updated = repo.update(
        original.id, expected_version=original.version, tags=(t for t in "ab")
    )
    assert updated.tags == ("a", "b")
    assert repo.get(original.id) == updated


def test_update_unknown_id_raises_and_creates_nothing(repo: NoteRepo) -> None:
    with pytest.raises(KeyError):
        repo.update(uuid.uuid4(), expected_version=1, title="x")
    assert repo.list() == ([], 0)


# ---------- update: versions (optimistic concurrency) ----------


def test_a_new_note_is_version_1(repo: NoteRepo) -> None:
    assert add(repo).version == 1


def test_a_real_update_raises_the_version_by_one(repo: NoteRepo) -> None:
    original = add(repo)
    first = repo.update(original.id, expected_version=1, title="a")
    second = repo.update(original.id, expected_version=2, title="b")
    assert (first.version, second.version) == (2, 3)
    assert repo.get(original.id) == second


def test_an_update_that_changes_nothing_keeps_the_version(repo: NoteRepo) -> None:
    original = add(repo, "same")
    assert repo.update(original.id, expected_version=1, title="same").version == 1
    assert repo.update(original.id, expected_version=1).version == 1


def test_a_stale_version_is_refused_and_changes_nothing(repo: NoteRepo) -> None:
    original = add(repo, "old")
    current = repo.update(
        original.id, expected_version=1, title="first"
    )  # now version 2

    with pytest.raises(VersionConflictError) as refused:
        repo.update(original.id, expected_version=1, title="second")

    assert (refused.value.expected, refused.value.current) == (1, 2)
    assert repo.get(original.id) == current  # the first edit survived


def test_a_wrong_version_is_refused_even_when_nothing_would_change(
    repo: NoteRepo,
) -> None:
    original = add(repo, "same")
    with pytest.raises(VersionConflictError):
        repo.update(original.id, expected_version=99)  # no fields: still refused
    with pytest.raises(VersionConflictError):
        repo.update(
            original.id, expected_version=99, title="same"
        )  # same value: still refused
    assert repo.get(original.id) == original


def test_a_missing_note_is_not_found_before_the_version_is_checked(
    repo: NoteRepo,
) -> None:
    with pytest.raises(KeyError):  # KeyError, NOT VersionConflictError
        repo.update(uuid.uuid4(), expected_version=99, title="x")


# ---------- list ----------


def test_list_empty_repo(repo: NoteRepo) -> None:
    assert repo.list() == ([], 0)


def test_list_is_newest_first_and_paginated(repo: NoteRepo) -> None:
    for i in range(5):
        add(repo, f"n{i}")
    assert titles(repo.list()[0]) == ["n4", "n3", "n2", "n1", "n0"]
    page, total = repo.list(offset=1, limit=2)
    assert (titles(page), total) == (["n3", "n2"], 5)
    assert repo.list(offset=50) == ([], 5)


@pytest.mark.parametrize("tags", [(), ("a",)])
def test_list_breaks_ties_by_id_descending(
    make_repo: MakeRepo, tags: tuple[str, ...]
) -> None:
    ids = iter(uuid.UUID(int=i) for i in [5, 9, 1])
    repo = make_repo(clock=frozen_clock(), new_id=lambda: next(ids))
    for title in ["id5", "id9", "id1"]:
        add(repo, title, "a")
    assert titles(repo.list(tags=tags)[0]) == ["id9", "id5", "id1"]


def test_list_author_matches_whole_name_ignoring_case(repo: NoteRepo) -> None:
    add(repo, "mine", author="rishab")
    add(repo, "theirs", author="priya")
    assert titles(repo.list(author="RISHAB")[0]) == ["mine"]
    assert repo.list(author="rish") == ([], 0)


def test_list_q_matches_title_or_body_ignoring_case(repo: NoteRepo) -> None:
    """Only WHICH notes match is promised here, not their order or how loosely words match:
    Postgres ranks (title before body) and stems words, the in-memory repo does neither.
    The Postgres search rules live in test_search_pg.py."""
    add(repo, "Buy MILK")
    add(repo, "groceries", body="milk and eggs")
    add(repo, "unrelated")
    page, total = repo.list(q="Milk")
    assert (sorted(titles(page)), total) == (["Buy MILK", "groceries"], 2)


def test_list_tags_match_any_and_rank_by_match_count(repo: NoteRepo) -> None:
    add(repo, "both", "work", "urgent")
    add(repo, "one", "work")
    add(repo, "none", "home")
    page, total = repo.list(tags=["WORK", "work", "Urgent"])
    assert (titles(page), total) == (["both", "one"], 2)
    assert repo.list(tags=["missing"]) == ([], 0)


def test_list_filters_must_all_match(repo: NoteRepo) -> None:
    add(repo, "milk", "home", author="rishab")
    add(repo, "milk", "home", author="priya")
    add(repo, "milk", "work", author="rishab")
    add(repo, "bread", "home", author="rishab")
    page, total = repo.list(q="milk", tags=["home"], author="rishab")
    assert total == 1
    assert (page[0].title, page[0].author, page[0].tags) == (
        "milk",
        "rishab",
        ("home",),
    )


# ---------- shares ----------


def test_a_new_note_has_no_shares(repo: NoteRepo) -> None:
    note = add(repo)
    assert repo.share_role(note.id, "priya") is None
    assert repo.list_shares(note.id) == []


def test_put_share_adds_then_changes_the_role(repo: NoteRepo) -> None:
    note = add(repo)
    repo.put_share(note.id, "priya", "viewer")
    assert repo.share_role(note.id, "priya") == "viewer"
    repo.put_share(note.id, "priya", "editor")  # same user again: role changes
    assert repo.share_role(note.id, "priya") == "editor"
    assert repo.list_shares(note.id) == [Share("priya", "editor")]


def test_list_shares_is_sorted_by_username(repo: NoteRepo) -> None:
    note = add(repo)
    repo.put_share(note.id, "sam", "viewer")
    repo.put_share(note.id, "priya", "editor")
    assert repo.list_shares(note.id) == [
        Share("priya", "editor"),
        Share("sam", "viewer"),
    ]


def test_shares_belong_to_one_note(repo: NoteRepo) -> None:
    shared, other = add(repo, "shared"), add(repo, "other")
    repo.put_share(shared.id, "priya", "viewer")
    assert repo.share_role(other.id, "priya") is None


def test_delete_share_reports_whether_there_was_one(repo: NoteRepo) -> None:
    note = add(repo)
    repo.put_share(note.id, "priya", "viewer")
    assert repo.delete_share(note.id, "priya") is True
    assert repo.share_role(note.id, "priya") is None
    assert repo.delete_share(note.id, "priya") is False


def test_deleting_a_note_removes_its_shares(repo: NoteRepo) -> None:
    note = add(repo)
    repo.put_share(note.id, "priya", "viewer")
    repo.delete(note.id)
    assert repo.list_shares(note.id) == []
    assert repo.list(visible_to="priya") == ([], 0)


def test_list_visible_to_is_own_notes_plus_shared_ones(repo: NoteRepo) -> None:
    add(repo, "rishab private", author="rishab")
    shared = add(repo, "rishab shared", author="rishab")
    add(repo, "priya own", author="priya")
    add(repo, "sam private", author="sam")
    repo.put_share(shared.id, "priya", "viewer")

    page, total = repo.list(visible_to="priya")
    assert (titles(page), total) == (["priya own", "rishab shared"], 2)
    assert titles(repo.list(visible_to="sam")[0]) == ["sam private"]


def test_list_visible_to_combines_with_other_filters(repo: NoteRepo) -> None:
    shared = add(repo, "milk", author="rishab")
    add(repo, "milk", author="priya")
    add(repo, "milk", author="sam")  # not visible to priya
    repo.put_share(shared.id, "priya", "editor")
    page, total = repo.list(visible_to="priya", author="rishab", q="milk")
    assert (titles(page), total) == (["milk"], 1)
    assert page[0].author == "rishab"
