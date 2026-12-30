"""Background jobs: the rules, with no SQL and no web code.

A job is a row that says "do this later": send an email, build an export. The API only writes the
row; a separate worker process (worker.py) claims it and does the work. Where the rows live is a
JobQueue (store_pg.py has the Postgres one).

Delivery is AT-LEAST-ONCE: if a worker dies mid-job, the job is handed out again, so a handler
may run twice for one job and must be safe to repeat (idempotent).
"""

import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

DEFAULT_MAX_ATTEMPTS = 5

# How long a worker may hold a job before others may take it. It must be longer than any handler
# should take, or a slow-but-alive worker gets its job stolen and the work runs twice.
DEFAULT_LEASE = timedelta(minutes=5)

RETRY_BASE = timedelta(seconds=5)
RETRY_CAP = timedelta(minutes=10)

# The kinds of job. The API writes them; job_handlers.py says what each one does.
SEND_SHARE_EMAIL = "send_share_email"
SEND_RESET_EMAIL = "send_reset_email"
BUILD_EXPORT = "build_export"
TAG_NOTE = "tag_note"
CLEANUP_TOKENS = "cleanup_tokens"
CLEANUP_JOBS = "cleanup_jobs"
MAINTAIN_AUDIT_LOG = "maintain_audit_log"

# The status values stored in the jobs table.
QUEUED = "queued"
RUNNING = "running"
DONE = "done"
DEAD = "dead"


@dataclass(frozen=True)
class Job:
    """A job as a worker sees it, right after claiming it."""

    id: uuid.UUID
    kind: str  # which handler runs it, e.g. "send_share_email"
    payload: dict[str, Any]  # what the handler needs: ids, not copies of data
    idempotency_key: str
    attempts: int  # counts THIS attempt: 1 on the first run
    max_attempts: int


# What runs a job: it gets the claimed job and returns normally (done) or raises (failed).
Handler = Callable[[Job], None]


class PermanentJobError(Exception):
    """Raised by a handler when trying again cannot help (say, a malformed email address).

    The job goes straight to 'dead' instead of using up its retries. Any OTHER exception is
    treated as temporary and retried.
    """


class JobQueue(Protocol):
    """Where jobs wait. Two transaction rules, both on purpose:

    - enqueue does NOT commit. The caller's own commit saves the job together with whatever
      change caused it (a share, a reset token), so the two happen together or not at all.
      This is the "transactional outbox".
    - claim, complete and fail commit at once: they are the worker's own steps.
    """

    def enqueue(
        self,
        *,
        kind: str,
        payload: dict[str, Any],
        idempotency_key: str,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        run_after: datetime | None = None,
    ) -> bool:
        """Add a job. False (and nothing added) if a job with this key already exists."""
        ...

    def claim(self, *, lease: timedelta = DEFAULT_LEASE) -> Job | None:
        """Take one job that is due, or None. Counts the attempt and starts the lease.

        A job still 'running' after its lease is handed out again: its worker is presumed dead.
        """
        ...

    def complete(self, job_id: uuid.UUID) -> None: ...

    def fail(
        self, job_id: uuid.UUID, error: str, *, retry_in: timedelta | None
    ) -> None:
        """Record the failure. retry_in=None means give up: the job becomes 'dead'."""
        ...


def retry_delay(
    attempts_made: int,
    *,
    base: timedelta = RETRY_BASE,
    cap: timedelta = RETRY_CAP,
    rng: Callable[[], float] = random.random,
) -> timedelta:
    """How long to wait before the next try: exponential backoff with full jitter.

    The ceiling doubles with every failed attempt (5 s, 10 s, 20 s ... up to the cap). The actual
    wait is a random point between zero and the ceiling, so many jobs that failed together (say,
    the mail server was down) do not all retry in the same second. `rng` returns a float in
    [0, 1); tests pass their own.
    """
    if attempts_made < 1:
        raise ValueError(
            "attempts_made counts attempts already made, so it is at least 1"
        )
    # clamp the exponent: 2 ** 100 times a timedelta would overflow long before the cap applies
    ceiling = min(cap, base * (1 << min(attempts_made - 1, 30)))
    return ceiling * rng()
