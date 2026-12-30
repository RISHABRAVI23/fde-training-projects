"""Tagging as a job, with a real database and a fake model."""

import logging
import uuid
from collections.abc import Callable, Sequence
from typing import Annotated, Any

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from notes_api.db import make_session_factory
from notes_api.deps import get_note_store, get_session, tag_later
from notes_api.job_handlers import tagging_handlers
from notes_api.jobs import TAG_NOTE
from notes_api.main import app
from notes_api.model_client import ModelError
from notes_api.store import NoteRepo
from notes_api.store_pg import PgJobQueue, PgNoteStore
from notes_api.tagging import InvalidModelOutput, NoteTags, UnusableReply
from notes_api.worker import default_handlers, process_one
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import make_user
from tests.helpers import MovableClock

Headers = dict[str, str]


class FakeTagger:
    model = "fake-model"
    prompt_version = "tagging_v1"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []
        self.error: Exception | None = None
        self.meanwhile: Callable[[], object] = lambda: None

    def tag(self, title: str, body: str, allowed: Sequence[str]) -> NoteTags:
        self.calls.append((title, body, list(allowed)))
        self.meanwhile()
        if self.error is not None:
            raise self.error
        return NoteTags.model_validate(
            {"tags": ["work"], "summary": f"About {title}", "language": "en"},
            context={"allowed": allowed},
        )


@pytest.fixture
def tagger() -> FakeTagger:
    return FakeTagger()


@pytest.fixture
def work(engine: Engine, clock: MovableClock, tagger: FakeTagger) -> Callable[..., int]:
    """Play the worker: run every tagging job that is due."""

    def run(tagger: FakeTagger | None = tagger) -> int:
        ran = 0
        with make_session_factory(engine)() as s:
            while process_one(PgJobQueue(s), tagging_handlers(s, tagger, clock)):
                ran += 1
        return ran

    return run


@pytest.fixture
def rishab(client: TestClient, engine: Engine) -> Headers:
    """Signed in, with tagging switched on."""

    def store(session: Annotated[Session, Depends(get_session)]) -> NoteRepo:
        return PgNoteStore(session, on_text_saved=tag_later(PgJobQueue(session)))

    app.dependency_overrides[get_note_store] = store
    return make_user(client, "rishab")


def create(client: TestClient, who: Headers, title: str = "Plan", **more: Any) -> str:
    response = client.post("/notes", json={"title": title, **more}, headers=who)
    assert response.status_code == 201
    assert "ai" not in response.json()
    return str(response.json()["id"])


def edit(client: TestClient, who: Headers, note_id: str, **changes: Any) -> None:
    version = client.get(f"/notes/{note_id}", headers=who).headers["ETag"]
    response = client.patch(
        f"/notes/{note_id}", json=changes, headers={**who, "If-Match": version}
    )
    assert response.status_code == 200, response.text


def ai(client: TestClient, who: Headers, note_id: str) -> Any:
    return client.get(f"/notes/{note_id}", headers=who).json()["ai"]


def jobs(engine: Engine) -> list[tuple[str, str, str | None]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT kind, status, last_error FROM jobs ORDER BY created_at")
        )
        return [(row.kind, row.status, row.last_error) for row in rows]


def test_a_new_note_is_tagged_later(
    client: TestClient,
    engine: Engine,
    rishab: Headers,
    tagger: FakeTagger,
    work: Callable[..., int],
) -> None:
    note_id = create(client, rishab, "Plan", body="the text", tags=["garden"])
    assert jobs(engine) == [(TAG_NOTE, "queued", None)]
    assert ai(client, rishab, note_id) is None
    assert tagger.calls == []  # saving the note waited for no model

    assert work() == 1
    before = client.get(f"/notes/{note_id}", headers=rishab)
    assert before.json()["ai"] == {
        "tags": ["work"],
        "summary": "About Plan",
        "language": "en",
    }
    assert before.json()["tags"] == ["garden"]  # the user's own are untouched
    assert before.headers["ETag"] == '"1"'  # and an open edit is not refused
    [(title, body, allowed)] = tagger.calls
    assert (title, body) == ("Plan", "the text")
    assert allowed[0] == "work" and allowed[-1] == "garden"


