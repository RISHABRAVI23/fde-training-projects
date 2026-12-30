"""The /notes endpoints, tested against CONTRACT.md: every status code, the order of checks, and the examples."""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from notes_api.deps import current_user, get_note_store
from notes_api.main import app
from notes_api.store import User

from tests.conftest import make_user
from tests.helpers import (
    TEST_DATABASE_URL,
    TEST_JWT_SECRET,
    TEST_REDIS_URL,
    if_match,
)

JSON = {"Content-Type": "application/json"}


def create(
    client: TestClient, headers: dict[str, str], **fields: Any
) -> dict[str, Any]:
    body = {"title": "t", **fields}
    response = client.post("/notes", json=body, headers=headers)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


def code_of(response: Any) -> str:
    return str(response.json()["error"]["code"])


def share(
    client: TestClient, owner: dict[str, str], note_id: str, username: str, role: str
) -> None:
    response = client.put(
        f"/notes/{note_id}/shares/{username}", json={"role": role}, headers=owner
    )
    assert response.status_code == 204, response.text


# ---------- POST /notes ----------


def test_create_201_location_and_full_note(client: TestClient) -> None:
    me = make_user(client)
    response = client.post(
        "/notes",
        json={"title": "Buy milk", "tags": ["Shopping", "home", "shopping"]},
        headers=me,
    )
    assert response.status_code == 201
    note = response.json()
    assert set(note) == {
        "id",
        "author",
        "title",
        "body",
        "tags",
        "created_at",
        "updated_at",
    }
    assert note["author"] == "rishab"
    assert note["body"] == ""
    assert note["tags"] == ["shopping", "home"]
    assert note["created_at"] == note["updated_at"]
    assert response.headers["location"] == f"/notes/{note['id']}"
    # the author's email is private: it never appears in a note
    assert "rishab@example.com" not in response.text


@pytest.mark.parametrize(
    "headers",
    [
        {},  # missing header
        {"Authorization": "Basic cmlzaGFiOnB3"},  # wrong scheme
        {"Authorization": "Bearer"},  # scheme but no token
        {"Authorization": "Bearer not-a-jwt"},
        {"X-User-Id": str(uuid.uuid4())},  # the old header means nothing now
    ],
)
def test_create_without_valid_identity_401(
    client: TestClient, headers: dict[str, str]
) -> None:
    response = client.post("/notes", json={"title": "t"}, headers=headers)
    assert response.status_code == 401
    assert code_of(response) == "unauthenticated"


@pytest.mark.parametrize(
    "body",
    [
        {},  # missing title
        {"title": 123},  # wrong type
        {"title": "x" * 76},  # too long
        {"title": "   "},  # whitespace-only
        {
            "title": "t",
            "author": "someone_else",
        },  # unknown field: can't fake the author
        {"title": "t", "tags": [f"t{i}" for i in range(11)]},  # 11 tags
    ],
)
def test_create_invalid_body_422(client: TestClient, body: dict[str, Any]) -> None:
    response = client.post("/notes", json=body, headers=make_user(client))
    assert response.status_code == 422
    assert code_of(response) == "validation_error"


def test_create_malformed_json_422(client: TestClient) -> None:
    me = make_user(client)
    response = client.post("/notes", content=b'{"title": ', headers={**JSON, **me})
    assert response.status_code == 422


def test_create_huge_payload_413(client: TestClient) -> None:
    me = make_user(client)
    response = client.post(
        "/notes", json={"title": "t", "body": "x" * 5000}, headers=me
    )
    assert response.status_code == 413
    assert code_of(response) == "payload_too_large"


@pytest.mark.parametrize(
    "content_type", ["text/plain", "application/x-www-form-urlencoded", None]
)
def test_create_wrong_content_type_415(
    client: TestClient, content_type: str | None
) -> None:
    me = make_user(client)
    headers = {**me, "Content-Type": content_type} if content_type else me
    response = client.post("/notes", content=b'{"title": "t"}', headers=headers)
    assert response.status_code == 415
    assert code_of(response) == "unsupported_media_type"


