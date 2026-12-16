"""Emails as jobs: the API queues them in the same transaction as their cause; the worker sends.

The promises tested here:
- a request sends nothing itself (it only queues);
- a rolled-back change leaves no job (the transactional outbox);
- the same request twice sends one email (idempotency key);
- the email reflects the state at SEND time (an unshared note is not announced);
- a mail-server outage is retried, a refused address is not;
- the raw reset token does not stay in the database after the email is sent.
"""

import smtplib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from notes_api.db import make_session_factory
from notes_api.deps import get_note_store, get_session
from notes_api.job_handlers import email_handlers
from notes_api.main import app
from notes_api.store import NoteRepo, ShareRole
from notes_api.store_pg import PgJobQueue, PgNoteStore
from notes_api.worker import process_one
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tests.conftest import make_user
from tests.helpers import Deliver, MovableClock, RecordingMailer
from tests.test_api_reset import EMAIL, request_reset
from tests.test_api_sharing import create, share

Headers = dict[str, str]


def jobs_in(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT kind, status, payload, attempts, last_error FROM jobs"
                " ORDER BY created_at"
            )
        ).mappings()
        return [dict(row) for row in rows]


@pytest.fixture
def rishab(client: TestClient) -> Headers:
    return make_user(client, "rishab")


@pytest.fixture
def priya(client: TestClient) -> Headers:
    return make_user(client, "priya")


# ---------- share emails ----------


def test_sharing_queues_an_email_but_sends_nothing_itself(
    client: TestClient,
    engine: Engine,
    mailbox: RecordingMailer,
    rishab: Headers,
    priya: Headers,
) -> None:
    note_id = create(client, rishab, "Plan")
    assert share(client, rishab, note_id, "priya", "viewer").status_code == 204
    [job] = jobs_in(engine)
    assert (job["kind"], job["status"]) == ("send_share_email", "queued")
    assert mailbox.shared == []  # the request returned without sending anything


def test_the_worker_sends_the_share_email(
    client: TestClient,
    engine: Engine,
    mailbox: RecordingMailer,
    deliver: Deliver,
    rishab: Headers,
    priya: Headers,
) -> None:
    note_id = create(client, rishab, "Plan")
    share(client, rishab, note_id, "priya", "viewer")
    assert deliver() == 1
    assert mailbox.shared == [("priya@example.com", "rishab", "Plan", "viewer")]
    assert [job["status"] for job in jobs_in(engine)] == ["done"]


def test_sharing_again_with_the_same_role_sends_one_email(
    client: TestClient,
    mailbox: RecordingMailer,
    deliver: Deliver,
    rishab: Headers,
    priya: Headers,
) -> None:
    note_id = create(client, rishab)
    share(client, rishab, note_id, "priya", "viewer")
    share(client, rishab, note_id, "priya", "viewer")
    deliver()
    assert len(mailbox.shared) == 1


def test_changing_the_role_sends_a_second_email(
    client: TestClient,
    mailbox: RecordingMailer,
    deliver: Deliver,
    rishab: Headers,
    priya: Headers,
) -> None:
    note_id = create(client, rishab)
    share(client, rishab, note_id, "priya", "viewer")
    deliver()
    share(client, rishab, note_id, "priya", "editor")
    deliver()
    assert [role for *_, role in mailbox.shared] == ["viewer", "editor"]


def test_a_share_that_fails_to_save_queues_no_email(
    client: TestClient,
    engine: Engine,
    mailbox: RecordingMailer,
    deliver: Deliver,
    rishab: Headers,
    priya: Headers,
) -> None:
    """THE outbox promise: no share, no job, no email. Both are saved by one commit or neither."""
    note_id = create(client, rishab)

    class ShareFails(PgNoteStore):
        def put_share(self, note_id: uuid.UUID, username: str, role: ShareRole) -> None:
            raise RuntimeError("the database fell over while saving the share")

    def broken_store(session: Annotated[Session, Depends(get_session)]) -> NoteRepo:
        return ShareFails(session)

    before = app.dependency_overrides[get_note_store]
    app.dependency_overrides[get_note_store] = broken_store
    try:
        with pytest.raises(RuntimeError, match="fell over"):
            share(client, rishab, note_id, "priya", "viewer")
    finally:
        app.dependency_overrides[get_note_store] = before

    assert jobs_in(engine) == []
    assert deliver() == 0
    assert mailbox.shared == []
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM note_shares")).scalar() == 0


def test_the_share_job_carries_ids_only(
    client: TestClient, engine: Engine, rishab: Headers, priya: Headers
) -> None:
    note_id = create(client, rishab, "A very private title")
    share(client, rishab, note_id, "priya", "viewer")
    [job] = jobs_in(engine)
    # request_id is added by the queue itself (Step 6); the handler's own data is ids only
    assert set(job["payload"]) - {"request_id"} == {"note_id", "recipient_id"}
    stored = str(job["payload"])
    assert "private" not in stored and "priya" not in stored and "@" not in stored


def test_a_share_removed_before_delivery_is_not_announced(
    client: TestClient,
    engine: Engine,
    mailbox: RecordingMailer,
    deliver: Deliver,
    rishab: Headers,
    priya: Headers,
) -> None:
    note_id = create(client, rishab)
    share(client, rishab, note_id, "priya", "viewer")
    assert (
        client.delete(f"/notes/{note_id}/shares/priya", headers=rishab).status_code
        == 204
    )
    deliver()
    assert mailbox.shared == []
    assert [job["status"] for job in jobs_in(engine)] == ["done"]  # not an error


