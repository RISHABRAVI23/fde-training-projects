"""The audit log: who changed which note, how, and when (PostgreSQL only).

- one row per real change (create, update, delete), written in the SAME transaction as the change
- records WHICH fields changed, never their values (the note's text must not be copied into a
  log that outlives the note: same rule as the admin-delete log line)
- the table is range-partitioned by month on created_at; a DEFAULT partition is the safety net
"""

import uuid
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient
from notes_api.audit_log import (
    ensure_audit_partitions,
    month_starts,
    partition_name,
)
from notes_api.store import User, VersionConflictError
from notes_api.store_pg import PgNoteStore, PgUserStore
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tests.conftest import make_user
from tests.helpers import ticking_clock


@pytest.fixture
def rishab(session: Session) -> User:
    PgUserStore(session).create("priya")
    return PgUserStore(session).create("rishab")


@pytest.fixture
def notes(session: Session, rishab: User) -> PgNoteStore:
    return PgNoteStore(session, clock=ticking_clock())


def log(session: Session) -> list[tuple[str, object, object, list[str]]]:
    """Every audit row as (action, actor_id, note_id, fields), oldest first."""
    rows = session.execute(
        text(
            "SELECT action, actor_id, note_id, fields FROM audit_log ORDER BY created_at, id"
        )
    ).all()
    return [(r.action, r.actor_id, r.note_id, r.fields) for r in rows]


# ---------- what gets recorded ----------


def test_a_create_is_logged_with_the_author_as_actor(
    session: Session, notes: PgNoteStore, rishab: User
) -> None:
    note = notes.create(author="rishab", title="t", body="b", tags=["a"])
    assert log(session) == [("create", rishab.id, note.id, [])]


def test_an_update_logs_which_fields_changed_and_who(
    session: Session, notes: PgNoteStore, rishab: User
) -> None:
    note = notes.create(author="rishab", title="t", body="b", tags=["a"])
    priya = PgUserStore(session).get_by_username("priya")
    assert priya is not None

    notes.update(
        note.id, expected_version=1, title="new", tags=["x"], actor_id=priya.id
    )

    assert log(session)[1] == (
        "update",
        priya.id,
        note.id,
        ["tags", "title"],
    )  # sorted, no values


def test_the_log_never_contains_the_notes_text(
    session: Session, notes: PgNoteStore
) -> None:
    note = notes.create(
        author="rishab", title="SECRET-TITLE", body="SECRET-BODY", tags=["s3cret"]
    )
    notes.update(note.id, expected_version=1, title="OTHER-TITLE")
    notes.delete(note.id)

    dump = (
        session.execute(text("SELECT row_to_json(a)::text FROM audit_log a"))
        .scalars()
        .all()
    )
    assert len(dump) == 3
    for row in dump:
        for secret in ("SECRET", "OTHER", "s3cret"):
            assert secret not in row


def test_a_delete_is_logged_and_the_log_outlives_the_note(
    session: Session, notes: PgNoteStore, rishab: User
) -> None:
    note = notes.create(author="rishab", title="t", body="", tags=[])
    assert notes.delete(note.id, actor_id=rishab.id) is True
    assert notes.get(note.id) is None
    assert log(session)[1] == (
        "delete",
        rishab.id,
        note.id,
        [],
    )  # the note is gone, the row stays


# ---------- what does NOT get recorded ----------


def test_an_update_that_changes_nothing_is_not_logged(
    session: Session, notes: PgNoteStore
) -> None:
    note = notes.create(author="rishab", title="t", body="", tags=[])
    notes.update(note.id, expected_version=1, title="t")  # same value
    notes.update(note.id, expected_version=1)  # nothing sent
    assert [row[0] for row in log(session)] == ["create"]


def test_a_refused_stale_update_is_not_logged(
    session: Session, notes: PgNoteStore
) -> None:
    note = notes.create(author="rishab", title="t", body="", tags=[])
    notes.update(note.id, expected_version=1, title="a")
    with pytest.raises(VersionConflictError):
        notes.update(note.id, expected_version=1, title="b")
    assert [row[0] for row in log(session)] == ["create", "update"]


def test_deleting_a_missing_note_is_not_logged(
    session: Session, notes: PgNoteStore
) -> None:
    assert notes.delete(uuid.uuid4()) is False
    assert log(session) == []


# ---------- same transaction as the change ----------


def test_a_failed_update_leaves_no_audit_row(
    session: Session, notes: PgNoteStore
) -> None:
    note = notes.create(author="rishab", title="t", body="", tags=[])
    with pytest.raises(IntegrityError):
        notes.update(note.id, expected_version=1, title="new", tags=["dup", "dup"])
    session.rollback()
    assert [row[0] for row in log(session)] == ["create"]  # no half-written second row


