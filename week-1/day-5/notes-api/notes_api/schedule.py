"""Queue the recurring maintenance jobs.  Run it from cron or a systemd timer, e.g. every hour:

    python -m notes_api.schedule

It does not do the work itself: it only writes jobs, and the worker runs them. The DATE is each
job's idempotency key, so running this ten times a day (or after a missed run) queues each
daily job once per day and the monthly one once per month. A machine that was off for a day just
queues today's jobs when it is next run.
"""

from datetime import UTC, date, datetime

from notes_api.jobs import (
    CLEANUP_JOBS,
    CLEANUP_TOKENS,
    MAINTAIN_AUDIT_LOG,
    JobQueue,
)

MAINTENANCE_ATTEMPTS = (
    3  # the work is safe to repeat; a failure is more likely to need a person
)


def schedule_due(queue: JobQueue, today: date) -> list[str]:
    """Queue today's maintenance jobs. Returns the kinds that were newly queued."""
    due = [
        (CLEANUP_TOKENS, f"cleanup-tokens:{today.isoformat()}"),
        (CLEANUP_JOBS, f"cleanup-jobs:{today.isoformat()}"),
        (MAINTAIN_AUDIT_LOG, f"audit-log:{today:%Y-%m}"),
    ]
    return [
        kind
        for kind, key in due
        if queue.enqueue(
            kind=kind,
            payload={},
            idempotency_key=key,
            max_attempts=MAINTENANCE_ATTEMPTS,
        )
    ]


def main() -> None:
    from notes_api.db import make_engine, make_session_factory
    from notes_api.store_pg import PgJobQueue

    with make_session_factory(make_engine())() as session:
        queued = schedule_due(PgJobQueue(session), datetime.now(UTC).date())
        session.commit()  # enqueue() does not commit by itself
    print(f"queued: {', '.join(queued)}" if queued else "nothing new to queue")


if __name__ == "__main__":
    main()