# ---------- the order of checks: 413/415 -> 401 -> 422 -> 404 -> 403 ----------


def test_order_413_beats_401(client: TestClient) -> None:
    response = client.post("/notes", json={"title": "x" * 5000})  # huge AND no header
    assert response.status_code == 413


def test_order_415_beats_401(client: TestClient) -> None:
    response = client.post(
        "/notes", content=b"hi", headers={"Content-Type": "text/plain"}
    )
    assert response.status_code == 415


def test_order_401_beats_422_for_broken_json(client: TestClient) -> None:
    # no X-User-Id header AND broken JSON
    response = client.post("/notes", content=b'{"title": ', headers=JSON)
    assert response.status_code == 401


def test_order_401_beats_422_for_bad_note_id(client: TestClient) -> None:
    response = client.patch("/notes/not-a-uuid", json={})
    assert response.status_code == 401


def test_order_422_beats_404(client: TestClient) -> None:
    me = make_user(client)
    response = client.patch(f"/notes/{uuid.uuid4()}", json={"title": ""}, headers=me)
    assert response.status_code == 422  # invalid body on a note that doesn't exist


def test_order_404_beats_403(client: TestClient) -> None:
    make_user(client, "rishab")
    priya = make_user(client, "priya")
    response = client.delete(f"/notes/{uuid.uuid4()}", headers=priya)
    assert response.status_code == 404


# ---------- GET /notes/{id} ----------


def test_get_one_returns_the_note_to_its_author(client: TestClient) -> None:
    me = make_user(client)
    note = create(client, me)
    response = client.get(f"/notes/{note['id']}", headers=me)
    assert response.status_code == 200
    assert response.json() == {**note, "ai": None}


def test_get_one_requires_login(client: TestClient) -> None:
    """Phase 3: reading is no longer public."""
    note = create(client, make_user(client))
    response = client.get(f"/notes/{note['id']}")
    assert response.status_code == 401


def test_get_unknown_404(client: TestClient) -> None:
    response = client.get(f"/notes/{uuid.uuid4()}", headers=make_user(client))
    assert response.status_code == 404
    assert code_of(response) == "note_not_found"


def test_get_bad_uuid_422(client: TestClient) -> None:
    response = client.get("/notes/abc", headers=make_user(client))
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["field"] == "note_id"


# ---------- GET /notes ----------


def test_list_empty(client: TestClient) -> None:
    response = client.get("/notes", headers=make_user(client))
    assert response.status_code == 200
    assert response.json() == {"items": [], "offset": 0, "limit": 20, "total": 0}


def test_list_newest_first_with_pagination(client: TestClient) -> None:
    me = make_user(client)
    for i in range(5):
        create(client, me, title=f"n{i}")
    data = client.get("/notes", params={"offset": 1, "limit": 2}, headers=me).json()
    assert [n["title"] for n in data["items"]] == ["n3", "n2"]
    assert (data["offset"], data["limit"], data["total"]) == (1, 2, 5)


def test_list_tag_ranking_through_the_api(client: TestClient) -> None:
    me = make_user(client)
    create(client, me, title="one", tags=["work"])
    create(client, me, title="both", tags=["work", "urgent"])
    create(client, me, title="neither", tags=["home"])
    data = client.get("/notes?tag=Work&tag=urgent", headers=me).json()
    assert [n["title"] for n in data["items"]] == ["both", "one"]
    assert data["total"] == 2


