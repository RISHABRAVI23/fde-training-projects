"""Phase 3 through HTTP: private notes, sharing, admin moderation.

Proves threat-model rows 1 (IDOR), 2 (viewer/editor limits) and 12 (no self-promotion),
and decisions D1 (404 vs 403) and D5 (admin deletes, never reads).
"""

import logging
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.conftest import make_user
from tests.helpers import TEST_PASSWORD, if_match

Headers = dict[str, str]


def create(client: TestClient, headers: Headers, title: str = "t") -> str:
    response = client.post(
        "/notes", json={"title": title, "body": "private body"}, headers=headers
    )
    assert response.status_code == 201, response.text
    note_id: str = response.json()["id"]
    return note_id


def share(
    client: TestClient, owner: Headers, note_id: str, username: str, role: str
) -> Any:
    return client.put(
        f"/notes/{note_id}/shares/{username}", json={"role": role}, headers=owner
    )


def not_found_body(note_id: str) -> dict[str, Any]:
    return {
        "error": {
            "code": "note_not_found",
            "message": f"Note {note_id} does not exist.",
            "details": [],
        }
    }


def make_admin(engine: Engine, username: str) -> None:
    """How a real admin is made too (README): directly in the database, never via the API."""
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE users SET role = 'admin' WHERE username = :u"), {"u": username}
        )


@pytest.fixture
def rishab(client: TestClient) -> Headers:
    return make_user(client, "rishab")


@pytest.fixture
def priya(client: TestClient) -> Headers:
    return make_user(client, "priya")


# ---------- row 1: IDOR. Another user's unshared note is invisible (D1) ----------


def test_unshared_note_looks_exactly_like_a_missing_one(
    client: TestClient, rishab: Headers, priya: Headers
) -> None:
    note_id = create(client, rishab)
    missing_id = str(uuid.uuid4())
    for method in ("GET", "PATCH", "DELETE"):
        hidden = client.request(
            method, f"/notes/{note_id}", json={}, headers=if_match(priya)
        )
        missing = client.request(
            method, f"/notes/{missing_id}", json={}, headers=if_match(priya)
        )
        assert (hidden.status_code, missing.status_code) == (404, 404), method
        assert hidden.json() == not_found_body(note_id)
        assert missing.json() == not_found_body(missing_id)
    hidden = client.get(f"/notes/{note_id}/shares", headers=priya)
    assert hidden.json() == not_found_body(note_id)


def test_list_shows_only_own_and_shared_notes(
    client: TestClient, rishab: Headers, priya: Headers
) -> None:
    create(client, rishab, "rishab private")
    shared = create(client, rishab, "rishab shared")
    create(client, priya, "priya own")
    assert share(client, rishab, shared, "priya", "viewer").status_code == 204

    titles = [n["title"] for n in client.get("/notes", headers=priya).json()["items"]]
    assert titles == ["priya own", "rishab shared"]
    assert client.get("/notes", headers=priya).json()["total"] == 2


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/notes"),
        ("GET", "/notes/{id}"),
        ("GET", "/notes/{id}/shares"),
        ("PUT", "/notes/{id}/shares/priya"),
        ("DELETE", "/notes/{id}/shares/priya"),
    ],
)
def test_reading_and_sharing_require_login(
    client: TestClient, rishab: Headers, method: str, path: str
) -> None:
    note_id = create(client, rishab)
    response = client.request(method, path.format(id=note_id), json={"role": "viewer"})
    assert response.status_code == 401


# ---------- row 2: what viewers and editors may do ----------


def test_viewer_can_read_but_gets_403_for_changes(
    client: TestClient, rishab: Headers, priya: Headers
) -> None:
    note_id = create(client, rishab)
    share(client, rishab, note_id, "priya", "viewer")
    assert client.get(f"/notes/{note_id}", headers=priya).status_code == 200
    edit = client.patch(
        f"/notes/{note_id}", json={"title": "x"}, headers=if_match(priya)
    )
    assert (edit.status_code, edit.json()["error"]["code"]) == (403, "forbidden")
    assert client.delete(f"/notes/{note_id}", headers=priya).status_code == 403
    assert client.get(f"/notes/{note_id}/shares", headers=priya).status_code == 403


def test_editor_can_edit_but_not_delete_or_reshare(
    client: TestClient, rishab: Headers, priya: Headers
) -> None:
    make_user(client, "sam")
    note_id = create(client, rishab)
    share(client, rishab, note_id, "priya", "editor")
    edit = client.patch(
        f"/notes/{note_id}", json={"title": "edited"}, headers=if_match(priya)
    )
    assert (edit.status_code, edit.json()["title"]) == (200, "edited")
    assert client.delete(f"/notes/{note_id}", headers=priya).status_code == 403
    assert share(client, priya, note_id, "sam", "editor").status_code == 403
    assert client.get(f"/notes/{note_id}", headers=rishab).status_code == 200


# ---------- row 12: nobody can make themselves admin ----------


def test_register_rejects_a_role_field(client: TestClient) -> None:
    response = client.post(
        "/auth/register",
        json={
            "email": "eve@example.com",
            "username": "eve",
            "password": TEST_PASSWORD,
            "role": "admin",
        },
    )
    assert response.status_code == 422