def test_if_the_audit_write_fails_the_change_is_not_saved(
    session: Session, notes: PgNoteStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A change with no audit entry must be impossible: they stand or fall together."""

    def broken(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        raise RuntimeError("audit table is down")

    monkeypatch.setattr(PgNoteStore, "_audit", broken)
    with pytest.raises(RuntimeError):
        notes.create(author="rishab", title="t", body="", tags=[])
    session.rollback()
    monkeypatch.undo()
    assert notes.list() == ([], 0)
    assert log(session) == []


# ---------- partitions ----------


def test_a_row_lands_in_the_partition_of_its_month(
    session: Session, rishab: User
) -> None:
    now = datetime.now(UTC)
    notes = PgNoteStore(session, clock=lambda: now)
    notes.create(author="rishab", title="t", body="", tags=[])
    where = session.execute(
        text("SELECT tableoid::regclass::text FROM audit_log")
    ).scalar_one()
    assert where == partition_name(now.year, now.month)


def test_a_row_outside_every_partition_lands_in_the_default_one(
    session: Session, rishab: User
) -> None:
    far_future = datetime(2099, 6, 1, tzinfo=UTC)
    PgNoteStore(session, clock=lambda: far_future).create(
        author="rishab", title="t", body="", tags=[]
    )
    where = session.execute(
        text("SELECT tableoid::regclass::text FROM audit_log")
    ).scalar_one()
    assert (
        where == "audit_log_default"
    )  # the write was NOT refused for lack of a partition


def test_a_date_bounded_query_only_reads_that_months_partition(
    session: Session,
) -> None:
    now = datetime.now(UTC)
    this_month = date(now.year, now.month, 1)
    next_month = month_starts(this_month, 1)[1]
    plan = "\n".join(
        row[0]
        for row in session.execute(
            text(
                "EXPLAIN SELECT * FROM audit_log "
                f"WHERE created_at >= '{this_month}' AND created_at < '{next_month}'"
            )
        )
    )
    assert partition_name(this_month.year, this_month.month) in plan
    assert partition_name(next_month.year, next_month.month) not in plan  # pruned
    assert "audit_log_default" not in plan  # pruned too


def test_a_query_with_no_date_has_to_look_at_every_partition(session: Session) -> None:
    now = datetime.now(UTC)
    plan = "\n".join(
        row[0]
        for row in session.execute(
            text("EXPLAIN SELECT * FROM audit_log WHERE note_id IS NOT NULL")
        )
    )
    assert partition_name(now.year, now.month) in plan
    assert "audit_log_default" in plan


def test_the_month_arithmetic_rolls_over_the_year() -> None:
    assert month_starts(date(2026, 11, 15), 3) == [
        date(2026, 11, 1),
        date(2026, 12, 1),
        date(2027, 1, 1),
        date(2027, 2, 1),
    ]
    assert partition_name(2027, 1) == "audit_log_2027_01"


def test_ensure_partitions_creates_the_missing_ones_and_is_idempotent(
    engine: Engine,
) -> None:
    with engine.connect() as conn:
        transaction = (
            conn.begin()
        )  # DDL is transactional: we undo it, leaving nothing behind
        try:
            first = ensure_audit_partitions(
                conn, months_ahead=3, today=date(2030, 11, 20)
            )
            again = ensure_audit_partitions(
                conn, months_ahead=3, today=date(2030, 11, 20)
            )
            more = ensure_audit_partitions(
                conn, months_ahead=4, today=date(2030, 11, 20)
            )
        finally:
            transaction.rollback()
    assert first == [
        "audit_log_2030_11",
        "audit_log_2030_12",
        "audit_log_2031_01",
        "audit_log_2031_02",
    ]
    assert again == []  # nothing left to create
    assert more == ["audit_log_2031_03"]  # only the new month


# ---------- through the API ----------


def test_an_edit_over_http_is_logged_with_the_logged_in_user_as_actor(
    client: TestClient, engine: Engine
) -> None:
    me = make_user(client, "rishab")
    note = client.post(
        "/notes", json={"title": "t", "body": "", "tags": []}, headers=me
    ).json()
    client.patch(
        f"/notes/{note['id']}", json={"body": "new"}, headers={**me, "If-Match": '"1"'}
    )
    client.delete(f"/notes/{note['id']}", headers=me)

    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT a.action, a.fields, u.username FROM audit_log a "
                "JOIN users u ON u.id = a.actor_id ORDER BY a.created_at, a.id"
            )
        ).all()
    assert [(r.action, r.fields, r.username) for r in rows] == [
        ("create", [], "rishab"),
        ("update", ["body"], "rishab"),
        ("delete", [], "rishab"),
    ]