def test_list_q_and_author_filters(client: TestClient) -> None:
    rishab = make_user(client, "rishab")
    priya = make_user(client, "priya")
    create(client, rishab, title="Buy MILK")
    shared = create(client, priya, title="milk too")
    create(client, rishab, title="other")
    share(client, priya, shared["id"], "rishab", "viewer")
    data = client.get("/notes", params={"q": "milk"}, headers=rishab).json()
    assert [n["title"] for n in data["items"]] == ["milk too", "Buy MILK"]
    data = client.get(
        "/notes", params={"q": "milk", "author": "RISHAB"}, headers=rishab
    ).json()
    assert [n["title"] for n in data["items"]] == ["Buy MILK"]
    nobody = client.get("/notes", params={"author": "nobody"}, headers=rishab)
    assert nobody.json()["total"] == 0


@pytest.mark.parametrize(
    "params",
    [{"offset": -1}, {"limit": 0}, {"limit": 101}, {"limit": "abc"}, {"offset": "1.5"}],
)
def test_list_bad_query_values_422(client: TestClient, params: dict[str, Any]) -> None:
    response = client.get("/notes", params=params, headers=make_user(client))
    assert response.status_code == 422
    assert response.json()["error"]["message"] == "Request is invalid."


def test_list_offset_past_end_is_empty_200(client: TestClient) -> None:
    me = make_user(client)
    create(client, me)
    data = client.get("/notes", params={"offset": 99}, headers=me).json()
    assert (data["items"], data["total"]) == ([], 1)


# ---------- PATCH /notes/{id} ----------


def test_patch_changes_only_sent_fields(client: TestClient) -> None:
    me = make_user(client)
    note = create(client, me, title="old", body="keep", tags=["a"])
    response = client.patch(
        f"/notes/{note['id']}", json={"title": "new"}, headers=if_match(me)
    )
    assert response.status_code == 200
    updated = response.json()
    assert (updated["title"], updated["body"], updated["tags"]) == (
        "new",
        "keep",
        ["a"],
    )
    assert updated["created_at"] == note["created_at"]
    assert updated["updated_at"] > note["updated_at"]


def test_patch_empty_body_200_unchanged(client: TestClient) -> None:
    me = make_user(client)
    note = create(client, me)
    response = client.patch(f"/notes/{note['id']}", json={}, headers=if_match(me))
    assert response.status_code == 200
    assert response.json() == note  # updated_at did NOT change


def test_patch_tags_empty_list_clears(client: TestClient) -> None:
    me = make_user(client)
    note = create(client, me, tags=["a", "b"])
    response = client.patch(
        f"/notes/{note['id']}", json={"tags": []}, headers=if_match(me)
    )
    assert response.json()["tags"] == []


def test_patch_explicit_null_422(client: TestClient) -> None:
    me = make_user(client)
    note = create(client, me)
    response = client.patch(f"/notes/{note['id']}", json={"title": None}, headers=me)
    assert response.status_code == 422


def test_patch_someone_elses_unshared_note_404(client: TestClient) -> None:
    """D1: priya can't see the note, so she can't even learn that it exists."""
    rishab = make_user(client, "rishab")
    note = create(client, rishab)
    priya = make_user(client, "priya")
    response = client.patch(
        f"/notes/{note['id']}", json={"title": "Hacked"}, headers=if_match(priya)
    )
    assert response.status_code == 404
    assert code_of(response) == "note_not_found"
    assert client.get(f"/notes/{note['id']}", headers=rishab).json()["title"] == "t"


def test_patch_unknown_note_404(client: TestClient) -> None:
    response = client.patch(
        f"/notes/{uuid.uuid4()}", json={}, headers=if_match(make_user(client))
    )
    assert response.status_code == 404


def test_patch_wrong_content_type_415(client: TestClient) -> None:
    me = make_user(client)
    note = create(client, me)
    response = client.patch(
        f"/notes/{note['id']}",
        content=b"{}",
        headers={**me, "Content-Type": "text/plain"},
    )
    assert response.status_code == 415


# ---------- DELETE /notes/{id} ----------


