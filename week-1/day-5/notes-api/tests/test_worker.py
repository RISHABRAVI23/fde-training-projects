"""The worker: what happens to a job when its handler succeeds, fails or never answers."""

import asyncio
import threading
from collections.abc import Callable, Mapping
from datetime import timedelta

import pytest
from notes_api.db import JobRow, make_session_factory
from notes_api.jobs import DEAD, DONE, QUEUED, Handler, Job, PermanentJobError
from notes_api.store_pg import PgJobQueue
from notes_api.worker import process_one, run_worker
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from tests.helpers import MovableClock

LEASE = timedelta(minutes=5)


def ten_seconds_per_attempt(attempts: int) -> timedelta:
    """A fixed, readable backoff for tests (the real one is random)."""
    return timedelta(seconds=10 * attempts)


def add(
    session: Session, queue: PgJobQueue, key: str, *, max_attempts: int = 5
) -> None:
    queue.enqueue(
        kind="demo", payload={"n": 1}, idempotency_key=key, max_attempts=max_attempts
    )
    session.commit()  # what the request's own commit would do


def status_of(session: Session, key: str) -> str:
    return session.scalars(
        select(JobRow.status).where(JobRow.idempotency_key == key)
    ).one()


def error_of(session: Session, key: str) -> str | None:
    return session.scalars(
        select(JobRow.last_error).where(JobRow.idempotency_key == key)
    ).one()


@pytest.fixture
def queue(session: Session, clock: MovableClock) -> PgJobQueue:
    return PgJobQueue(session, clock=clock)


# ---------- process_one ----------


def test_an_idle_queue_returns_false(queue: PgJobQueue) -> None:
    assert process_one(queue, {}) is False


def test_a_successful_handler_completes_the_job(
    session: Session, queue: PgJobQueue
) -> None:
    add(session, queue, "a")
    seen: list[Job] = []
    assert process_one(queue, {"demo": seen.append}) is True
    assert [(job.kind, job.payload, job.attempts) for job in seen] == [
        ("demo", {"n": 1}, 1)
    ]
    assert status_of(session, "a") == DONE


def test_a_failing_handler_requeues_the_job_with_a_delay(
    session: Session, queue: PgJobQueue, clock: MovableClock
) -> None:
    add(session, queue, "a")

    def broken(job: Job) -> None:
        raise ConnectionError("mail server down")

    process_one(queue, {"demo": broken}, delay=ten_seconds_per_attempt)
    assert status_of(session, "a") == QUEUED
    assert error_of(session, "a") == "ConnectionError: mail server down"
    assert queue.claim() is None  # the 10 s have not passed
    clock.advance(seconds=11)
    retry = queue.claim()
    assert retry is not None and retry.attempts == 2


def test_the_job_dies_after_its_last_attempt(
    session: Session, queue: PgJobQueue, clock: MovableClock
) -> None:
    add(session, queue, "a", max_attempts=3)
    calls: list[int] = []

    def broken(job: Job) -> None:
        calls.append(job.attempts)
        raise ConnectionError("still down")

    for _ in range(
        5
    ):  # more rounds than attempts: the extra ones must find nothing to do
        process_one(queue, {"demo": broken}, delay=ten_seconds_per_attempt)
        clock.advance(minutes=1)
    assert calls == [1, 2, 3]
    assert status_of(session, "a") == DEAD


def test_a_permanent_error_skips_the_retries(
    session: Session, queue: PgJobQueue
) -> None:
    add(session, queue, "a")

    def bad_address(job: Job) -> None:
        raise PermanentJobError("not an email address")

    process_one(queue, {"demo": bad_address})
    assert status_of(session, "a") == DEAD
    assert error_of(session, "a") == "PermanentJobError: not an email address"


def test_an_unknown_kind_is_retried_not_killed(
    session: Session, queue: PgJobQueue
) -> None:
    """A newer API may enqueue a kind an older worker doesn't know yet (a rolling deploy)."""
    add(session, queue, "a")
    process_one(queue, {}, delay=ten_seconds_per_attempt)
    assert status_of(session, "a") == QUEUED
    assert "no handler for job kind 'demo'" in (error_of(session, "a") or "")


