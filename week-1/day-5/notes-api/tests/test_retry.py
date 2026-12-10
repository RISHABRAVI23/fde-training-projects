"""The capped retry for writes that collided with another transaction (deadlock / 40001).

Three layers are tested: the generic loop (with fakes), the Postgres predicate (against a REAL
deadlock), and the edit path (a collision forced into PgNoteStore.update).
"""

import logging
import threading

import pytest
from notes_api.retry import RetriesExhaustedError, run_with_retries
from notes_api.store import Note, VersionConflictError
from notes_api.store_pg import PgNoteStore, is_collision
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from tests.test_integration_pg import factory, new_note, run_together  # noqa: F401


class Collision(Exception):
    """Stands in for a retryable error."""


class Boom(Exception):
    """Stands in for any other error: must NOT be retried."""


def make_flaky(failures: int, result: str = "ok"):  # type: ignore[no-untyped-def]
    """An operation that raises Collision `failures` times, then returns `result`."""
    calls: list[int] = []

    def operation() -> str:
        calls.append(1)
        if len(calls) <= failures:
            raise Collision
        return result

    return operation, calls


def is_collision_fake(exc: Exception) -> bool:
    return isinstance(exc, Collision)


# ---------- the generic loop ----------


def test_success_on_the_first_try_runs_once_and_sleeps_never() -> None:
    operation, calls = make_flaky(0)
    sleeps: list[float] = []
    assert (
        run_with_retries(operation, is_retryable=is_collision_fake, sleep=sleeps.append)
        == "ok"
    )
    assert (len(calls), sleeps) == (1, [])


def test_a_collision_is_retried_until_it_works() -> None:
    operation, calls = make_flaky(2)
    sleeps: list[float] = []
    rollbacks: list[int] = []

    result = run_with_retries(
        operation,
        is_retryable=is_collision_fake,
        before_retry=lambda: rollbacks.append(1),
        sleep=sleeps.append,
    )

    assert result == "ok"
    assert (len(calls), len(sleeps), len(rollbacks)) == (3, 2, 2)


def test_it_gives_up_after_the_cap_and_says_so() -> None:
    operation, calls = make_flaky(99)
    with pytest.raises(RetriesExhaustedError) as given_up:
        run_with_retries(
            operation, is_retryable=is_collision_fake, attempts=3, sleep=lambda s: None
        )
    assert len(calls) == 3  # exactly the cap, never more
    assert isinstance(given_up.value.__cause__, Collision)  # the real reason is kept


def test_any_other_error_is_raised_at_once_without_retrying() -> None:
    calls: list[int] = []

    def operation() -> str:
        calls.append(1)
        raise Boom

    with pytest.raises(Boom):
        run_with_retries(
            operation, is_retryable=is_collision_fake, sleep=lambda s: None
        )
    assert len(calls) == 1


def test_each_retry_is_logged_and_so_is_giving_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    operation, _ = make_flaky(99)
    with (
        caplog.at_level(logging.WARNING, logger="notes_api.retry"),
        pytest.raises(RetriesExhaustedError),
    ):
        run_with_retries(
            operation,
            is_retryable=is_collision_fake,
            attempts=3,
            what="update note 7",
            sleep=lambda s: None,
        )
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 3  # 2 retries + the final "giving up"
    assert "attempt 1 of 3" in messages[0] and "update note 7" in messages[0]
    assert "giving up" in messages[2]


def test_the_cap_must_be_at_least_one() -> None:
    with pytest.raises(ValueError):
        run_with_retries(lambda: 1, is_retryable=is_collision_fake, attempts=0)


# ---------- the Postgres predicate, against a REAL deadlock ----------