def test_an_edit_hides_the_old_result_until_the_new_one(
    client: TestClient, rishab: Headers, work: Callable[..., int]
) -> None:
    note_id = create(client, rishab)
    work()
    edit(client, rishab, note_id, title="New plan")
    assert ai(client, rishab, note_id) is None
    assert work() == 1
    assert ai(client, rishab, note_id)["summary"] == "About New plan"


def test_changing_only_the_tags_costs_nothing(
    client: TestClient, rishab: Headers, work: Callable[..., int]
) -> None:
    note_id = create(client, rishab)
    work()
    edit(client, rishab, note_id, tags=["home"])
    assert work() == 0
    assert ai(client, rishab, note_id) is not None


def test_quick_edits_and_repeated_jobs_call_the_model_once(
    client: TestClient,
    rishab: Headers,
    tagger: FakeTagger,
    work: Callable[..., int],
) -> None:
    note_id = create(client, rishab)
    edit(client, rishab, note_id, body="one")
    edit(client, rishab, note_id, body="two")
    assert work() == 3
    assert [body for _, body, _ in tagger.calls] == ["two"]


def test_an_edit_during_the_call_drops_the_answer(
    client: TestClient,
    rishab: Headers,
    tagger: FakeTagger,
    work: Callable[..., int],
) -> None:
    note_id = create(client, rishab)

    def edit_once() -> None:
        tagger.meanwhile = lambda: None
        edit(client, rishab, note_id, body="changed")

    tagger.meanwhile = edit_once
    assert work() == 2  # the edit queued its own job
    assert [body for _, body, _ in tagger.calls] == ["", "changed"]
    assert ai(client, rishab, note_id) is not None


