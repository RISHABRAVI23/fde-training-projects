"""Full-text search (PostgreSQL only): `list(q=...)` matches WORDS, ranks them, and highlights them.

What changed from the Week 1 search: it used to be a substring match (ILIKE '%q%'). Now:
- it matches whole words after stemming: "run" finds "running", but "mil" no longer finds "milk"
- filler words (the, and, a...) are ignored
- results are ranked: a title match beats a body match, then newest first
- each hit carries a `snippet` with the matched words wrapped in « »
The in-memory store keeps the simple substring search, so none of this is in the shared contract.
"""

import pytest
from notes_api.store import Note
from notes_api.store_pg import PgNoteStore, PgUserStore
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.helpers import ticking_clock


@pytest.fixture
def notes(session: Session) -> PgNoteStore:
    users = PgUserStore(session)
    users.create("rishab")
    users.create("priya")
    return PgNoteStore(session, clock=ticking_clock())


def add(
    store: PgNoteStore, title: str, *tags: str, body: str = "", author: str = "rishab"
) -> Note:
    return store.create(author=author, title=title, body=body, tags=tags)


def titles(page: list[Note]) -> list[str]:
    return [n.title for n in page]


# ---------- what matches ----------


def test_a_word_matches_other_forms_of_it(notes: PgNoteStore) -> None:
    """Both the note and the query are reduced to a root (stemming): "runs" and "running" are
    both `run`, though neither contains the other as text (a substring search finds nothing)."""
    add(notes, "Morning running club")
    add(notes, "Two cat", body="sleeping")
    add(notes, "unrelated")
    assert titles(notes.list(q="runs")[0]) == ["Morning running club"]
    assert titles(notes.list(q="cats")[0]) == ["Two cat"]
    assert titles(notes.list(q="sleeps")[0]) == ["Two cat"]  # the body counts too


def test_a_fragment_of_a_word_does_not_match(notes: PgNoteStore) -> None:
    """The deliberate change from the old substring search."""
    add(notes, "Buy milk")
    assert notes.list(q="mil") == ([], 0)
    assert notes.list(q="ilk") == ([], 0)


def test_case_does_not_matter(notes: PgNoteStore) -> None:
    add(notes, "Buy MILK")
    assert titles(notes.list(q="mIlK")[0]) == ["Buy MILK"]


def test_all_words_must_match(notes: PgNoteStore) -> None:
    add(notes, "milk and bread")
    add(notes, "milk only")
    assert titles(notes.list(q="milk bread")[0]) == ["milk and bread"]


def test_filler_words_are_ignored(notes: PgNoteStore) -> None:
    add(notes, "Buy milk")
    assert titles(notes.list(q="the milk")[0]) == ["Buy milk"]
    assert notes.list(q="the") == (
        [],
        0,
    )  # nothing left to search for: no match, no error


def test_a_quoted_phrase_must_appear_in_that_order(notes: PgNoteStore) -> None:
    add(notes, "fresh milk")
    add(notes, "milk is fresh")
    assert titles(notes.list(q='"fresh milk"')[0]) == ["fresh milk"]


def test_a_minus_excludes_a_word(notes: PgNoteStore) -> None:
    add(notes, "milk")
    add(notes, "oat milk")
    assert titles(notes.list(q="milk -oat")[0]) == ["milk"]


def test_a_blank_q_means_no_search(notes: PgNoteStore) -> None:
    add(notes, "a")
    add(notes, "b")
    assert notes.list(q="")[1] == 2
    assert notes.list(q="   ")[1] == 2


@pytest.mark.parametrize(
    "hostile",
    ["'; DROP TABLE notes; --", "& | ! ( ) :*", "<->", "\\", '"', "%", "a & | b"],
)
def test_any_user_input_is_safe(notes: PgNoteStore, hostile: str) -> None:
    add(notes, "plain")
    notes.list(q=hostile)  # must not raise: no syntax error, no injection
    assert notes.list()[1] == 1  # and the table is still there


# ---------- the search stays current ----------


def test_editing_a_note_updates_what_it_matches(notes: PgNoteStore) -> None:
    note = add(notes, "old title", body="old body")
    notes.update(note.id, expected_version=1, title="fresh", body="")
    assert titles(notes.list(q="fresh")[0]) == ["fresh"]
    assert notes.list(q="old") == ([], 0)


# ---------- ranking ----------


def test_a_title_match_beats_a_body_match_even_when_older(notes: PgNoteStore) -> None:
    add(notes, "milk run")  # older, word in the TITLE
    add(notes, "groceries", body="milk and eggs")  # newer, word in the body
    assert titles(notes.list(q="milk")[0]) == ["milk run", "groceries"]


def test_equally_good_matches_are_newest_first(notes: PgNoteStore) -> None:
    add(notes, "milk one")
    add(notes, "milk two")
    assert titles(notes.list(q="milk")[0]) == ["milk two", "milk one"]


def test_total_counts_every_match_not_just_the_page(notes: PgNoteStore) -> None:
    for i in range(5):
        add(notes, f"milk {i}")
    page, total = notes.list(q="milk", limit=2)
    assert (len(page), total) == (2, 5)


def test_other_filters_still_apply(notes: PgNoteStore) -> None:
    add(notes, "milk", "home", author="rishab")
    add(notes, "milk", "home", author="priya")
    add(notes, "milk", "work", author="rishab")
    page, total = notes.list(q="milk", tags=["home"], author="rishab")
    assert (total, page[0].author, page[0].tags) == (1, "rishab", ("home",))


# ---------- the snippet ----------


def test_a_hit_has_a_snippet_with_the_matched_words_marked(notes: PgNoteStore) -> None:
    add(notes, "groceries", body="eggs, bread and fresh milk from the market")
    (hit,), _ = notes.list(q="milk")
    assert hit.snippet is not None
    assert "«milk»" in hit.snippet


def test_a_title_only_match_still_gets_a_snippet(notes: PgNoteStore) -> None:
    add(notes, "milk")
    (hit,), _ = notes.list(q="milk")
    assert hit.snippet == "«milk»"


def test_the_snippet_is_plain_text_never_html(notes: PgNoteStore) -> None:
    """The markers are « », not <b>: a client that shows the snippet as text is safe, and one
    that renders HTML only has to escape it (the note's own text is untouched)."""
    add(notes, "x", body="<script>alert(1)</script> milk")
    (hit,), _ = notes.list(q="milk")
    assert hit.snippet is not None
    assert "<b>" not in hit.snippet and "</b>" not in hit.snippet


def test_without_a_search_there_is_no_snippet(notes: PgNoteStore) -> None:
    add(notes, "milk")
    (plain,), _ = notes.list()
    assert plain.snippet is None
    assert notes.get(plain.id).snippet is None  # type: ignore[union-attr]


def test_a_snippet_does_not_change_what_a_note_equals(notes: PgNoteStore) -> None:
    created = add(notes, "milk")
    (hit,), _ = notes.list(q="milk")
    assert hit == created  # equality ignores the snippet


# ---------- the index ----------


def test_the_search_can_use_its_gin_index(session: Session, notes: PgNoteStore) -> None:
    """On a tiny table Postgres prefers a plain scan, so forbid that and check the index is
    the one it picks: proof that it exists and matches how the query is written."""
    add(notes, "milk")
    session.execute(text("SET LOCAL enable_seqscan = off"))
    plan = "\n".join(
        row[0]
        for row in session.execute(
            text(
                "EXPLAIN SELECT id FROM notes "
                "WHERE search_vec @@ websearch_to_tsquery('english', 'milk')"
            )
        )
    )
    assert "notes_search_vec_idx" in plan
