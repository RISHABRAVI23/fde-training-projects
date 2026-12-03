import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from shortener.deps import SessionFactory, get_code_generator
from shortener.main import app
from tests.conftest import new_user

EXAMPLE = {"url": "https://example.com/some/long/page?x=1", "title": "Example"}


def create(
    client: TestClient, headers: dict[str, str], **body: str
) -> dict[str, object]:
    response = client.post("/links", json={**EXAMPLE, **body}, headers=headers)
    assert response.status_code == 201, response.text
    result: dict[str, object] = response.json()
    return result


def use_codes(codes: Iterator[str]) -> None:
    """Make the app draw codes from this iterator instead of at random."""
    app.dependency_overrides[get_code_generator] = lambda: lambda: next(codes)


# ---------- POST /links ----------


def test_create_returns_201_with_short_url(client: TestClient) -> None:
    body = create(client, new_user(client))
    assert set(body) == {"code", "short_url", "title", "target_url", "created_at"}
    assert re.fullmatch(r"[A-Za-z0-9]{8}", str(body["code"]))
    assert body["short_url"] == f"http://localhost:8000/{body['code']}"
    assert body["target_url"] == EXAMPLE["url"]


def test_owner_comes_from_the_token_not_the_body(
    client: TestClient, factory: SessionFactory
) -> None:
    new_user(client, "a@example.com")  # user 1
    b = new_user(client, "b@example.com")  # user 2
    response = client.post("/links", json={**EXAMPLE, "owner_id": 1}, headers=b)
    assert response.status_code == 201
    with factory() as s:
        assert s.execute(text("SELECT owner_id FROM links")).scalar_one() == 2


@pytest.mark.parametrize(
    "headers",
    [
        {},  # no header
        {"Authorization": "Bearer made-up-token"},
        {"Authorization": "Token abc"},  # wrong scheme
        {"Authorization": "Bearer"},  # no token
    ],
)
def test_create_needs_a_valid_token(
    client: TestClient, headers: dict[str, str]
) -> None:
    new_user(client)
    response = client.post("/links", json=EXAMPLE, headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "body",
    [
        {"url": "javascript:alert(1)", "title": "x"},
        {"url": "https://", "title": "x"},
        {"url": "http://localhost:8000/aB3xK9q2", "title": "x"},
        {"url": "https://example.com", "title": ""},
        {"title": "x"},
    ],
)
def test_invalid_link_is_422(client: TestClient, body: dict[str, str]) -> None:
    response = client.post("/links", json=body, headers=new_user(client))
    assert response.status_code == 422


def test_code_collision_retries_with_a_new_code(client: TestClient) -> None:
    headers = new_user(client)
    use_codes(iter(["AAAAAAAA", "AAAAAAAA", "AAAAAAAA", "BBBBBBBB"]))
    assert create(client, headers)["code"] == "AAAAAAAA"
    assert (
        create(client, headers)["code"] == "BBBBBBBB"
    )  # two collisions, then a free code


def test_endless_collisions_give_500_and_are_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    headers = new_user(client)
    use_codes(iter(["AAAAAAAA"] * 10))
    create(client, headers)
    response = client.post("/links", json=EXAMPLE, headers=headers)
    assert response.status_code == 500
    assert "no free short code" in caplog.text
    assert caplog.text.count("short code collision") == 5


# ---------- GET /links ----------


def test_list_shows_only_my_links_newest_first(client: TestClient) -> None:
    a = new_user(client, "a@example.com")
    b = new_user(client, "b@example.com")
    first = create(client, a, title="first")
    create(client, b, title="not mine")
    second = create(client, a, title="second")
    response = client.get("/links", headers=a)
    assert response.status_code == 200
    body = response.json()
    assert [item["code"] for item in body["items"]] == [second["code"], first["code"]]
    assert (body["page"], body["size"]) == (1, 20)


def test_no_links_is_an_empty_list_not_404(client: TestClient) -> None:
    response = client.get("/links", headers=new_user(client))
    assert response.status_code == 200
    assert response.json()["items"] == []


def test_pages_with_identical_timestamps_never_repeat_or_skip(
    client: TestClient, factory: SessionFactory
) -> None:
    headers = new_user(client)
    for _ in range(5):
        create(client, headers)
    with factory() as s:  # same created_at for all: only the id tie-breaker orders them
        s.execute(text("UPDATE links SET created_at = '2026-12-01T00:00:00Z'"))
        s.commit()
    seen: list[str] = []
    for page in (1, 2, 3):
        items = client.get(f"/links?page={page}&size=2", headers=headers).json()[
            "items"
        ]
        seen += [item["code"] for item in items]
    assert len(seen) == 5
    assert len(set(seen)) == 5


@pytest.mark.parametrize("query", ["page=0", "size=0", "size=101", "page=x"])
def test_bad_paging_is_422(client: TestClient, query: str) -> None:
    response = client.get(f"/links?{query}", headers=new_user(client))
    assert response.status_code == 422


def test_list_needs_a_token(client: TestClient) -> None:
    assert client.get("/links").status_code == 401


# ---------- GET /links/{code} ----------


def test_preview_is_public_and_hides_the_owner(client: TestClient) -> None:
    link = create(client, new_user(client))
    response = client.get(f"/links/{link['code']}")  # no token
    assert response.status_code == 200
    assert response.json() == link


@pytest.mark.parametrize("code", ["ZZZZZZZZ", "short", "toolong123", "with-dash"])
def test_preview_unknown_or_malformed_code_is_404(
    client: TestClient, code: str
) -> None:
    response = client.get(f"/links/{code}")
    assert response.status_code == 404
    assert response.json() == {"detail": "code not found"}
