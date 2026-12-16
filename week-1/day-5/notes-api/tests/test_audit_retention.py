"""Dropping old audit-log months (audit_log.py): what goes, what stays, and when it refuses.

The database tests run inside a transaction that is ROLLED BACK at the end. Postgres DDL is
transactional, so creating and dropping partitions here leaves no trace in notes_test.
"""

from collections.abc import Iterator
from datetime import date

import pytest
from notes_api.audit_log import (
    AuditRetentionError,
    drop_old_audit_partitions,
    partitions_past_retention,
    shift_months,
)
from sqlalchemy import Connection, Engine, text

from tests.conftest import empty_database

TODAY = date(2026, 12, 15)

# ---------- the rule itself (no database) ----------


@pytest.mark.parametrize(
    ("start", "months", "expected"),
    [
        (date(2026, 1, 1), -1, date(2025, 12, 1)),  # back across a year
        (date(2026, 12, 1), 1, date(2027, 1, 1)),  # forward across a year
        (date(2026, 12, 1), -12, date(2025, 12, 1)),
        (date(2026, 3, 1), 0, date(2026, 3, 1)),
    ],
)
def test_shift_months(start: date, months: int, expected: date) -> None:
    assert shift_months(start, months) == expected


def test_a_month_goes_once_it_ended_more_than_keep_months_ago() -> None:
    names = [f"audit_log_2025_{m:02d}" for m in range(9, 13)]
    assert partitions_past_retention(names, today=TODAY, keep_months=12) == [
        "audit_log_2025_09",
        "audit_log_2025_10",
        "audit_log_2025_11",
    ]  # December 2025 is the oldest month kept


def test_the_boundary_moves_with_the_first_day_of_the_month() -> None:
    names = ["audit_log_2025_12", "audit_log_2026_01"]
    # on 31 Dec 2026 and on 1 Jan 2027 the answer differs: the new month starts the clock
    assert (
        partitions_past_retention(names, today=date(2026, 12, 31), keep_months=12) == []
    )
    assert partitions_past_retention(names, today=date(2027, 1, 1), keep_months=12) == [
        "audit_log_2025_12"
    ]


def test_the_current_and_future_months_are_never_dropped() -> None:
    names = ["audit_log_2026_12", "audit_log_2027_01", "audit_log_2030_06"]
    assert partitions_past_retention(names, today=TODAY, keep_months=3) == []


@pytest.mark.parametrize(
    "name",
    [
        "audit_log_default",
        "audit_log_foo",
        "audit_log_2020_1",
        "x_audit_log_2020_01",
        "audit_log_2020_01_old",
    ],
)
def test_names_that_are_not_exactly_a_month_partition_are_never_touched(
    name: str,
) -> None:
    assert partitions_past_retention([name], today=TODAY, keep_months=12) == []


def test_the_result_is_oldest_first_whatever_the_input_order() -> None:
    names = ["audit_log_2024_05", "audit_log_2024_01", "audit_log_2024_03"]
    assert partitions_past_retention(names, today=TODAY, keep_months=12) == [
        "audit_log_2024_01",
        "audit_log_2024_03",
        "audit_log_2024_05",
    ]


# ---------- against Postgres ----------

OLD = ["audit_log_2025_10", "audit_log_2025_11"]
KEPT = ["audit_log_2025_12", "audit_log_2026_06"]


@pytest.fixture
def conn(engine: Engine) -> Iterator[Connection]:
    """A connection in a transaction with four extra month partitions, rolled back afterwards."""
    empty_database(
        engine
    )  # a stray row left by another test must not decide these results
    with engine.connect() as connection:
        transaction = connection.begin()
        # Start from only the default partition, so the results depend on the partitions THIS
        # test creates, not on whatever months the database happens to have (all rolled back).
        for name in partitions(connection) - {"audit_log_default"}:
            connection.execute(text(f"DROP TABLE {name}"))
        for name in OLD + KEPT:
            year, month = int(name[10:14]), int(name[15:17])
            end = shift_months(date(year, month, 1), 1)
            connection.execute(
                text(
                    f"CREATE TABLE {name} PARTITION OF audit_log "
                    f"FOR VALUES FROM ('{year}-{month:02d}-01') TO ('{end}')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO audit_log (id, created_at, note_id, action) "
                    "VALUES (gen_random_uuid(), :at, gen_random_uuid(), 'create')"
                ),
                {"at": f"{year}-{month:02d}-10 12:00:00+00"},
            )
        yield connection
        transaction.rollback()


def partitions(conn: Connection) -> set[str]:
    rows = conn.execute(
        text(
            "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid"
            " JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = 'audit_log'"
        )
    )
    return {row.relname for row in rows}


def row_count(conn: Connection) -> int:
    return int(conn.execute(text("SELECT count(*) FROM audit_log")).scalar_one())


def test_a_dry_run_reports_but_deletes_nothing(conn: Connection) -> None:
    before_rows = row_count(conn)
    dropped = drop_old_audit_partitions(conn, today=TODAY, keep_months=12)
    assert dropped == OLD
    assert set(OLD) <= partitions(conn)
    assert row_count(conn) == before_rows


def test_execute_drops_the_old_months_and_their_rows_and_nothing_else(
    conn: Connection,
) -> None:
    before_partitions, before_rows = partitions(conn), row_count(conn)
    dropped = drop_old_audit_partitions(conn, today=TODAY, keep_months=12, execute=True)
    assert dropped == OLD
    assert partitions(conn) == before_partitions - set(OLD)
    assert row_count(conn) == before_rows - 2  # one row lived in each dropped month
    assert "audit_log_default" in partitions(conn)
    assert set(KEPT) <= partitions(conn)


def test_running_it_twice_is_harmless(conn: Connection) -> None:
    drop_old_audit_partitions(conn, today=TODAY, keep_months=12, execute=True)
    assert (
        drop_old_audit_partitions(conn, today=TODAY, keep_months=12, execute=True) == []
    )


def test_it_refuses_while_the_default_partition_holds_rows(conn: Connection) -> None:
    """Rows in the default partition mean a month had no partition: fix that before deleting."""
    conn.execute(
        text(
            "INSERT INTO audit_log (id, created_at, note_id, action) "
            "VALUES (gen_random_uuid(), '2001-01-01 00:00:00+00', gen_random_uuid(), 'create')"
        )
    )
    with pytest.raises(AuditRetentionError, match="audit_log_default"):
        drop_old_audit_partitions(conn, today=TODAY, keep_months=12, execute=True)
    assert set(OLD) <= partitions(conn)  # nothing was dropped


@pytest.mark.parametrize("keep", [0, 1, 2, -5])
def test_a_retention_shorter_than_a_quarter_is_refused(
    conn: Connection, keep: int
) -> None:
    with pytest.raises(ValueError, match="at least 3"):
        drop_old_audit_partitions(conn, today=TODAY, keep_months=keep, execute=True)
    assert set(OLD) <= partitions(conn)
