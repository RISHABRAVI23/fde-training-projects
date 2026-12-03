"""GET /{code}: the redirect, and the click recorded in the background.

TestClient waits for background tasks before handing back the response, so a click
is already in the table when client.get() returns: the tests can check it straight away.
"""

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from shortener import repo
from shortener.deps import SessionFactory
from tests.conftest import new_user

TARGET = "https://example.com/some/long/page?x=1"


def make_link(client: TestClient) -> str:
    response = client.post(
        "/links", json={"url": TARGET, "title": "Example"}, headers=new_user(client)
    )
    assert response.status_code == 201, response.text
    code: str = response.json()["code"]
    return code


def click_times(factory: SessionFactory) -> list[dt.datetime]:
    with factory() as s:
        return list(
            s.execute(text("SELECT clicked_at FROM clicks ORDER BY id")).scalars()
        )


def test_redirect_is_302_to_the_target(client: TestClient) -> None:
    code = make_link(client)
    response = client.get(f"/{code}", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["Location"] == TARGET


def test_each_redirect_records_one_click_with_its_time(
    client: TestClient, factory: SessionFactory
) -> None:
    code = make_link(client)
    before = dt.datetime.now(dt.UTC)
    for _ in range(3):
        client.get(f"/{code}", follow_redirects=False)
    after = dt.datetime.now(dt.UTC)
    times = click_times(factory)
    assert len(times) == 3
    assert all(before <= t <= after for t in times)


def test_preview_does_not_count_as_a_click(
    client: TestClient, factory: SessionFactory
) -> None:
    code = make_link(client)
    client.get(f"/links/{code}")
    assert click_times(factory) == []


@pytest.mark.parametrize("code", ["ZZZZZZZZ", "short", "toolong123", "has-dash"])
def test_unknown_or_malformed_code_is_404_and_not_counted(
    client: TestClient, factory: SessionFactory, code: str
) -> None:
    make_link(client)
    response = client.get(f"/{code}", follow_redirects=False)
    assert response.status_code == 404
    assert click_times(factory) == []


def test_fixed_paths_are_not_swallowed_by_the_redirect(client: TestClient) -> None:
    assert client.get("/links").status_code == 401  # the list route, asking for a token
    assert client.get("/health").status_code == 200
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_redirect_still_works_when_recording_the_click_fails(
    client: TestClient,
    factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    code = make_link(client)

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("database is having a bad day")

    monkeypatch.setattr(repo, "record_click", broken)
    response = client.get(f"/{code}", follow_redirects=False)
    assert response.status_code == 302  # the visitor still gets where they're going
    assert response.headers["Location"] == TARGET
    assert "could not record click" in caplog.text  # ...and the failure is not hidden
    assert "database is having a bad day" in caplog.text  # with the real cause
    assert click_times(factory) == []
