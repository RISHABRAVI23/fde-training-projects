"""Two people edit the same note at the same moment: exactly one edit wins, the other gets 412.

These use real threads and real database sessions (each request gets its own session), so they
can tell a lost update from a safe write. A lost update = both requests answer 200 and one
person's change silently disappears.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_user
from tests.test_integration_pg import run_together


def make_note(client: TestClient, headers: dict[str, str]) -> str:
    """Create a note and return its URL."""
    note = client.post(
        "/notes", json={"title": "t", "body": "", "tags": []}, headers=headers
    ).json()
    return f"/notes/{note['id']}"


# ---------- the ETag is the note's version ----------


def test_create_and_get_return_the_version_as_an_etag(client: TestClient) -> None:
    me = make_user(client)
    created = client.post(
        "/notes", json={"title": "t", "body": "", "tags": []}, headers=me
    )
    assert created.headers["ETag"] == '"1"'  # a new note starts at version 1

    fetched = client.get(f"/notes/{created.json()['id']}", headers=me)
    assert fetched.headers["ETag"] == '"1"'


def test_patch_with_the_current_version_works_and_bumps_the_etag(
    client: TestClient,
) -> None:
    me = make_user(client)
    url = make_note(client, me)

    response = client.patch(
        url, json={"title": "new"}, headers={**me, "If-Match": '"1"'}
    )

    assert response.status_code == 200
    assert response.headers["ETag"] == '"2"'


def test_a_patch_that_changes_nothing_keeps_the_version(client: TestClient) -> None:
    me = make_user(client)
    url = make_note(client, me)

    response = client.patch(url, json={}, headers={**me, "If-Match": '"1"'})

    assert response.status_code == 200
    assert response.headers["ETag"] == '"1"'


# ---------- the two failure answers ----------


def test_patch_without_if_match_is_428(client: TestClient) -> None:
    me = make_user(client)
    url = make_note(client, me)

    response = client.patch(url, json={"title": "new"}, headers=me)

    assert response.status_code == 428
    assert response.json()["error"]["code"] == "precondition_required"


def test_patch_with_a_stale_version_is_412_and_changes_nothing(
    client: TestClient,
) -> None:
    me = make_user(client)
    url = make_note(client, me)
    client.patch(
        url, json={"title": "first"}, headers={**me, "If-Match": '"1"'}
    )  # now v2

    response = client.patch(
        url, json={"title": "second"}, headers={**me, "If-Match": '"1"'}
    )

    assert response.status_code == 412
    assert response.json()["error"]["code"] == "precondition_failed"
    assert client.get(url, headers=me).json()["title"] == "first"  # not overwritten


@pytest.mark.parametrize("bad", ["1", "abc", "*", 'W/"1"', '"abc"', '"0"', '"-3"', ""])
def test_a_malformed_if_match_is_400(client: TestClient, bad: str) -> None:
    me = make_user(client)
    url = make_note(client, me)

    response = client.patch(url, json={"title": "new"}, headers={**me, "If-Match": bad})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_if_match"


def test_patching_a_deleted_note_is_404_not_412(client: TestClient) -> None:
    me = make_user(client)
    url = make_note(client, me)
    client.delete(url, headers=me)

    response = client.patch(
        url, json={"title": "new"}, headers={**me, "If-Match": '"1"'}
    )

    assert response.status_code == 404


def test_patching_a_note_that_never_existed_is_404(client: TestClient) -> None:
    me = make_user(client)

    response = client.patch(
        f"/notes/{uuid.uuid4()}", json={"title": "x"}, headers={**me, "If-Match": '"1"'}
    )

    assert response.status_code == 404


# ---------- two people at once ----------


def test_two_edits_with_the_same_version_only_one_wins(client: TestClient) -> None:
    me = make_user(client)
    note = client.post(
        "/notes", json={"title": "t", "body": "", "tags": []}, headers=me
    ).json()
    url = f"/notes/{note['id']}"

    def edit(title: str) -> int:
        # both callers claim to have read version 1 (a new note starts at version 1)
        headers = {**me, "If-Match": '"1"'}
        return int(
            client.patch(url, json={"title": title}, headers=headers).status_code
        )

    statuses = run_together(lambda: edit("A"), lambda: edit("B"))

    assert sorted(statuses) == [200, 412]


# ---------- when the database keeps colliding ----------


def test_an_edit_that_keeps_colliding_is_503_with_retry_after(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from notes_api.store_pg import PgNoteStore
    from sqlalchemy.exc import DBAPIError

    class FakeDeadlock(Exception):
        sqlstate = "40P01"

    def always_deadlocks(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        raise DBAPIError("UPDATE notes ...", {}, FakeDeadlock("deadlock detected"))

    me = make_user(client)
    url = make_note(client, me)
    monkeypatch.setattr(PgNoteStore, "_update_once", always_deadlocks)

    response = client.patch(
        url, json={"title": "new"}, headers={**me, "If-Match": '"1"'}
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "temporarily_unavailable"
    assert response.headers["Retry-After"] == "1"