def test_a_real_deadlock_is_recognised_as_a_collision(
    factory: "sessionmaker[Session]",  # noqa: F811
) -> None:
    first, second = new_note(factory), new_note(factory)
    both_hold_one = threading.Barrier(2, timeout=10)

    def lock(s: Session, note: Note) -> None:
        from notes_api.db import NoteRow

        s.execute(select(NoteRow.id).where(NoteRow.id == note.id).with_for_update())

    def worker(mine: Note, theirs: Note) -> DBAPIError | None:
        with factory() as s:
            s.execute(
                text("SET LOCAL deadlock_timeout = '100ms'")
            )  # don't wait a full second
            lock(s, mine)
            both_hold_one.wait()
            try:
                lock(s, theirs)  # each now waits for the other's row: a cycle
            except DBAPIError as e:
                return e
            return None

    results = run_together(lambda: worker(first, second), lambda: worker(second, first))

    victims = [r for r in results if r is not None]
    assert len(victims) == 1  # Postgres aborts exactly one of the two
    assert is_collision(victims[0])
    assert victims[0].orig.sqlstate == "40P01"  # type: ignore[union-attr]


def test_other_database_errors_are_not_collisions(engine: Engine) -> None:
    with engine.connect() as conn, pytest.raises(DBAPIError) as syntax_error:
        conn.execute(text("SELEC 1"))
    assert not is_collision(syntax_error.value)
    assert not is_collision(ValueError("not a database error at all"))


# ---------- the edit path ----------


def deadlock_error() -> DBAPIError:
    class FakeDeadlock(Exception):
        sqlstate = "40P01"

    return DBAPIError("UPDATE notes ...", {}, FakeDeadlock("deadlock detected"))


def collide_first(monkeypatch: pytest.MonkeyPatch, times: int) -> list[int]:
    """Make the first `times` runs of the store's update attempt fail with a deadlock."""
    real = PgNoteStore._update_once
    calls: list[int] = []

    def flaky(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(1)
        if len(calls) <= times:
            raise deadlock_error()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(PgNoteStore, "_update_once", flaky)
    return calls


def test_update_survives_two_collisions(
    factory: "sessionmaker[Session]",  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note = new_note(factory)
    calls = collide_first(monkeypatch, times=2)

    with factory() as s:
        updated = PgNoteStore(s).update(note.id, expected_version=1, title="new")

    assert (updated.title, updated.version, len(calls)) == ("new", 2, 3)


def test_update_gives_up_after_three_tries_and_changes_nothing(
    factory: "sessionmaker[Session]",  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note = new_note(factory)
    calls = collide_first(monkeypatch, times=99)

    with factory() as s, pytest.raises(RetriesExhaustedError):
        PgNoteStore(s).update(note.id, expected_version=1, title="new")

    assert len(calls) == 3
    with factory() as s:
        assert PgNoteStore(s).get(note.id) == note


def test_a_one_shot_tag_iterable_survives_a_retry(
    factory: "sessionmaker[Session]",  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A generator can be read only once: the second attempt must not see it empty."""
    note = new_note(factory, "old")
    collide_first(monkeypatch, times=1)

    with factory() as s:
        updated = PgNoteStore(s).update(
            note.id, expected_version=1, tags=(t for t in "ab")
        )

    assert updated.tags == ("a", "b")


def test_a_retry_re_checks_the_version(
    factory: "sessionmaker[Session]",  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deadlock victim retries from scratch. If the winner changed the note meanwhile, the
    retry must become a 412 (VersionConflictError), not blindly repeat the old write."""
    note = new_note(factory)
    real = PgNoteStore._update_once
    calls: list[int] = []

    def deadlock_then_someone_else_edits(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(1)
        if len(calls) == 1:
            with factory() as other:  # the winner of the deadlock commits its edit
                PgNoteStore(other).update(note.id, expected_version=1, title="winner")
            raise deadlock_error()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(PgNoteStore, "_update_once", deadlock_then_someone_else_edits)

    with factory() as s, pytest.raises(VersionConflictError):
        PgNoteStore(s).update(note.id, expected_version=1, title="loser")

    with factory() as s:
        found = PgNoteStore(s).get(note.id)
        assert found is not None and found.title == "winner"
