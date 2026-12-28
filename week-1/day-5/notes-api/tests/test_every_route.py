"""Walk EVERY route in the app (threat model row 3: a route added later without an auth check).

The route list comes from the app's OpenAPI document, so a new route is checked automatically,
and it must be classified below as PUBLIC or PROTECTED, or the first test fails.
"""

from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from notes_api.main import app
from notes_api.routers import assistant, auth, exports, health, notes

from tests.conftest import make_user
from tests.helpers import if_match

Route = tuple[str, str]  # (method, path template)

# Routes that work WITHOUT an access token, and why.
PUBLIC: dict[Route, str] = {
    ("POST", "/auth/register"): "creating an account",
    ("POST", "/auth/login"): "getting a token",
    ("POST", "/auth/refresh"): "uses the refresh-token cookie instead",
    ("POST", "/auth/logout"): "uses the refresh-token cookie instead",
    ("POST", "/auth/password-reset/request"): "the user can't log in",
    ("POST", "/auth/password-reset/confirm"): "uses the emailed reset token instead",
    ("GET", "/auth/google/start"): "signing in: only redirects to Google",
    ("GET", "/auth/google/callback"): "uses Google's code + the state cookie instead",
    ("GET", "/health/live"): "asked by Docker and the proxy, which have no login",
    ("GET", "/health/ready"): "asked by Docker and the proxy, which have no login",
}
PROTECTED: set[Route] = {
    ("POST", "/auth/logout-all"),
    ("GET", "/notes"),
    ("POST", "/notes"),
    ("GET", "/notes/{note_id}"),
    ("PATCH", "/notes/{note_id}"),
    ("DELETE", "/notes/{note_id}"),
    ("GET", "/notes/{note_id}/shares"),
    ("PUT", "/notes/{note_id}/shares/{username}"),
    ("DELETE", "/notes/{note_id}/shares/{username}"),
    ("POST", "/exports"),
    ("GET", "/exports/{export_id}"),
    ("GET", "/exports/{export_id}/download"),
    ("POST", "/assistant/chat"),
}

# A valid body for each route that takes one, so the request reaches the auth check
# (and, with a token, the permission check) instead of stopping at validation.
BODIES: dict[Route, dict[str, Any]] = {
    ("POST", "/notes"): {"title": "t"},
    ("PATCH", "/notes/{note_id}"): {"title": "hijacked"},
    ("PUT", "/notes/{note_id}/shares/{username}"): {"role": "editor"},
}


def app_routes() -> set[Route]:
    paths = app.openapi()["paths"]
    return {(method.upper(), path) for path, ops in paths.items() for method in ops}


def fill(path: str, note_id: str) -> str:
    return (
        path.replace("{note_id}", note_id)
        .replace("{export_id}", note_id)  # any uuid will do: no export has this id
        .replace("{username}", "sam")
    )


def call(
    client: TestClient, route: Route, note_id: str, headers: dict[str, str]
) -> Any:
    method, path = route
    # every write gets a JSON body, so the 415 check never answers before the auth check
    body = BODIES.get(route, {}) if method in {"POST", "PUT", "PATCH"} else None
    return client.request(
        method, fill(path, note_id), json=body, headers=if_match(headers)
    )


# ---------- the lists stay complete ----------


def test_every_route_is_classified() -> None:
    routes = app_routes()
    unclassified = routes - PUBLIC.keys() - PROTECTED
    assert not unclassified, (
        f"new routes: add each to PUBLIC or PROTECTED: {unclassified}"
    )
    assert not (PUBLIC.keys() | PROTECTED) - routes, "a listed route no longer exists"
    assert not PUBLIC.keys() & PROTECTED


def test_no_route_hides_from_the_openapi_document() -> None:
    """The walk above only sees routes in the OpenAPI document. A route registered with
    include_in_schema=False would slip past it, so none may be."""
    hidden = [
        route.path
        for router in (
            auth.router,
            notes.router,
            exports.router,
            assistant.router,
            health.router,
        )
        for route in router.routes
        if isinstance(route, APIRoute) and not route.include_in_schema
    ]
    assert hidden == []


# ---------- row 3: no token, no access ----------


@pytest.mark.parametrize("route", sorted(PROTECTED), ids=" ".join)
def test_protected_route_without_a_token_is_401(
    client: TestClient, route: Route
) -> None:
    owner = make_user(client, "rishab")
    note_id = client.post("/notes", json={"title": "t"}, headers=owner).json()["id"]
    response = call(client, route, note_id, headers={})
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "unauthenticated"


# ---------- row 1, for every route: a stranger can't touch someone else's note ----------

NOTE_ROUTES = sorted(r for r in PROTECTED if "{note_id}" in r[1])


@pytest.mark.parametrize("route", NOTE_ROUTES, ids=" ".join)
def test_stranger_is_refused_on_someone_elses_note(
    client: TestClient, route: Route
) -> None:
    owner = make_user(client, "rishab")
    make_user(client, "sam")  # the {username} in share routes exists
    stranger = make_user(client, "priya")
    note_id = client.post(
        "/notes", json={"title": "private", "body": "secret"}, headers=owner
    ).json()["id"]

    response = call(client, route, note_id, headers=stranger)
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "note_not_found"

    # and nothing changed: the note, its shares, and who can see it
    note = client.get(f"/notes/{note_id}", headers=owner)
    assert note.status_code == 200
    assert (note.json()["title"], note.json()["body"]) == ("private", "secret")
    shares = client.get(f"/notes/{note_id}/shares", headers=owner).json()
    assert shares == {"items": []}
