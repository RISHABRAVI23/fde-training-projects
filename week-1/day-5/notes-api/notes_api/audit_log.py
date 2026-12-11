"""The audit log table is partitioned by month. This module creates the monthly partitions.

audit_log (see db.AuditLogRow) is split into one child table per month, e.g. audit_log_2026_12
holds December 2026. Queries that bound created_at only read the matching months (partition
pruning), and old data can later be removed by dropping a whole month (no DELETE, no dead tuples).

Nothing creates partitions by itself. Run this regularly (at least once a month):
    python -m notes_api.audit_log                  # this month + the next 3
    python -m notes_api.audit_log --months-ahead 6

Safety net: the DEFAULT partition (audit_log_default) catches any row whose month has no partition,
so a missed run never makes note edits fail. Rows that end up there are a sign this job did not
run: create the missing partitions soon. Gotcha: Postgres refuses to create a month's partition
while the default partition still holds rows from that month; those rows would have to be moved
out first.
"""

import argparse
from datetime import UTC, date, datetime
from itertools import pairwise

from sqlalchemy import Connection, text

DEFAULT_MONTHS_AHEAD = 3


def partition_name(year: int, month: int) -> str:
    """audit_log_2026_12. Built only from numbers, so it is safe to write into SQL."""
    return f"audit_log_{year}_{month:02d}"


def month_starts(today: date, months_ahead: int) -> list[date]:
    """The first day of today's month and of each of the next `months_ahead` months."""
    starts: list[date] = []
    year, month = today.year, today.month
    for _ in range(months_ahead + 1):
        starts.append(date(year, month, 1))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return starts


def ensure_audit_partitions(
    conn: Connection,
    *,
    months_ahead: int = DEFAULT_MONTHS_AHEAD,
    today: date | None = None,
) -> list[str]:
    """Create the monthly partitions from this month to `months_ahead` months ahead.

    Safe to run again and again: months that already have a partition are left alone.
    Returns the names of the partitions it created. The caller owns the transaction.
    """
    today = today or datetime.now(UTC).date()
    # give up quickly instead of queueing behind a long transaction and blocking writes behind us
    conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    starts = month_starts(
        today, months_ahead + 1
    )  # one extra start = the end of the last month
    created: list[str] = []
    for start, end in pairwise(starts):
        name = partition_name(start.year, start.month)
        exists = conn.execute(
            text("SELECT to_regclass(:name) IS NOT NULL"), {"name": name}
        ).scalar_one()
        if exists:
            continue
        conn.execute(
            text(
                f"CREATE TABLE {name} PARTITION OF audit_log "
                f"FOR VALUES FROM ('{start}') TO ('{end}')"
            )
        )
        created.append(name)
    return created


def main() -> None:
    from notes_api.db import make_engine

    parser = argparse.ArgumentParser(
        description="Create the audit_log monthly partitions."
    )
    parser.add_argument("--months-ahead", type=int, default=DEFAULT_MONTHS_AHEAD)
    args = parser.parse_args()
    engine = make_engine()
    with engine.begin() as conn:  # one transaction: all the new partitions, or none
        created = ensure_audit_partitions(conn, months_ahead=args.months_ahead)
    print(f"created: {', '.join(created)}" if created else "nothing to create")


if __name__ == "__main__":
    main()
