"""The scheduler writes each recurring job once per day (or month), however often it runs."""

from datetime import date

from notes_api.jobs import CLEANUP_JOBS, CLEANUP_TOKENS, MAINTAIN_AUDIT_LOG
from notes_api.schedule import schedule_due

from tests.helpers import InMemoryJobQueue

ALL = [CLEANUP_TOKENS, CLEANUP_JOBS, MAINTAIN_AUDIT_LOG]


def test_the_first_run_of_a_day_queues_everything_due() -> None:
    queue = InMemoryJobQueue()
    assert schedule_due(queue, date(2026, 12, 15)) == ALL
    assert {key for _, _, key in queue.queued} == {
        "cleanup-tokens:2026-12-15",
        "cleanup-jobs:2026-12-15",
        "audit-log:2026-12",
    }


def test_running_it_again_the_same_day_queues_nothing() -> None:
    queue = InMemoryJobQueue()
    schedule_due(queue, date(2026, 12, 15))
    assert schedule_due(queue, date(2026, 12, 15)) == []
    assert len(queue.queued) == 3


def test_the_next_day_queues_the_daily_jobs_but_not_the_monthly_one() -> None:
    queue = InMemoryJobQueue()
    schedule_due(queue, date(2026, 12, 15))
    assert schedule_due(queue, date(2026, 12, 16)) == [CLEANUP_TOKENS, CLEANUP_JOBS]


def test_a_new_month_queues_the_monthly_job_again() -> None:
    queue = InMemoryJobQueue()
    schedule_due(queue, date(2026, 12, 31))
    assert schedule_due(queue, date(2027, 1, 1)) == ALL


def test_a_missed_run_does_not_matter() -> None:
    """The scheduler was off for a week: the next run just queues that day's jobs."""
    queue = InMemoryJobQueue()
    schedule_due(queue, date(2026, 12, 1))
    assert schedule_due(queue, date(2026, 12, 8)) == [CLEANUP_TOKENS, CLEANUP_JOBS]
