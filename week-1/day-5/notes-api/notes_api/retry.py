"""Run an operation again when it failed only because it collided with another transaction.

Deadlocks (SQLSTATE 40P01) and serialization failures (40001) are not bugs in the caller: Postgres
aborted this transaction so the other one could finish. Doing the whole thing again, from the
start, usually works. This module is the loop. It knows nothing about databases: the caller says
which errors count (`is_retryable`) and what to clean up before trying again (`before_retry`).

Rules that keep retrying safe:
- Retry the WHOLE operation, never one statement: the decision was made from the first read.
- A cap (default 3 attempts): a transaction that keeps colliding is reported, not looped on.
- A short random pause between attempts, so the colliding requests don't collide again in step.
- Every retry and the final give-up is logged, so contention shows up in the logs.
"""

import logging
import random
import time
from collections.abc import Callable

log = logging.getLogger("notes_api.retry")

DEFAULT_ATTEMPTS = 3
MAX_PAUSE_SECONDS = (
    0.05  # the random pause grows with the attempt number, up to this x attempt
)


class RetriesExhaustedError(Exception):
    """Every attempt collided with another transaction. The original error is `__cause__`."""

    def __init__(self, what: str, attempts: int) -> None:
        super().__init__(f"{what}: still colliding after {attempts} attempts")
        self.attempts = attempts


def run_with_retries[T](
    operation: Callable[[], T],
    *,
    is_retryable: Callable[[Exception], bool],
    before_retry: Callable[[], None] = lambda: None,
    attempts: int = DEFAULT_ATTEMPTS,
    what: str = "operation",
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Call `operation()`; if it raises a retryable error, clean up and try again.

    - is_retryable(error): True for the errors worth another try; anything else is raised at once.
    - before_retry(): runs before each new attempt (for a database session: roll back).
    - Raises RetriesExhaustedError (caused by the last error) after `attempts` failed tries.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except Exception as error:
            if not is_retryable(error):
                raise
            if attempt == attempts:
                log.error("%s: giving up after %d attempts (%s)", what, attempts, error)
                raise RetriesExhaustedError(what, attempts) from error
            log.warning(
                "%s: collided with another transaction, retrying (attempt %d of %d): %s",
                what,
                attempt,
                attempts,
                error,
            )
            before_retry()
            sleep(random.uniform(0, MAX_PAUSE_SECONDS * attempt))
    raise AssertionError("unreachable")  # the loop always returns or raises
