"""Housekeeping that deletes rows: only what is old and useless goes (maintenance.py)."""

import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta

import pytest
from notes_api.audit_log import partition_name
from notes_api.db import JobRow, PasswordResetTokenRow, RefreshTokenRow
from notes_api.job_handlers import maintenance_handlers
from notes_api.jobs import DEAD, DONE, QUEUED, RUNNING
from notes_api.maintenance import (
    DEAD_TOKEN_SCRUB_AFTER,
    DONE_JOB_KEEP,
    TOKEN_GRACE,
    AuditRetentionSettings,
    audit_retention_from_env,
    delete_expired_tokens,
    purge_finished_jobs,
)
from notes_api.schedule import schedule_due
from notes_api.store_pg import PgJobQueue, PgUserStore
from notes_api.worker import process_one
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from tests.helpers import MovableClock


@pytest.fixture
def user_id(session: Session) -> uuid.UUID:
    return PgUserStore(session).create("rishab").id


def add_refresh(
    session: Session,
    user_id: uuid.UUID,
    expires: object,
    *,
    replaced_by: uuid.UUID | None = None,
) -> uuid.UUID:
    token_id = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO refresh_tokens (id, user_id, family_id, token_hash, created_at,"
            " expires_at, replaced_by) VALUES (:id, :u, :f, :h, now(), :exp, :rep)"
        ),
        {
            "id": token_id,
            "u": user_id,
            "f": uuid.uuid4(),
            "h": token_id.hex,
            "exp": expires,
            "rep": replaced_by,
        },
    )
    session.commit()
    return token_id


def add_reset(session: Session, user_id: uuid.UUID, expires: object) -> uuid.UUID:
    token_id = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO password_reset_tokens (id, user_id, token_hash, created_at, expires_at)"
            " VALUES (:id, :u, :h, now(), :exp)"
        ),
        {"id": token_id, "u": user_id, "h": token_id.hex, "exp": expires},
    )
    session.commit()
    return token_id


def ids(
    session: Session, model: type[RefreshTokenRow] | type[PasswordResetTokenRow]
) -> set[uuid.UUID]:
    return set(session.scalars(select(model.id)).all())


# ---------- expired tokens ----------


def test_tokens_expired_beyond_the_grace_period_are_deleted(
    session: Session, user_id: uuid.UUID, clock: MovableClock
) -> None:
    now = clock()
    long_gone = add_refresh(session, user_id, now - TOKEN_GRACE - timedelta(days=1))
    recently = add_refresh(session, user_id, now - TOKEN_GRACE + timedelta(days=1))
    valid = add_refresh(session, user_id, now + timedelta(days=5))
    reset_gone = add_reset(session, user_id, now - TOKEN_GRACE - timedelta(hours=1))
    reset_valid = add_reset(session, user_id, now + timedelta(minutes=10))

    counts = delete_expired_tokens(session, now)

    assert counts == {"refresh_tokens": 1, "password_reset_tokens": 1}
    assert ids(session, RefreshTokenRow) == {recently, valid}
    assert ids(session, PasswordResetTokenRow) == {reset_valid}
    assert long_gone not in ids(session, RefreshTokenRow)
    assert reset_gone not in ids(session, PasswordResetTokenRow)


def test_deleting_part_of_a_rotated_chain_keeps_the_rest_intact(
    session: Session, user_id: uuid.UUID, clock: MovableClock
) -> None:
    """old -> new: deleting `old` (expired) must not touch or break `new` (still valid)."""
    now = clock()
    new = add_refresh(session, user_id, now + timedelta(days=10))
    old = add_refresh(
        session, user_id, now - TOKEN_GRACE - timedelta(days=1), replaced_by=new
    )
    delete_expired_tokens(session, now)
    assert ids(session, RefreshTokenRow) == {new}
    assert old not in ids(session, RefreshTokenRow)


def test_deleting_the_successor_first_does_not_fail_either(
    session: Session, user_id: uuid.UUID, clock: MovableClock
) -> None:
    """The reverse (a still-valid token pointing at an expired one) is cleared, not an error."""
    now = clock()
    gone = add_refresh(session, user_id, now - TOKEN_GRACE - timedelta(days=1))
    survivor = add_refresh(session, user_id, now + timedelta(days=1), replaced_by=gone)
    delete_expired_tokens(session, now)
    assert ids(session, RefreshTokenRow) == {survivor}
    pointer = session.execute(
        text("SELECT replaced_by FROM refresh_tokens WHERE id = :i"), {"i": survivor}
    ).scalar_one()
    assert pointer is None  # ON DELETE SET NULL