def test_delete_204_then_404(client: TestClient) -> None:
    me = make_user(client)
    note = create(client, me)
    first = client.delete(f"/notes/{note['id']}", headers=me)
    assert first.status_code == 204
    assert first.content == b""
    second = client.delete(f"/notes/{note['id']}", headers=me)
    assert second.status_code == 404
    assert client.get(f"/notes/{note['id']}", headers=me).status_code == 404


def test_delete_someone_elses_unshared_note_404(client: TestClient) -> None:
    note = create(client, make_user(client, "rishab"))
    response = client.delete(f"/notes/{note['id']}", headers=make_user(client, "priya"))
    assert response.status_code == 404


def test_delete_without_header_401(client: TestClient) -> None:
    note = create(client, make_user(client))
    assert client.delete(f"/notes/{note['id']}").status_code == 401


def test_delete_bad_uuid_422(client: TestClient) -> None:
    response = client.delete("/notes/abc", headers=make_user(client))
    assert response.status_code == 422


# ---------- 405 and 500 ----------


def test_put_is_405(client: TestClient) -> None:
    response = client.put(f"/notes/{uuid.uuid4()}", json={"title": "t"})
    assert response.status_code == 405
    assert code_of(response) == "method_not_allowed"


def test_unexpected_error_500_without_internal_details(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # this test builds its own client, so it sets what the app checks at startup itself
    monkeypatch.setenv("JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("REDIS_URL", TEST_REDIS_URL)
    monkeypatch.setenv("EXPORT_DIR", str(tmp_path / "exports"))

    def broken_store() -> None:
        raise RuntimeError("secret internal detail")

    app.dependency_overrides[get_note_store] = broken_store
    # a fake caller, so the request gets past authentication to the broken store
    app.dependency_overrides[current_user] = lambda: User(
        id=uuid.uuid4(), username="rishab", created_at=datetime.now(UTC)
    )
    try:
        # raise_server_exceptions=False: get the 500 RESPONSE instead of the test crashing with the exception
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get("/notes", headers={"X-Request-ID": "boom-1"})
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 500
    assert (
        response.headers["X-Request-ID"] == "boom-1"
    )  # so a support ticket can quote it
    assert code_of(response) == "internal_error"
    assert "secret" not in response.text
    # the access line says 500 even though no response passed through the id middleware
    assert any("GET /notes 500 " in r.getMessage() for r in caplog.records)


# ---------- the contract's examples (section 5), reproduced exactly ----------


def test_contract_example_1_create(client: TestClient) -> None:
    me = make_user(client)
    response = client.post(
        "/notes",
        json={
            "title": "Buy milk",
            "body": "2 litres, Cow milk",
            "tags": ["Shopping", "home", "shopping"],
        },
        headers=me,
    )
    assert response.status_code == 201
    assert response.headers["content-type"] == "application/json"
    note = response.json()
    assert {k: note[k] for k in ("author", "title", "body", "tags")} == {
        "author": "rishab",
        "title": "Buy milk",
        "body": "2 litres, Cow milk",
        "tags": ["shopping", "home"],
    }


def test_contract_example_2_missing_title(client: TestClient) -> None:
    response = client.post(
        "/notes", json={"body": "no title here"}, headers=make_user(client)
    )
    assert response.status_code == 422
    assert response.json() == {
        "error": {
            "code": "validation_error",
            "message": "Request body is invalid.",
            "details": [{"field": "title", "problem": "required"}],
        }
    }


def test_contract_example_3_viewer_cannot_edit(client: TestClient) -> None:
    rishab = make_user(client, "rishab")
    note = create(client, rishab, title="Buy milk")
    priya = make_user(client, "priya")
    share(client, rishab, note["id"], "priya", "viewer")
    response = client.patch(
        f"/notes/{note['id']}", json={"title": "Hacked"}, headers=if_match(priya)
    )
    assert response.status_code == 403
    assert response.json() == {
        "error": {
            "code": "forbidden",
            "message": "You don't have permission to do this to this note.",
            "details": [],
        }
    }