def test_no_request_body_accepts_a_user_role(client: TestClient) -> None:
    """There is no API way to change a USER's role. The only request body with a "role"
    is the share body (viewer/editor). If a route ever accepts a user role, this fails.

    Limit: it reads the /docs description, so a route that reads a body WITHOUT
    json_body_docs would slip past. Every body route uses it today (routers/*.py).
    """
    paths = client.get("/openapi.json").json()["paths"]
    bodies = {
        f"{method.upper()} {path}": op["requestBody"]["content"]["application/json"][
            "schema"
        ]
        for path, ops in paths.items()
        for method, op in ops.items()
        if "requestBody" in op
    }
    assert "POST /auth/register" in bodies  # guard: the check sees the bodies at all
    with_role = {route for route, schema in bodies.items() if "role" in str(schema)}
    assert with_role == {"PUT /notes/{note_id}/shares/{username}"}
    share_role = bodies["PUT /notes/{note_id}/shares/{username}"]["properties"]["role"]
    assert share_role["enum"] == ["viewer", "editor"]


# ---------- D5: admins delete (moderation) but never read or edit ----------


def test_admin_can_delete_but_not_read_or_edit(
    client: TestClient,
    engine: Engine,
    rishab: Headers,
    caplog: pytest.LogCaptureFixture,
) -> None:
    boss = make_user(client, "boss")
    make_admin(
        engine, "boss"
    )  # takes effect on the next request: the role is read per request
    note_id = create(client, rishab)

    assert client.get(f"/notes/{note_id}", headers=boss).status_code == 404
    assert client.get("/notes", headers=boss).json()["total"] == 0
    edit = client.patch(
        f"/notes/{note_id}", json={"title": "x"}, headers=if_match(boss)
    )
    assert edit.status_code == 404

    # no caplog.at_level here: the line must get through with the app's OWN log settings
    response = client.delete(f"/notes/{note_id}", headers=boss)
    assert response.status_code == 204
    assert client.get(f"/notes/{note_id}", headers=rishab).status_code == 404
    assert f"note_id={note_id}" in caplog.text
    assert "private body" not in caplog.text


def test_a_normal_user_cannot_moderate(
    client: TestClient, rishab: Headers, priya: Headers
) -> None:
    note_id = create(client, rishab)
    assert client.delete(f"/notes/{note_id}", headers=priya).status_code == 404


# ---------- the share routes ----------


def test_share_list_change_and_remove(
    client: TestClient, rishab: Headers, priya: Headers
) -> None:
    make_user(client, "sam")
    note_id = create(client, rishab)
    assert share(client, rishab, note_id, "sam", "viewer").status_code == 204
    assert share(client, rishab, note_id, "Priya", "viewer").status_code == 204
    assert share(client, rishab, note_id, "priya", "editor").status_code == 204

    shares = client.get(f"/notes/{note_id}/shares", headers=rishab)
    assert shares.status_code == 200
    assert shares.json() == {
        "items": [
            {"username": "priya", "role": "editor"},
            {"username": "sam", "role": "viewer"},
        ]
    }

    removed = client.delete(f"/notes/{note_id}/shares/priya", headers=rishab)
    assert removed.status_code == 204
    assert client.get(f"/notes/{note_id}", headers=priya).status_code == 404
    again = client.delete(f"/notes/{note_id}/shares/priya", headers=rishab)
    assert again.status_code == 204  # nothing left to remove: still fine


@pytest.mark.parametrize(
    "body", [{"role": "owner"}, {"role": "admin"}, {}, {"role": 1}]
)
def test_share_with_a_bad_role_422(
    client: TestClient, rishab: Headers, priya: Headers, body: dict[str, Any]
) -> None:
    note_id = create(client, rishab)
    response = client.put(f"/notes/{note_id}/shares/priya", json=body, headers=rishab)
    assert response.status_code == 422


def test_a_non_owner_cannot_probe_usernames(
    client: TestClient, rishab: Headers, priya: Headers
) -> None:
    """Order of checks: 403 comes before user_not_found, so only the owner learns anything."""
    note_id = create(client, rishab)
    share(client, rishab, note_id, "priya", "editor")
    assert share(client, priya, note_id, "ghost", "viewer").status_code == 403


def test_share_with_an_unknown_user_404(client: TestClient, rishab: Headers) -> None:
    note_id = create(client, rishab)
    response = share(client, rishab, note_id, "ghost", "viewer")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "user_not_found"


def test_share_with_yourself_422(client: TestClient, rishab: Headers) -> None:
    note_id = create(client, rishab)
    response = share(client, rishab, note_id, "rishab", "editor")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "cannot_share_with_owner"


def test_shares_go_when_the_note_goes(
    client: TestClient, rishab: Headers, priya: Headers
) -> None:
    note_id = create(client, rishab)
    share(client, rishab, note_id, "priya", "viewer")
    assert client.delete(f"/notes/{note_id}", headers=rishab).status_code == 204
    assert client.get("/notes", headers=priya).json()["total"] == 0


def test_audit_log_is_enabled_when_the_app_runs() -> None:
    """Without main.configure_audit_log, Python's default WARNING level drops audit.info."""
    assert logging.getLogger("notes_api.audit").isEnabledFor(logging.INFO)


def test_share_with_wrong_content_type_415(
    client: TestClient, rishab: Headers, priya: Headers
) -> None:
    """Regression (found in phase 4): the 415 check covered POST and PATCH but not PUT."""
    note_id = create(client, rishab)
    response = client.put(
        f"/notes/{note_id}/shares/priya",
        content=b'{"role": "viewer"}',
        headers={**rishab, "Content-Type": "text/plain"},
    )
    assert response.status_code == 415