def test_token_cleanup_twice_is_harmless(
    session: Session, user_id: uuid.UUID, clock: MovableClock
) -> None:
    add_refresh(session, user_id, clock() - timedelta(days=30))
    assert delete_expired_tokens(session, clock())["refresh_tokens"] == 1
    assert delete_expired_tokens(session, clock()) == {
        "refresh_tokens": 0,
        "password_reset_tokens": 0,
    }


# ---------- old jobs ----------


@pytest.fixture
def make_job(session: Session, clock: MovableClock) -> Callable[..., None]:
    queue = PgJobQueue(session, clock=clock)

    def make(
        key: str,
        *,
        status: str,
        finished_ago: timedelta | None,
        payload: dict[str, object] | None = None,
        kind: str = "demo",
    ) -> None:
        queue.enqueue(kind=kind, payload=payload or {}, idempotency_key=key)
        session.commit()
        finished = clock() - finished_ago if finished_ago is not None else None
        session.execute(
            text(
                "UPDATE jobs SET status = :s, finished_at = :f WHERE idempotency_key = :k"
            ),
            {"s": status, "f": finished, "k": key},
        )
        session.commit()

    return make


def keys(session: Session) -> set[str]:
    return set(session.scalars(select(JobRow.idempotency_key)).all())


def token_of(session: Session, key: str) -> str:
    return str(
        session.execute(
            text("SELECT payload ->> 'token' FROM jobs WHERE idempotency_key = :k"),
            {"k": key},
        ).scalar_one()
    )


def test_old_done_jobs_are_deleted_and_everything_else_is_kept(
    session: Session, clock: MovableClock, make_job: Callable[..., None]
) -> None:
    make_job("old-done", status=DONE, finished_ago=DONE_JOB_KEEP + timedelta(days=1))
    make_job("new-done", status=DONE, finished_ago=timedelta(days=1))
    make_job("old-dead", status=DEAD, finished_ago=DONE_JOB_KEEP + timedelta(days=60))
    make_job("waiting", status=QUEUED, finished_ago=None)
    make_job("busy", status=RUNNING, finished_ago=None)

    counts = purge_finished_jobs(session, clock())

    assert counts["done_jobs_deleted"] == 1
    assert keys(session) == {"new-done", "old-dead", "waiting", "busy"}


def test_the_raw_token_is_wiped_from_old_dead_jobs_only(
    session: Session, clock: MovableClock, make_job: Callable[..., None]
) -> None:
    payload = {"reset_token_id": "x", "token": "SECRET-RAW-TOKEN"}
    make_job(
        "dead-old",
        status=DEAD,
        finished_ago=DEAD_TOKEN_SCRUB_AFTER + timedelta(hours=1),
        payload=payload,
    )
    make_job(
        "dead-new", status=DEAD, finished_ago=timedelta(minutes=5), payload=payload
    )
    make_job("queued", status=QUEUED, finished_ago=None, payload=payload)

    counts = purge_finished_jobs(session, clock())

    assert counts["dead_job_tokens_wiped"] == 1
    assert token_of(session, "dead-old") == ""
    assert (
        token_of(session, "dead-new") == "SECRET-RAW-TOKEN"
    )  # too recent to be sure it is useless
    assert token_of(session, "queued") == "SECRET-RAW-TOKEN"
    # the rest of the payload is kept: an operator can still see what the job was about
    assert (
        session.execute(
            text(
                "SELECT payload ->> 'reset_token_id' FROM jobs WHERE idempotency_key = 'dead-old'"
            )
        ).scalar_one()
        == "x"
    )


def test_jobs_without_a_token_are_left_alone_and_counted_correctly(
    session: Session, clock: MovableClock, make_job: Callable[..., None]
) -> None:
    make_job(
        "dead-export",
        status=DEAD,
        finished_ago=timedelta(days=90),
        payload={"export_id": "e"},
    )
    assert purge_finished_jobs(session, clock())["dead_job_tokens_wiped"] == 0
    assert keys(session) == {
        "dead-export"
    }  # kept: the export's "failed" status is read from it


def test_job_cleanup_twice_is_harmless(
    session: Session, clock: MovableClock, make_job: Callable[..., None]
) -> None:
    make_job("old-done", status=DONE, finished_ago=DONE_JOB_KEEP + timedelta(days=1))
    purge_finished_jobs(session, clock())
    assert purge_finished_jobs(session, clock()) == {
        "done_jobs_deleted": 0,
        "dead_job_tokens_wiped": 0,
    }


# ---------- the handlers, run the way the worker runs them ----------

OLD_MONTH = (2019, 1)


