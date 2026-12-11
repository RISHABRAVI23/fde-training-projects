import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from notes_api.mailer import LogMailer

# Tests NEVER touch the real `notes` database: they use `notes_test` (emptied before each test).
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://app:app_dev_password@127.0.0.1:15432/notes_test",
)

# Redis database number 15: tests empty it, so it must not be the one the app uses (0).
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")

# A test-only signing key (never used outside tests). 32+ characters, as the app requires.
TEST_JWT_SECRET = "test-only-secret-never-use-in-production-0123456789"
TEST_PASSWORD = "correct horse battery staple"


def ticking_clock(start: datetime | None = None) -> Callable[[], datetime]:
    """A fake clock: each call returns one second later than the previous call."""
    now = start or datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)

    def clock() -> datetime:
        nonlocal now
        now += timedelta(seconds=1)
        return now

    return clock


class MovableClock:
    """A fake clock that stands still until a test moves it: clock.advance(seconds=31)."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


def frozen_clock() -> Callable[[], datetime]:
    """A fake clock that never moves: everything gets the SAME timestamp (to test tie-breaking)."""
    fixed = datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)
    return lambda: fixed


class RecordingMailer(LogMailer):
    """The real dev mailer (it still writes the log line), plus a list tests can read."""

    def __init__(self) -> None:
        super().__init__("http://testserver")
        self.sent: list[tuple[str, str]] = []  # (email, token)

    def send_password_reset(self, email: str, token: str) -> None:
        super().send_password_reset(email, token)
        self.sent.append((email, token))


def if_match(headers: dict[str, str], version: int = 1) -> dict[str, str]:
    """`headers` plus the If-Match a PATCH now needs. A note that was just created is version 1."""
    return {**headers, "If-Match": f'"{version}"'}
