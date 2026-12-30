"""The worker: claims jobs from the queue and runs their handlers.  Run with:

    python -m notes_api.worker

Two layers, on purpose:
- process_one(): claim ONE job, run its handler, record the outcome. Plain synchronous code, so
  tests call it directly.
- run_worker(): asyncio decides WHEN to call it: N consumers side by side, each doing the blocking
  work in a thread (database and email calls would otherwise freeze the event loop), idle ones
  waiting a moment between polls, all stopping cleanly when asked.

Delivery is at-least-once (see jobs.py): handlers must be safe to run twice for one job.
There is deliberately NO per-job timeout here. A thread cannot be killed, so a timeout would only
stop us waiting while the work carried on, and the job could then run twice at once. The lease
(jobs.DEFAULT_LEASE) is the real protection: handlers must finish well inside it and set their own
network timeouts.
"""

import asyncio
import logging
import os
import signal
from collections.abc import Callable, Mapping
from datetime import timedelta

from sqlalchemy.orm import Session

from notes_api import request_id
from notes_api.db import make_engine, make_session_factory
from notes_api.exports import export_dir
from notes_api.job_handlers import (
    email_handlers,
    export_handlers,
    maintenance_handlers,
    tagging_handlers,
)
from notes_api.jobs import Handler, Job, JobQueue, PermanentJobError, retry_delay
from notes_api.mailer import mailer_from_env
from notes_api.maintenance import audit_retention_from_env
from notes_api.model_settings import load_tagging_settings
from notes_api.prompts import load_prompt
from notes_api.security import now
from notes_api.store_pg import PgJobQueue
from notes_api.tagging import TAGGING_PROMPT, ModelTagger

log = logging.getLogger("notes_api.worker")

# Handlers are built per job from that job's database session, so they can read and write the
# database. (A session must not be shared between threads, so each call gets a fresh one.)
HandlersFor = Callable[[Session], Mapping[str, Handler]]
SessionFactory = Callable[[], Session]  # what sessionmaker(...) is


def default_handlers(session: Session) -> Mapping[str, Handler]:
    """Every kind of job this worker knows how to run."""
    model = load_tagging_settings()
    tagger = ModelTagger(model, load_prompt(TAGGING_PROMPT)) if model else None
    return {
        **email_handlers(session, mailer_from_env(), now),
        **export_handlers(session, export_dir(), now),
        **tagging_handlers(session, tagger, now),
        **maintenance_handlers(session, now, audit_retention_from_env()),
    }


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def process_one(
    queue: JobQueue,
    handlers: Mapping[str, Handler],
    *,
    delay: Callable[[int], timedelta] = retry_delay,
) -> bool:
    """Claim one due job and run it. True if there was a job, False if the queue was idle.

    Never raises because of a handler: whatever the handler does, the outcome is recorded.
    (A failure of the database itself still raises: nothing could be recorded.)
    """
    job = queue.claim()
    if job is None:
        return False
    # Log lines from here on carry the id of the request that caused the job.
    with request_id.bound(job.payload.get("request_id")):
        _run_claimed(queue, handlers, job, delay)
    return True


def _run_claimed(
    queue: JobQueue,
    handlers: Mapping[str, Handler],
    job: Job,
    delay: Callable[[int], timedelta],
) -> None:
    if job.attempts > job.max_attempts:
        # Every earlier attempt began and never reported back: the worker died each time. This
        # job probably kills workers, so stop handing it out.
        log.error(
            "job %s (%s): giving up, it keeps crashing its worker", job.id, job.kind
        )
        queue.fail(
            job.id, "gave up: every attempt ended without an answer", retry_in=None
        )
        return

    log.info(
        "job %s (%s): attempt %d of %d",
        job.id,
        job.kind,
        job.attempts,
        job.max_attempts,
    )
    try:
        handler = handlers.get(job.kind)
        if handler is None:
            # Temporary on purpose: during a rolling deploy the API may enqueue a kind that this
            # older worker doesn't know yet. Retrying lets a newer worker pick it up.
            raise LookupError(f"no handler for job kind {job.kind!r}")
        handler(job)
    except PermanentJobError as exc:
        log.warning("job %s (%s): failed for good: %s", job.id, job.kind, exc)
        queue.fail(job.id, _describe(exc), retry_in=None)
    except Exception as exc:
        out_of_attempts = job.attempts >= job.max_attempts
        retry_in = None if out_of_attempts else delay(job.attempts)
        log.warning(
            "job %s (%s): attempt %d failed, %s",
            job.id,
            job.kind,
            job.attempts,
            "giving up" if out_of_attempts else f"retrying in {retry_in}",
            exc_info=True,
        )
        queue.fail(job.id, _describe(exc), retry_in=retry_in)
    else:
        queue.complete(job.id)
        log.info("job %s (%s): done", job.id, job.kind)