def test_a_job_that_keeps_killing_its_worker_is_given_up_on(
    session: Session, queue: PgJobQueue, clock: MovableClock
) -> None:
    add(session, queue, "a", max_attempts=2)
    for _ in range(2):  # two workers take it and die without reporting back
        assert queue.claim(lease=LEASE) is not None
        clock.advance(minutes=6)
    ran: list[Job] = []

    process_one(queue, {"demo": ran.append})  # the third claim
    assert ran == []  # not run a third time
    assert status_of(session, "a") == DEAD


def test_a_handler_that_breaks_the_database_session_still_gets_recorded(
    session: Session, queue: PgJobQueue
) -> None:
    add(session, queue, "a")

    def breaks_the_session(job: Job) -> None:
        session.execute(text("SELECT * FROM table_that_does_not_exist"))

    process_one(queue, {"demo": breaks_the_session}, delay=ten_seconds_per_attempt)
    assert status_of(session, "a") == QUEUED
    assert "table_that_does_not_exist" in (error_of(session, "a") or "")


# ---------- run_worker (asyncio) ----------


async def wait_until(condition: Callable[[], bool], seconds: float = 5.0) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.02)


def test_several_consumers_finish_every_job_once(
    engine: Engine, session: Session, queue: PgJobQueue
) -> None:
    for number in range(12):
        add(session, queue, f"job-{number}")
    ran: list[str] = []
    lock = threading.Lock()

    def record(job: Job) -> None:
        with lock:
            ran.append(job.idempotency_key)

    async def scenario() -> None:
        stopping = asyncio.Event()
        worker = asyncio.create_task(
            run_worker(
                make_session_factory(engine),
                lambda s: {"demo": record},
                stopping,
                concurrency=4,
                poll_interval=0.05,
            )
        )
        await wait_until(lambda: len(ran) >= 12)
        stopping.set()
        await asyncio.wait_for(worker, 5)

    asyncio.run(scenario())
    assert sorted(ran) == sorted(f"job-{n}" for n in range(12))  # each exactly once
    done = session.scalars(select(JobRow.status)).all()
    assert set(done) == {DONE}


def test_stopping_lets_the_running_job_finish_and_takes_no_new_one(
    engine: Engine, session: Session, queue: PgJobQueue
) -> None:
    add(session, queue, "first")
    add(session, queue, "second")
    started = threading.Event()
    release = threading.Event()

    def slow(job: Job) -> None:
        started.set()
        release.wait(timeout=10)

    async def scenario() -> bool:
        stopping = asyncio.Event()
        worker = asyncio.create_task(
            run_worker(
                make_session_factory(engine),
                lambda s: {"demo": slow},
                stopping,
                concurrency=1,
                poll_interval=0.05,
            )
        )
        await wait_until(started.is_set)
        stopping.set()  # SIGTERM arrives while the job is running
        await asyncio.sleep(0.3)
        still_waiting_for_the_job = not worker.done()
        release.set()  # the job finishes
        await asyncio.wait_for(worker, 5)
        return still_waiting_for_the_job

    assert asyncio.run(scenario()) is True
    assert status_of(session, "first") == DONE
    assert status_of(session, "second") == QUEUED  # never started


def test_a_database_error_does_not_kill_the_consumer(
    engine: Engine, session: Session, queue: PgJobQueue
) -> None:
    add(session, queue, "a")
    real_factory = make_session_factory(engine)
    attempts: list[int] = []

    def flaky_factory() -> Session:
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError("database is down")
        fresh: Session = real_factory()
        return fresh

    ran: list[Job] = []
    handlers: Mapping[str, Handler] = {"demo": ran.append}

    async def scenario() -> None:
        stopping = asyncio.Event()
        worker = asyncio.create_task(
            run_worker(
                flaky_factory,
                lambda s: handlers,
                stopping,
                concurrency=1,
                poll_interval=0.05,
            )
        )
        await wait_until(lambda: len(ran) == 1)
        stopping.set()
        await asyncio.wait_for(worker, 5)

    asyncio.run(scenario())
    assert len(attempts) >= 2  # the first call failed, a later one worked
    assert status_of(session, "a") == DONE
