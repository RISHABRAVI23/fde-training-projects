import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

# Tests NEVER touch the real `notes` database: they use `notes_test` (emptied before each test).
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://app:app_dev_password@127.0.0.1:15432/notes_test",
)


def ticking_clock(start: datetime | None = None) -> Callable[[], datetime]:
    """A fake clock: each call returns one second later than the previous call."""
    now = start or datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)

    def clock() -> datetime:
        nonlocal now
        now += timedelta(seconds=1)
        return now

    return clock


def frozen_clock() -> Callable[[], datetime]:
    """A fake clock that never moves: everything gets the SAME timestamp (to test tie-breaking)."""
    fixed = datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)
    return lambda: fixed
