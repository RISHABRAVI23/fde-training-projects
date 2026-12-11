"""Integration tests: behaviour that only shows up with a real Postgres and MORE THAN ONE session.

The contract suite and test_store_pg.py each use one session, so they can't tell whether data
was really committed, whether a failed write leaves anything behind, or what happens when two
requests arrive together.
"""

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from notes_api.db import (
    Base,
    NoteRow,
    TagRow,
    include_in_migrations,
    make_session_factory,
)
from notes_api.store import Note, UsernameTakenError
from notes_api.store_pg import PgNoteStore, PgUserStore
from sqlalchemy import Engine, event, func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture
def factory(engine: Engine, session: Session) -> "sessionmaker[Session]":
    """Makes separate sessions on an empty database (`session` is what empties it)."""
    PgUserStore(session).create("rishab")  # commits, so other sessions can see the user
    return make_session_factory(engine)


def new_note(factory: "sessionmaker[Session]", *tags: str) -> Note:
    with factory() as s:
        return PgNoteStore(s).create(author="rishab", title="t", body="", tags=tags)


def run_together[T](first: Callable[[], T], second: Callable[[], T]) -> list[T]:
    """Run two calls in two threads, released at the same moment."""
    barrier = threading.Barrier(2, timeout=10)

    def go(call: Callable[[], T]) -> T:
        barrier.wait()
        return call()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(go, call) for call in (first, second)]
        return [future.result(timeout=30) for future in futures]


# ---------- the schema ----------


def test_migrations_match_the_models(engine: Engine) -> None:
    """Fails if a model was changed without writing a migration for it."""
    with engine.connect() as conn:
        # same filter as migrations/env.py: the monthly audit_log partitions are not model tables
        context = MigrationContext.configure(
            conn, opts={"include_object": include_in_migrations}
        )
        assert compare_metadata(context, Base.metadata) == []


# ---------- transactions ----------


def test_writes_are_visible_to_another_session(
    factory: "sessionmaker[Session]",
) -> None:
    note = new_note(factory, "a")
    with factory() as s:
        assert PgNoteStore(s).get(note.id) == note
    with factory() as s:
        PgNoteStore(s).update(note.id, expected_version=note.version, title="new")
    with factory() as s:
        found = PgNoteStore(s).get(note.id)
        assert found is not None and found.title == "new"
    with factory() as s:
        PgNoteStore(s).delete(note.id)
    with factory() as s:
        assert PgNoteStore(s).get(note.id) is None


def test_failed_create_leaves_nothing_behind(factory: "sessionmaker[Session]") -> None:
    with pytest.raises(IntegrityError):
        new_note(factory, "dup", "dup")  # breaks the note_tags primary key
    with factory() as s:
        assert s.scalar(select(func.count()).select_from(NoteRow)) == 0
        assert s.scalar(select(func.count()).select_from(TagRow)) == 0


def test_failed_update_keeps_the_old_note(factory: "sessionmaker[Session]") -> None:
    note = new_note(factory, "keep")
    with factory() as s, pytest.raises(IntegrityError):
        # the old tag links are deleted BEFORE the bad insert: the rollback must restore them
        PgNoteStore(s).update(
            note.id, expected_version=note.version, title="new", tags=["dup", "dup"]
        )
    with factory() as s:
        assert PgNoteStore(s).get(note.id) == note


# ---------- two requests at once ----------


def test_same_username_at_once_creates_only_one(
    factory: "sessionmaker[Session]",
) -> None:
    def register() -> str:
        with factory() as s:
            try:
                PgUserStore(s).create("priya")
            except UsernameTakenError:
                return "taken"
            return "created"

    assert sorted(run_together(register, register)) == ["created", "taken"]


def test_same_new_tag_at_once_both_succeed(factory: "sessionmaker[Session]") -> None:
    notes = run_together(
        lambda: new_note(factory, "fresh"), lambda: new_note(factory, "fresh")
    )
    assert [n.tags for n in notes] == [("fresh",), ("fresh",)]
    with factory() as s:
        assert s.scalar(select(func.count()).select_from(TagRow)) == 1


def test_new_tag_rows_are_inserted_in_sorted_order(
    factory: "sessionmaker[Session]", engine: Engine
) -> None:
    """Every transaction must create tag rows in the SAME order (A to Z), whatever order the
    caller listed them in. Otherwise two requests with the same new tags in opposite order
    ([x, y] and [y, x]) can each lock one tag and wait for the other: a deadlock.

    The real deadlock needs two transactions to interleave inside one tiny INSERT, which is too
    rare to reproduce in a test, so this checks the rule itself: the order of the INSERT."""
    inserted: list[list[object]] = []

    def spy(conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        if statement.startswith("INSERT INTO tags"):
            values = parameters.values() if isinstance(parameters, dict) else parameters
            inserted.append(list(values))

    event.listen(engine, "before_cursor_execute", spy)
    try:
        note = new_note(factory, "b", "c", "a")
    finally:
        event.remove(engine, "before_cursor_execute", spy)

    assert inserted == [["a", "b", "c"]]  # sorted for the INSERT...
    assert note.tags == ("b", "c", "a")  # ...but the note keeps the caller's order


def test_deleting_at_once_succeeds_only_once(
    factory: "sessionmaker[Session]",
) -> None:
    note = new_note(factory)

    def remove() -> bool:
        with factory() as s:
            return PgNoteStore(s).delete(note.id)

    assert sorted(run_together(remove, remove)) == [False, True]


def test_update_waits_for_a_locked_note(factory: "sessionmaker[Session]") -> None:
    note = new_note(factory)
    with factory() as holder, factory() as other:
        holder.execute(select(NoteRow).where(NoteRow.id == note.id).with_for_update())
        other.execute(text("SET LOCAL lock_timeout = '300ms'"))  # give up, don't hang
        # An update that changes nothing writes nothing, so only FOR UPDATE can make it wait.
        with pytest.raises(OperationalError, match="lock timeout"):
            PgNoteStore(other).update(note.id, expected_version=note.version)
