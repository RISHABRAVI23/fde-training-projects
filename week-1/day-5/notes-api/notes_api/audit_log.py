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
import logging
import re
from datetime import UTC, date, datetime
from itertools import pairwise

from sqlalchemy import Connection, text

log = logging.getLogger("notes_api.audit_log")

DEFAULT_MONTHS_AHEAD = 3
DEFAULT_RETENTION_MONTHS = 12
# A guard against a typo (0, or 1 meaning "one year"): refuse to keep less than a quarter.
MIN_RETENTION_MONTHS = 3
_MONTH_PARTITION = re.compile(r"audit_log_(\d{4})_(\d{2})")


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


class AuditRetentionError(Exception):
    """Retention refused to run, because deleting now could hide a problem."""


def shift_months(first_of_month: date, months: int) -> date:
    """The first day of the month `months` away from this one (negative = earlier)."""
    index = first_of_month.year * 12 + (first_of_month.month - 1) + months
    return date(index // 12, index % 12 + 1, 1)


def partitions_past_retention(
    names: list[str], *, today: date, keep_months: int
) -> list[str]:
    """Which month partitions are old enough to drop, oldest first.

    A month is dropped once it ENDED more than `keep_months` months before this month began. With
    keep_months=12 in December 2026, November 2025 goes and December 2025 stays: so the current
    month plus the 12 before it are kept. Names that are not exactly audit_log_YYYY_MM (the
    default partition, anything unexpected) are never returned.
    """
    cutoff = shift_months(date(today.year, today.month, 1), -keep_months)
    expired: list[tuple[date, str]] = []
    for name in names:
        match = _MONTH_PARTITION.fullmatch(name)
        if match is None:
            continue
        start = date(int(match.group(1)), int(match.group(2)), 1)
        if (
            shift_months(start, 1) <= cutoff
        ):  # the month's end is on or before the cutoff
            expired.append((start, name))
    return [name for _, name in sorted(expired)]


def drop_old_audit_partitions(
    conn: Connection,
    *,
    keep_months: int = DEFAULT_RETENTION_MONTHS,
    today: date | None = None,
    execute: bool = False,
) -> list[str]:
    """Drop the monthly partitions past the retention period. Returns their names.

    Dropping a whole month is nearly instant and leaves no dead rows behind, unlike DELETE.
    It is also PERMANENT: archive first if the history matters (not done here).

    execute=False (the default) only reports what it would drop. Refuses (AuditRetentionError)
    while audit_log_default holds rows: that means a month had no partition, and the fix is to
    create it, not to delete more. The caller owns the transaction.
    """
    if keep_months < MIN_RETENTION_MONTHS:
        raise ValueError(
            f"keep_months must be at least {MIN_RETENTION_MONTHS}, got {keep_months}"
        )
    today = today or datetime.now(UTC).date()
    existing = [
        row.relname
        for row in conn.execute(
            text(
                "SELECT c.relname FROM pg_inherits i"
                " JOIN pg_class c ON c.oid = i.inhrelid"
                " JOIN pg_class p ON p.oid = i.inhparent"
                " WHERE p.relname = 'audit_log'"
            )
        )
    ]
    expired = partitions_past_retention(existing, today=today, keep_months=keep_months)
    if not expired:
        return []
    if conn.execute(
        text("SELECT EXISTS (SELECT 1 FROM audit_log_default)")
    ).scalar_one():
        raise AuditRetentionError(
            "audit_log_default holds rows: a month had no partition. Create the missing "
            "partitions and move those rows before deleting any history."
        )
    if not execute:
        log.info("audit retention (dry run): would drop %s", ", ".join(expired))
        return expired
    # give up quickly instead of queueing behind a long transaction and blocking writes behind us
    conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    for (
        name
    ) in expired:  # names matched the strict pattern above: only digits, safe in SQL
        conn.execute(text(f"ALTER TABLE audit_log DETACH PARTITION {name}"))
        conn.execute(text(f"DROP TABLE {name}"))
        log.warning("audit retention: dropped partition %s", name)
    return expired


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