@pytest.fixture
def old_partition(engine: Engine) -> Iterator[str]:
    """A real, committed partition from 2019 (the handler commits, so a rollback is no option)."""
    name = partition_name(*OLD_MONTH)
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE IF NOT EXISTS {name} PARTITION OF audit_log FOR VALUES FROM ('2019-01-01') TO ('2019-02-01')"
            )
        )
    yield name
    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE IF EXISTS {name}"))


def partition_exists(engine: Engine, name: str) -> bool:
    with engine.connect() as conn:
        return bool(
            conn.execute(
                text("SELECT to_regclass(:n) IS NOT NULL"), {"n": name}
            ).scalar_one()
        )


def drain(
    session: Session, clock: MovableClock, settings: AuditRetentionSettings
) -> int:
    queue = PgJobQueue(session, clock=clock)
    handlers = maintenance_handlers(session, clock, settings)
    ran = 0
    while process_one(queue, handlers):
        ran += 1
    return ran


def test_the_scheduled_jobs_all_run_and_finish(
    engine: Engine, session: Session, clock: MovableClock, old_partition: str
) -> None:
    queue = PgJobQueue(session, clock=clock)
    schedule_due(queue, clock().date())
    session.commit()
    assert (
        drain(session, clock, AuditRetentionSettings(keep_months=12, execute=False))
        == 3
    )
    statuses = set(session.scalars(select(JobRow.status)).all())
    assert statuses == {DONE}


def test_the_audit_job_is_a_dry_run_unless_execute_is_switched_on(
    engine: Engine, session: Session, clock: MovableClock, old_partition: str
) -> None:
    queue = PgJobQueue(session, clock=clock)
    queue.enqueue(kind="maintain_audit_log", payload={}, idempotency_key="audit-dry")
    session.commit()
    drain(session, clock, AuditRetentionSettings(keep_months=12, execute=False))
    assert partition_exists(engine, old_partition)  # reported, not deleted


def test_the_audit_job_drops_old_months_when_execute_is_on(
    engine: Engine, session: Session, clock: MovableClock, old_partition: str
) -> None:
    queue = PgJobQueue(session, clock=clock)
    queue.enqueue(kind="maintain_audit_log", payload={}, idempotency_key="audit-real")
    session.commit()
    drain(session, clock, AuditRetentionSettings(keep_months=12, execute=True))
    assert not partition_exists(engine, old_partition)
    assert partition_exists(
        engine, partition_name(2026, 12)
    )  # this month is never touched


@pytest.fixture
def stray_default_row(engine: Engine) -> Iterator[None]:
    """A row whose month has no partition: it lands in audit_log_default. Removed afterwards,
    because the job's commit makes it permanent and it would block every later retention run."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO audit_log (id, created_at, note_id, action) VALUES"
                " (gen_random_uuid(), '2001-01-01+00', gen_random_uuid(), 'create')"
            )
        )
    yield
    # ONLY audit_log: truncating every table here would wait forever for the test's own session,
    # which may still hold a read lock on `jobs` (it is torn down after this fixture).
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE audit_log"))


def test_the_audit_job_refuses_while_the_default_partition_has_rows(
    engine: Engine,
    session: Session,
    clock: MovableClock,
    old_partition: str,
    stray_default_row: None,
) -> None:
    queue = PgJobQueue(session, clock=clock)
    queue.enqueue(
        kind="maintain_audit_log", payload={}, idempotency_key="audit-blocked"
    )
    session.commit()
    drain(session, clock, AuditRetentionSettings(keep_months=12, execute=True))
    assert partition_exists(engine, old_partition)  # nothing deleted
    assert (
        session.execute(text("SELECT status, last_error FROM jobs"))
        .one()
        .last_error.startswith("AuditRetentionError")
    )


# ---------- settings ----------


def test_audit_retention_defaults_to_a_dry_run_of_twelve_months(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AUDIT_RETENTION_MONTHS", raising=False)
    monkeypatch.delenv("AUDIT_RETENTION_EXECUTE", raising=False)
    assert audit_retention_from_env() == AuditRetentionSettings(
        keep_months=12, execute=False
    )


@pytest.mark.parametrize("value", ["1", "yes", "true", "0", ""])
def test_only_the_exact_value_1_switches_deleting_on(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("AUDIT_RETENTION_EXECUTE", value)
    assert audit_retention_from_env().execute is (value == "1")


@pytest.mark.parametrize("value", ["x", "2", "-1", "1.5"])
def test_a_bad_retention_setting_stops_the_start_up(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("AUDIT_RETENTION_MONTHS", value)
    with pytest.raises(RuntimeError, match="AUDIT_RETENTION_MONTHS"):
        audit_retention_from_env()