def _work_once(session_factory: SessionFactory, handlers_for: HandlersFor) -> bool:
    """One claim-and-run, with its own database session. Runs in a worker thread."""
    with session_factory() as session:
        return process_one(PgJobQueue(session), handlers_for(session))


async def _consume(
    name: str,
    session_factory: SessionFactory,
    handlers_for: HandlersFor,
    stopping: asyncio.Event,
    poll_interval: float,
) -> None:
    while not stopping.is_set():
        try:
            worked = await asyncio.to_thread(_work_once, session_factory, handlers_for)
        except Exception:
            # e.g. the database is down. Dying would take every consumer with it (TaskGroup),
            # so log it and try again after a pause.
            log.exception("%s: could not process a job, will try again", name)
            worked = False
        if worked:
            continue  # there may be more waiting: don't sleep
        # Idle (or just failed): wait a moment, but wake at once if shutdown starts.
        try:
            async with asyncio.timeout(poll_interval):
                await stopping.wait()
        except TimeoutError:
            pass
    log.info("%s: stopped", name)


async def run_worker(
    session_factory: SessionFactory,
    handlers_for: HandlersFor,
    stopping: asyncio.Event,
    *,
    concurrency: int = 4,
    poll_interval: float = 1.0,
) -> None:
    """Run `concurrency` consumers until `stopping` is set.

    A consumer that is in the middle of a job finishes it before stopping, and takes no new one:
    that is the graceful shutdown. This function returns when every consumer has stopped.
    """
    async with asyncio.TaskGroup() as group:
        for number in range(1, concurrency + 1):
            group.create_task(
                _consume(
                    f"consumer-{number}",
                    session_factory,
                    handlers_for,
                    stopping,
                    poll_interval,
                )
            )


def _env_number(name: str, default: float, *, minimum: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a number, got {raw!r}") from None
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}, got {value}")
    return value


async def main() -> None:
    concurrency = int(_env_number("WORKER_CONCURRENCY", 4, minimum=1))
    poll_interval = _env_number("WORKER_POLL_SECONDS", 1.0, minimum=0.05)
    session_factory = make_session_factory(
        make_engine()
    )  # fails loudly if DATABASE_URL is unset
    export_dir()  # likewise for EXPORT_DIR (and it creates the folder)
    mailer_from_env()  # and for a bad MAIL_PORT
    audit_retention_from_env()  # and for a bad AUDIT_RETENTION_MONTHS
    load_tagging_settings()  # and for tagging without a model

    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    # signal.signal (not loop.add_signal_handler) works on Windows too. A signal handler runs in
    # the main thread between instructions, so hand the real work to the event loop safely.
    previous = {
        sig: signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stopping.set))
        for sig in (signal.SIGINT, signal.SIGTERM)
    }
    log.info(
        "worker started: %d consumers, polling every %s s", concurrency, poll_interval
    )
    try:
        await run_worker(
            session_factory,
            default_handlers,
            stopping,
            concurrency=concurrency,
            poll_interval=poll_interval,
        )
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)  # put the old handlers back
    log.info("worker stopped")


if __name__ == "__main__":
    request_id.install_log_field()
    logging.basicConfig(level=logging.INFO, format=request_id.LOG_FORMAT)
    asyncio.run(main())