def test_a_note_deleted_before_delivery_is_not_announced(
    client: TestClient,
    engine: Engine,
    mailbox: RecordingMailer,
    deliver: Deliver,
    rishab: Headers,
    priya: Headers,
) -> None:
    note_id = create(client, rishab)
    share(client, rishab, note_id, "priya", "viewer")
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM notes WHERE id = :id"), {"id": note_id})
    deliver()
    assert mailbox.shared == []
    assert [job["status"] for job in jobs_in(engine)] == ["done"]


# ---------- retries: a mail-server outage versus a refused address ----------


class WorkerHarness:
    """Run the worker by hand with a clock we control, to watch retries happen."""

    def __init__(self, engine: Engine, mailer: RecordingMailer) -> None:
        self.engine = engine
        self.mailer = mailer
        self.clock = MovableClock(
            datetime.now(UTC)
        )  # the API queued with the real clock

    def run_once(self) -> bool:
        with make_session_factory(self.engine)() as session:
            queue = PgJobQueue(session, clock=self.clock)
            handlers = email_handlers(session, self.mailer, self.clock)
            return process_one(
                queue, handlers, delay=lambda attempts: timedelta(seconds=30)
            )


class OutageThenFine(RecordingMailer):
    """The mail server refuses connections for the first call, then works."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def send_share_notice(
        self, email: str, *, owner: str, title: str, role: str
    ) -> None:
        self.calls += 1
        if self.calls == 1:
            raise ConnectionRefusedError("mail server is down")
        super().send_share_notice(email, owner=owner, title=title, role=role)


class RefusesEveryone(RecordingMailer):
    def send_share_notice(
        self, email: str, *, owner: str, title: str, role: str
    ) -> None:
        raise smtplib.SMTPRecipientsRefused({email: (550, b"no such user")})


def test_a_mail_outage_is_retried_and_the_email_goes_out_later(
    client: TestClient, engine: Engine, rishab: Headers, priya: Headers
) -> None:
    mailer = OutageThenFine()
    share(client, rishab, create(client, rishab, "Plan"), "priya", "viewer")
    # built AFTER the job was queued: its clock starts at real "now", which must not be
    # earlier than the job's run_after, or the job would not be due yet
    harness = WorkerHarness(engine, mailer)

    harness.run_once()
    [job] = jobs_in(engine)
    assert job["status"] == "queued"
    assert "ConnectionRefusedError" in job["last_error"]
    assert mailer.shared == []

    assert harness.run_once() is False  # the 30 s have not passed
    harness.clock.advance(seconds=31)
    assert harness.run_once() is True
    assert [job["status"] for job in jobs_in(engine)] == ["done"]
    assert len(mailer.shared) == 1


def test_a_refused_recipient_is_not_retried_and_the_address_is_not_stored(
    client: TestClient, engine: Engine, rishab: Headers, priya: Headers
) -> None:
    share(client, rishab, create(client, rishab), "priya", "viewer")
    harness = WorkerHarness(engine, RefusesEveryone())
    harness.run_once()
    [job] = jobs_in(engine)
    assert (job["status"], job["attempts"]) == ("dead", 1)
    assert "priya@example.com" not in job["last_error"]


# ---------- password reset emails ----------


def test_a_reset_request_queues_an_email_but_sends_nothing_itself(
    client: TestClient, engine: Engine, mailbox: RecordingMailer, rishab: Headers
) -> None:
    assert request_reset(client).status_code == 202
    [job] = jobs_in(engine)
    assert (job["kind"], job["status"]) == ("send_reset_email", "queued")
    assert mailbox.sent == []


def test_an_unknown_email_queues_nothing(
    client: TestClient, engine: Engine, rishab: Headers
) -> None:
    request_reset(client, "nobody@example.com")
    assert jobs_in(engine) == []


def test_the_raw_token_is_wiped_from_the_job_once_the_email_is_sent(
    client: TestClient,
    engine: Engine,
    mailbox: RecordingMailer,
    deliver: Deliver,
    rishab: Headers,
) -> None:
    request_reset(client)
    [queued] = jobs_in(engine)
    assert queued["payload"]["token"] != ""  # needed until the email is sent
    deliver()
    [(email, token)] = mailbox.sent
    assert email == EMAIL
    [done] = jobs_in(engine)
    assert done["payload"]["token"] == ""
    assert token not in str(done["payload"])


def test_a_job_that_runs_twice_sends_the_reset_email_once(
    client: TestClient,
    engine: Engine,
    mailbox: RecordingMailer,
    deliver: Deliver,
    rishab: Headers,
) -> None:
    """At-least-once delivery: pretend the worker died right before marking the job done."""
    request_reset(client)
    deliver()
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status = 'queued', attempts = 0"))
    deliver()  # the job is handed out a second time
    assert len(mailbox.sent) == 1


def test_a_reset_link_that_expired_before_delivery_is_not_sent(
    client: TestClient,
    engine: Engine,
    mailbox: RecordingMailer,
    deliver: Deliver,
    clock: MovableClock,
    rishab: Headers,
) -> None:
    request_reset(client)
    clock.advance(minutes=31)  # the link lives 30 minutes
    deliver()
    assert mailbox.sent == []
    [job] = jobs_in(engine)
    assert (job["status"], job["payload"]["token"]) == ("done", "")
