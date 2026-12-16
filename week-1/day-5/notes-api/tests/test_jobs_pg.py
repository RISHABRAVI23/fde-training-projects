"""The Postgres job queue (PgJobQueue) against the real notes_test database."""

import uuid
from datetime import timedelta

from notes_api.db import JobRow, make_session_factory
from notes_api.jobs import DEAD, DONE, QUEUED, RUNNING
from notes_api.store_pg import PgJobQueue
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from tests.helpers import MovableClock

LEASE = timedelta(minutes=5)


def make_queue(session: Session, clock: MovableClock) -> PgJobQueue:
    return PgJobQueue(session, clock=clock)


def add(queue: PgJobQueue, key: str, **kwargs: object) -> bool:
    """Enqueue a job and commit, the way a request's own commit would."""
    added = queue.enqueue(kind="demo", payload={"n": 1}, idempotency_key=key, **kwargs)  # type: ignore[arg-type]
    queue._session.commit()
    return added


def row(session: Session, key: str) -> JobRow:
    found = session.scalars(select(JobRow).where(JobRow.idempotency_key == key)).one()
    session.refresh(found)  # re-read: the queue changed it with UPDATE statements
    return found


# ---------- enqueue ----------


def test_enqueue_adds_a_queued_job(session: Session, clock: MovableClock) -> None:
    queue = make_queue(session, clock)
    assert add(queue, "a") is True
    job = row(session, "a")
    assert (job.kind, job.payload, job.status, job.attempts) == (
        "demo",
        {"n": 1},
        QUEUED,
        0,
    )


def test_the_same_key_twice_keeps_one_job(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    assert add(queue, "a") is True
    assert add(queue, "a") is False
    assert len(session.scalars(select(JobRow)).all()) == 1


def test_enqueue_does_not_commit_so_a_rollback_removes_the_job(
    session: Session, clock: MovableClock
) -> None:
    """The outbox promise: the job lives or dies with the caller's own transaction."""
    queue = make_queue(session, clock)
    queue.enqueue(kind="demo", payload={}, idempotency_key="a")
    session.rollback()  # the caller's change failed
    assert session.scalars(select(JobRow)).all() == []


# ---------- claim ----------


def test_claim_returns_the_job_and_counts_the_attempt(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    add(queue, "a")
    job = queue.claim()
    assert job is not None
    assert (job.kind, job.payload, job.attempts, job.max_attempts) == (
        "demo",
        {"n": 1},
        1,
        5,
    )
    assert row(session, "a").status == RUNNING


def test_claim_on_an_empty_queue_is_none(session: Session, clock: MovableClock) -> None:
    assert make_queue(session, clock).claim() is None


def test_a_claimed_job_is_not_handed_out_twice(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    add(queue, "a")
    assert queue.claim() is not None
    assert queue.claim() is None


def test_the_earliest_due_job_comes_first(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    add(queue, "late", run_after=clock() + timedelta(seconds=5))
    add(queue, "early", run_after=clock() - timedelta(seconds=5))
    clock.advance(seconds=10)
    first = queue.claim()
    assert first is not None and first.idempotency_key == "early"


def test_a_job_with_a_future_run_after_waits(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    add(queue, "later", run_after=clock() + timedelta(minutes=1))
    assert queue.claim() is None
    clock.advance(seconds=61)
    assert queue.claim() is not None


def test_skip_locked_passes_over_a_job_another_worker_is_claiming(
    engine: Engine, session: Session, clock: MovableClock
) -> None:
    """Two workers at once: B must take job 2 instead of waiting for A's lock on job 1."""
    queue = make_queue(session, clock)
    add(queue, "one", run_after=clock() - timedelta(seconds=2))
    add(queue, "two", run_after=clock() - timedelta(seconds=1))

    with make_session_factory(engine)() as other:
        # worker A is in the middle of claiming job 1: it holds the row lock, not yet committed
        a_lock = other.scalars(
            select(JobRow).where(JobRow.idempotency_key == "one").with_for_update()
        ).one()
        assert a_lock.idempotency_key == "one"

        taken = queue.claim()  # worker B

        other.rollback()  # A lets go
    assert taken is not None
    assert taken.idempotency_key == "two"


# ---------- the lease: a dead worker's job comes back ----------


def test_a_running_job_is_not_stolen_before_its_lease_ends(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    add(queue, "a")
    queue.claim(lease=LEASE)
    clock.advance(minutes=4)
    assert queue.claim(lease=LEASE) is None


def test_a_job_whose_lease_ran_out_is_handed_out_again(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    add(queue, "a")
    queue.claim(lease=LEASE)  # the worker takes it ... and is then killed
    clock.advance(minutes=6)
    again = queue.claim(lease=LEASE)
    assert again is not None
    assert again.attempts == 2  # the lost attempt still counts


# ---------- complete and fail ----------


def test_complete_marks_the_job_done_and_it_is_never_claimed_again(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    add(queue, "a")
    job = queue.claim()
    assert job is not None
    queue.complete(job.id)
    finished = row(session, "a")
    assert finished.status == DONE
    assert finished.finished_at is not None
    clock.advance(hours=1)
    assert queue.claim() is None


def test_fail_with_a_retry_requeues_the_job_for_later(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    add(queue, "a")
    job = queue.claim()
    assert job is not None
    queue.fail(job.id, "mail server down", retry_in=timedelta(seconds=30))
    failed = row(session, "a")
    assert (failed.status, failed.last_error) == (QUEUED, "mail server down")
    assert queue.claim() is None  # not yet
    clock.advance(seconds=31)
    retried = queue.claim()
    assert retried is not None and retried.attempts == 2


def test_fail_without_a_retry_kills_the_job(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    add(queue, "a")
    job = queue.claim()
    assert job is not None
    queue.fail(job.id, "bad address", retry_in=None)
    assert row(session, "a").status == DEAD
    clock.advance(days=1)
    assert queue.claim() is None


def test_a_very_long_error_is_cut_short(session: Session, clock: MovableClock) -> None:
    queue = make_queue(session, clock)
    add(queue, "a")
    job = queue.claim()
    assert job is not None
    queue.fail(job.id, "x" * 50_000, retry_in=None)
    error = row(session, "a").last_error
    assert error is not None and len(error) == 1000


def test_completing_an_unknown_job_changes_nothing(
    session: Session, clock: MovableClock
) -> None:
    queue = make_queue(session, clock)
    add(queue, "a")
    queue.complete(uuid.uuid4())
    assert row(session, "a").status == QUEUED
