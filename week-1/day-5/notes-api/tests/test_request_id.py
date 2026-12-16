"""Request ids: header in = header out, and the same id follows the work into the job and the worker.

Promises tested here:
- a safe X-Request-ID is echoed back; a missing or unsafe one is replaced by a fresh id;
- the id is on every kind of response, including errors made by middleware;
- a job queued by a request stores that request's id, and the worker's log lines carry it;
- a job queued outside any request (the scheduler) has none, and a garbage id in a job is ignored.
"""

import logging

import pytest
from fastapi.testclient import TestClient
from notes_api import request_id
from notes_api.jobs import Job
from notes_api.store_pg import PgJobQueue
from notes_api.worker import process_one
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tests.conftest import make_user
from tests.test_api_sharing import create, share

HEADER = "X-Request-ID"


def test_a_safe_id_from_the_caller_is_echoed(client: TestClient) -> None:
    response = client.get("/notes", headers={HEADER: "trace-42.a_b"})
    assert response.headers[HEADER] == "trace-42.a_b"


def test_a_missing_id_is_made_and_differs_per_request(client: TestClient) -> None:
    first = client.get("/notes").headers[HEADER]
    second = client.get("/notes").headers[HEADER]
    assert len(first) == 32 and first != second


@pytest.mark.parametrize(
    "bad",
    ["has space", "semi;colon", "x" * 65, "ünï".encode("latin-1"), ""],
    ids=["space", "semicolon", "too-long", "non-ascii", "empty"],
)
def test_an_unsafe_id_is_replaced_not_echoed(
    client: TestClient, bad: str | bytes
) -> None:
    # a non-ASCII value has to be sent as raw bytes (httpx refuses str): what a hostile client could do
    response = client.get("/notes", headers={HEADER: bad})
    as_text = bad if isinstance(bad, str) else bad.decode("latin-1")
    assert response.headers[HEADER] != as_text
    assert len(response.headers[HEADER]) == 32


def test_the_id_is_on_errors_made_by_middleware_too(client: TestClient) -> None:
    wrong_type = client.post(
        "/auth/register",
        content="x",
        headers={HEADER: "mw-1", "Content-Type": "text/plain"},
    )
    assert wrong_type.status_code == 415
    assert wrong_type.headers[HEADER] == "mw-1"


def test_a_job_keeps_the_id_of_the_request_that_queued_it(
    client: TestClient, engine: Engine
) -> None:
    owner = make_user(client, "rishab")
    make_user(client, "priya")
    note_id = create(client, owner, "Plan")
    response = share(
        client, {**owner, HEADER: "req-from-share"}, note_id, "priya", "viewer"
    )
    assert response.status_code == 204
    with engine.connect() as conn:
        payloads = (
            conn.execute(
                text("SELECT payload FROM jobs WHERE kind = 'send_share_email'")
            )
            .scalars()
            .all()
        )
    assert [p["request_id"] for p in payloads] == ["req-from-share"]


def test_a_job_queued_outside_a_request_has_no_id(session: Session) -> None:
    PgJobQueue(session).enqueue(kind="demo", payload={"n": 1}, idempotency_key="k1")
    session.commit()
    stored = session.execute(text("SELECT payload FROM jobs")).scalar_one()
    assert stored == {"n": 1}


def test_the_worker_runs_and_logs_under_the_jobs_id(
    session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    request_id.install_log_field()
    queue = PgJobQueue(session)
    seen: list[str] = []

    def handler(job: Job) -> None:
        seen.append(request_id.current())
        logging.getLogger("notes_api.test").warning("inside the handler")

    with request_id.bound("req-from-api"):
        queue.enqueue(kind="demo", payload={"n": 1}, idempotency_key="k1")
    session.commit()

    with caplog.at_level(logging.INFO):
        assert process_one(queue, {"demo": handler}) is True

    assert seen == ["req-from-api"]
    ids_in_log = {
        getattr(r, "request_id", None)
        for r in caplog.records
        if "job " in r.getMessage()
    }
    assert ids_in_log == {"req-from-api"}
    inside = [r for r in caplog.records if r.getMessage() == "inside the handler"]
    assert [getattr(r, "request_id", None) for r in inside] == ["req-from-api"]
    assert request_id.current() == request_id.NO_REQUEST  # restored afterwards


@pytest.mark.parametrize("junk", [None, 42, "has space\nnewline", "x" * 65])
def test_a_garbage_id_in_a_job_is_ignored(junk: object) -> None:
    with request_id.bound(junk):
        assert request_id.current() == request_id.NO_REQUEST


def access_lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [
        (str(getattr(r, "request_id", None)), r.getMessage())
        for r in caplog.records
        if r.name == "notes_api.access"
    ]


def test_each_request_writes_one_access_line_with_its_id(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="notes_api.access"):
        client.get("/notes?q=topsecret", headers={HEADER: "acc-1"})
    [(rid, line)] = access_lines(caplog)
    assert rid == "acc-1"
    assert line.startswith("GET /notes 401 ")
    assert "topsecret" not in line  # no query strings


def test_the_access_line_cannot_be_split_by_an_encoded_newline(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="notes_api.access"):
        client.get("/nope%0AFAKE%20line")
    [(_, line)] = access_lines(caplog)
    assert "\n" not in line and "%0A" in line


def test_health_checks_are_not_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="notes_api.access"):
        client.get("/health/live")
    assert access_lines(caplog) == []
