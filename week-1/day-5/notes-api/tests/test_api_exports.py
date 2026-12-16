"""Exports through HTTP and the worker: ask, wait, download, and survive crashes.

The guide's question: "a user clicks Export and the worker crashes halfway through. What happens
next, and how does the system make sure they get exactly one export?" The crash tests below are
the answer, run for real.
"""

import hashlib
import io
import threading
import time
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from notes_api import exports
from notes_api.db import make_session_factory
from notes_api.job_handlers import export_handlers
from notes_api.store import Note
from notes_api.store_pg import PgExportStore, PgJobQueue
from notes_api.worker import process_one
from sqlalchemy import Engine, text

from tests.conftest import make_user
from tests.helpers import Deliver, MovableClock
from tests.test_api_sharing import create, share

Headers = dict[str, str]


def request_export(client: TestClient, headers: Headers) -> Any:
    return client.post("/exports", headers=headers)


def zip_names(content: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return sorted(archive.namelist())


def zips_in(folder: Path) -> list[Path]:
    return sorted(folder.glob("*.zip"))


def leftovers_in(folder: Path) -> list[Path]:
    return sorted(folder.glob("*.part"))


def run_one_job(
    engine: Engine, folder: Path, clock: MovableClock, *, retry_in: timedelta
) -> bool:
    """One worker step by hand, so a test controls what a failed attempt costs in waiting."""
    with make_session_factory(engine)() as session:
        return process_one(
            PgJobQueue(session),
            export_handlers(session, folder, clock),
            delay=lambda attempts: retry_in,
        )


def make_due_now(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET run_after = now() - interval '1 minute'"))


@pytest.fixture
def rishab(client: TestClient) -> Headers:
    return make_user(client, "rishab")


@pytest.fixture
def priya(client: TestClient) -> Headers:
    return make_user(client, "priya")


# ---------- asking for an export ----------


def test_requesting_an_export_answers_202_and_builds_nothing_yet(
    client: TestClient, export_folder: Path, rishab: Headers
) -> None:
    create(client, rishab, "Plan")
    response = request_export(client, rishab)
    assert response.status_code == 202
    body = response.json()
    assert (body["status"], body["finished_at"], body["download_url"]) == (
        "queued",
        None,
        None,
    )
    assert response.headers["Location"] == f"/exports/{body['id']}"
    assert zips_in(export_folder) == []  # the request returned before any work was done


def test_the_worker_builds_it_and_the_user_downloads_it(
    client: TestClient, deliver: Deliver, rishab: Headers
) -> None:
    create(client, rishab, "Plan")
    create(client, rishab, "Groceries")
    export = request_export(client, rishab).json()
    assert deliver() == 1

    status = client.get(f"/exports/{export['id']}", headers=rishab).json()
    assert status["status"] == "done"
    assert status["finished_at"] is not None
    assert status["download_url"] == f"/exports/{export['id']}/download"

    download = client.get(status["download_url"], headers=rishab)
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/zip"
    assert "notes-export.zip" in download.headers["content-disposition"]
    names = zip_names(download.content)
    assert len(names) == 2
    assert any(n.startswith("plan-") for n in names)
    assert any(n.startswith("groceries-") for n in names)


def test_an_export_holds_only_the_callers_own_notes(
    client: TestClient, deliver: Deliver, rishab: Headers, priya: Headers
) -> None:
    mine = create(client, rishab, "Mine")
    theirs = create(client, priya, "Hers")
    create(client, priya, "Shared with me")
    share(client, priya, theirs, "rishab", "viewer")
    export = request_export(client, rishab).json()
    deliver()
    names = zip_names(
        client.get(f"/exports/{export['id']}/download", headers=rishab).content
    )
    assert len(names) == 1 and names[0].startswith("mine-")
    assert mine  # created, and the only one exported


def test_a_second_request_while_one_is_pending_returns_the_same_export(
    client: TestClient, engine: Engine, rishab: Headers
) -> None:
    first = request_export(client, rishab).json()
    second = request_export(client, rishab).json()
    assert second["id"] == first["id"]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM exports")).scalar() == 1
        assert conn.execute(text("SELECT count(*) FROM jobs")).scalar() == 1


def test_after_one_finishes_a_new_request_starts_a_fresh_export(
    client: TestClient, deliver: Deliver, rishab: Headers
) -> None:
    first = request_export(client, rishab).json()
    deliver()
    second = request_export(client, rishab).json()
    assert second["id"] != first["id"]
    assert second["status"] == "queued"


def test_two_users_exports_do_not_block_each_other(
    client: TestClient, rishab: Headers, priya: Headers
) -> None:
    a = request_export(client, rishab).json()
    b = request_export(client, priya).json()
    assert a["id"] != b["id"]


# ---------- who may see an export ----------


def test_someone_elses_export_is_a_404_for_status_and_download(
    client: TestClient, deliver: Deliver, rishab: Headers, priya: Headers
) -> None:
    export = request_export(client, rishab).json()
    deliver()
    for path in (f"/exports/{export['id']}", f"/exports/{export['id']}/download"):
        response = client.get(path, headers=priya)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "export_not_found"


def test_an_unknown_export_is_a_404(client: TestClient, rishab: Headers) -> None:
    response = client.get(f"/exports/{uuid.uuid4()}", headers=rishab)
    assert response.status_code == 404
    # the same body as someone else's export: no way to tell the two apart


def test_a_malformed_export_id_is_a_422(client: TestClient, rishab: Headers) -> None:
    assert client.get("/exports/not-a-uuid", headers=rishab).status_code == 422


# ---------- downloading too early, or after failure ----------


def test_downloading_before_it_is_ready_is_a_409_with_retry_after(
    client: TestClient, rishab: Headers
) -> None:
    export = request_export(client, rishab).json()
    response = client.get(f"/exports/{export['id']}/download", headers=rishab)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "export_not_ready"
    assert response.headers["Retry-After"] == "5"


def test_a_job_that_died_shows_as_failed_and_a_new_request_retries(
    client: TestClient, engine: Engine, rishab: Headers
) -> None:
    export = request_export(client, rishab).json()
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status = 'dead'"))
    assert client.get(f"/exports/{export['id']}", headers=rishab).json()["status"] == (
        "failed"
    )
    download = client.get(f"/exports/{export['id']}/download", headers=rishab)
    assert (download.status_code, download.json()["error"]["code"]) == (
        409,
        "export_failed",
    )
    retry = request_export(
        client, rishab
    ).json()  # a failed export does not block a new one
    assert retry["id"] != export["id"] and retry["status"] == "queued"


def test_a_finished_export_whose_file_vanished_is_a_410(
    client: TestClient, deliver: Deliver, export_folder: Path, rishab: Headers
) -> None:
    export = request_export(client, rishab).json()
    deliver()
    for file in zips_in(export_folder):
        file.unlink()
    response = client.get(f"/exports/{export['id']}/download", headers=rishab)
    assert response.status_code == 410
    assert response.json()["error"]["code"] == "export_gone"


def test_too_many_notes_fails_the_job_at_once(
    client: TestClient,
    engine: Engine,
    export_folder: Path,
    clock: MovableClock,
    rishab: Headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create(client, rishab, "One")
    create(client, rishab, "Two")
    monkeypatch.setattr("notes_api.job_handlers.MAX_EXPORT_NOTES", 1)
    export = request_export(client, rishab).json()
    run_one_job(engine, export_folder, clock, retry_in=timedelta(minutes=1))
    status = client.get(f"/exports/{export['id']}", headers=rishab).json()["status"]
    assert status == "failed"  # no retries: trying again could not help
    assert zips_in(export_folder) == []


# ---------- the guide's question: crashes ----------


def three_notes(client: TestClient, headers: Headers) -> None:
    for title in ("A", "B", "C"):
        create(client, headers, title)


def test_a_crash_halfway_is_retried_and_ends_with_exactly_one_complete_export(
    client: TestClient,
    engine: Engine,
    export_folder: Path,
    clock: MovableClock,
    rishab: Headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    three_notes(client, rishab)
    export = request_export(client, rishab).json()

    real = exports.markdown_for
    calls: list[str] = []

    def dies_on_the_second_note(note: Note) -> str:
        calls.append(note.title)
        if len(calls) == 2:
            raise OSError("the worker's disk filled up halfway")
        return real(note)

    monkeypatch.setattr(exports, "markdown_for", dies_on_the_second_note)
    run_one_job(engine, export_folder, clock, retry_in=timedelta(minutes=1))

    # what the user sees right after the crash: still waiting, nothing half-built anywhere
    assert client.get(f"/exports/{export['id']}", headers=rishab).json()["status"] == (
        "queued"
    )
    assert zips_in(export_folder) == [] and leftovers_in(export_folder) == []

    monkeypatch.setattr(exports, "markdown_for", real)  # the disk problem goes away
    make_due_now(engine)  # skip the retry wait
    run_one_job(engine, export_folder, clock, retry_in=timedelta(minutes=1))

    assert client.get(f"/exports/{export['id']}", headers=rishab).json()["status"] == (
        "done"
    )
    assert len(zips_in(export_folder)) == 1 and leftovers_in(export_folder) == []
    download = client.get(f"/exports/{export['id']}/download", headers=rishab)
    assert len(zip_names(download.content)) == 3
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM exports")).scalar() == 1


def test_a_worker_killed_after_writing_the_file_still_gives_one_identical_export(
    client: TestClient,
    engine: Engine,
    export_folder: Path,
    clock: MovableClock,
    rishab: Headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The nastiest moment: the zip is complete on disk, but 'finished' was never recorded."""
    three_notes(client, rishab)
    export = request_export(client, rishab).json()

    real_mark = PgExportStore.mark_finished
    attempts: list[int] = []

    def dies_before_recording(self: PgExportStore, *a: Any, **kw: Any) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("worker killed before it could record the result")
        real_mark(self, *a, **kw)

    monkeypatch.setattr(PgExportStore, "mark_finished", dies_before_recording)
    run_one_job(engine, export_folder, clock, retry_in=timedelta(minutes=1))

    [first_file] = zips_in(export_folder)  # the file IS there ...
    first_hash = hashlib.sha256(first_file.read_bytes()).hexdigest()
    assert client.get(f"/exports/{export['id']}", headers=rishab).json()["status"] == (
        "queued"
    )  # ... but the user is not told yet

    make_due_now(engine)
    run_one_job(engine, export_folder, clock, retry_in=timedelta(minutes=1))

    [second_file] = zips_in(export_folder)  # still exactly one file, same name
    assert second_file == first_file
    assert hashlib.sha256(second_file.read_bytes()).hexdigest() == first_hash
    assert client.get(f"/exports/{export['id']}", headers=rishab).json()["status"] == (
        "done"
    )


def test_a_job_delivered_twice_after_success_changes_nothing(
    client: TestClient,
    engine: Engine,
    deliver: Deliver,
    export_folder: Path,
    rishab: Headers,
) -> None:
    create(client, rishab, "Plan")
    request_export(client, rishab)
    deliver()
    [file] = zips_in(export_folder)
    before = (file.read_bytes(), file.stat().st_mtime_ns)

    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status = 'queued', attempts = 0"))
    assert deliver() == 1  # handed out again ...

    [same_file] = zips_in(export_folder)
    assert (
        same_file.read_bytes(),
        same_file.stat().st_mtime_ns,
    ) == before  # ... and skipped


# ---------- two clicks at the same moment ----------


def test_two_simultaneous_starts_for_one_user_create_one_export(
    client: TestClient, engine: Engine, rishab: Headers
) -> None:
    with engine.connect() as conn:
        user_id = conn.execute(
            text("SELECT id FROM users WHERE username = 'rishab'")
        ).scalar_one()
    factory = make_session_factory(engine)
    results: dict[str, tuple[uuid.UUID, bool]] = {}

    with factory() as first_session, factory() as second_session:
        first = PgExportStore(first_session)
        started, created_first = first.start(
            user_id
        )  # holds the user's lock, uncommitted
        results["first"] = (started.id, created_first)

        def second_click() -> None:
            export, created = PgExportStore(second_session).start(user_id)
            results["second"] = (export.id, created)
            second_session.commit()

        thread = threading.Thread(target=second_click)
        thread.start()
        time.sleep(0.4)
        assert "second" not in results  # the second click is waiting for the first
        first.commit()
        thread.join(timeout=5)

    assert results["first"][1] is True and results["second"][1] is False
    assert results["first"][0] == results["second"][0]