def test_a_note_deleted_before_or_during_the_call(
    client: TestClient,
    engine: Engine,
    rishab: Headers,
    tagger: FakeTagger,
    work: Callable[..., int],
) -> None:
    before, during = create(client, rishab, "a"), create(client, rishab, "b")
    client.delete(f"/notes/{before}", headers=rishab)
    tagger.meanwhile = lambda: client.delete(f"/notes/{during}", headers=rishab)
    assert work() == 2
    assert len(tagger.calls) == 1
    assert [status for _, status, _ in jobs(engine)] == ["done", "done"]


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (InvalidModelOutput("invalid after one repair"), "dead"),
        (UnusableReply("the model stopped with refusal"), "dead"),
        (ModelError("internal", "x", retryable=False), "dead"),
        (ModelError("upstream_error", "x", retryable=True), "queued"),
        (TimeoutError(), "queued"),
    ],
)
def test_a_failing_model_never_harms_the_note(
    error: Exception,
    status: str,
    client: TestClient,
    engine: Engine,
    rishab: Headers,
    tagger: FakeTagger,
    work: Callable[..., int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    tagger.error = error
    note_id = create(client, rishab, body="PRIVATE")
    assert work() == 1
    [(_, found, last_error)] = jobs(engine)
    assert found == status
    assert "failed" in caplog.text  # never silent
    assert "PRIVATE" not in caplog.text + str(last_error)
    edit(client, rishab, note_id, body="still works")
    assert ai(client, rishab, note_id) is None


def test_a_failing_save_does_not_log_the_summary(
    client: TestClient,
    engine: Engine,
    rishab: Headers,
    tagger: FakeTagger,
    work: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Database errors quote the values of the statement unless they are told not to."""
    # model_construct skips our checks; Postgres itself refuses the \\x00
    bad = NoteTags.model_construct(tags=[], summary="PRIVATE \x00", language="en")
    monkeypatch.setattr(tagger, "tag", lambda *_args: bad)
    create(client, rishab)
    assert work() == 1
    [(_, status, last_error)] = jobs(engine)
    assert status == "queued"
    assert "PRIVATE" not in caplog.text + str(last_error)


def test_only_the_owner_sees_suggestions(
    client: TestClient, rishab: Headers, work: Callable[..., int]
) -> None:
    priya = make_user(client, "priya")
    note_id = create(client, rishab)
    work()
    client.put(
        f"/notes/{note_id}/shares/priya", json={"role": "editor"}, headers=rishab
    )
    assert ai(client, priya, note_id) is None
    assert ai(client, rishab, note_id) is not None


def test_allowed_tags_never_come_from_another_user(
    client: TestClient,
    rishab: Headers,
    tagger: FakeTagger,
    work: Callable[..., int],
) -> None:
    priya = make_user(client, "priya")
    create(client, priya, "hers", tags=["divorce"])
    create(client, rishab, "his", tags=["garden"])
    work()
    his = next(allowed for title, _, allowed in tagger.calls if title == "his")
    assert "garden" in his and "divorce" not in his


def test_a_change_that_is_not_saved_leaves_no_job(
    client: TestClient, engine: Engine, rishab: Headers
) -> None:
    note_id = create(client, rishab)
    stale = client.patch(
        f"/notes/{note_id}", json={"title": "x"}, headers={**rishab, "If-Match": '"9"'}
    )
    assert stale.status_code == 412
    assert len(jobs(engine)) == 1  # only the one for creating it


def test_an_edit_that_collides_and_starts_over_keeps_its_job(
    client: TestClient, engine: Engine, rishab: Headers
) -> None:
    """Postgres may abort an edit, and the store then does it again from the start."""

    class Deadlock(Exception):
        sqlstate = "40P01"

    note_id = uuid.UUID(create(client, rishab))
    attempts = 0
    with make_session_factory(engine)() as s:
        queue = tag_later(PgJobQueue(s))

        def collide_once(note_id: uuid.UUID, version: int) -> None:
            nonlocal attempts
            attempts += 1
            queue(note_id, version)
            if attempts == 1:
                raise DBAPIError("", {}, Deadlock())

        store = PgNoteStore(s, on_text_saved=collide_once)
        store.update(note_id, expected_version=1, title="new")
    assert attempts == 2
    assert len(jobs(engine)) == 2  # one for creating it, one for the edit


def test_switched_off_after_queueing_sends_nothing(
    client: TestClient, engine: Engine, rishab: Headers, work: Callable[..., int]
) -> None:
    create(client, rishab)
    assert work(None) == 1
    assert jobs(engine) == [(TAG_NOTE, "done", None)]


def test_off_by_default(client: TestClient, engine: Engine) -> None:
    del app.dependency_overrides[get_note_store]  # the app's real wiring
    create(client, make_user(client, "rishab"))
    assert jobs(engine) == []


def test_the_real_wiring_queues_when_on(
    client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTO_TAGGING", "on")
    monkeypatch.setenv("MODEL_URL", "http://127.0.0.1:1")  # nothing listens there
    del app.dependency_overrides[get_note_store]
    create(client, make_user(client, "rishab"))
    assert jobs(engine) == [(TAG_NOTE, "queued", None)]


def test_the_real_worker_with_an_unreachable_model(
    client: TestClient,
    engine: Engine,
    rishab: Headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("notes_api.model_client._backoff", lambda _attempt: 0.0)
    monkeypatch.setenv("AUTO_TAGGING", "on")
    monkeypatch.setenv("MODEL_URL", "http://127.0.0.1:1")
    caplog.set_level(logging.INFO)
    note_id = create(client, rishab)
    with make_session_factory(engine)() as s:
        assert process_one(PgJobQueue(s), default_handlers(s))
    [(_, status, error)] = jobs(engine)
    assert status == "queued"
    assert error is not None and error.startswith("ModelError")
    assert ai(client, rishab, note_id) is None
