"""GET /links/{code}/stats. Clicks are inserted directly with fixed times, so results are exact."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from shortener import repo
from shortener.deps import SessionFactory
from tests.conftest import new_user

UTC = dt.UTC


def make_link(client: TestClient, headers: dict[str, str]) -> tuple[str, int]:
    response = client.post(
        "/links",
        json={"url": "https://example.com", "title": "Example"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    links = client.get("/links", headers=headers).json()["items"]
    code: str = response.json()["code"]
    return code, len(links)  # ids start at 1 and each test starts empty, so id == count


def add_clicks(factory: SessionFactory, link_id: int, *times: dt.datetime) -> None:
    with factory() as s:
        for t in times:
            repo.record_click(s, link_id=link_id, clicked_at=t)


def at(
    day: int, hour: int = 12, minute: int = 0, second: int = 0, month: int = 12
) -> dt.datetime:
    return dt.datetime(2026, month, day, hour, minute, second, tzinfo=UTC)


# ---------- results ----------


def test_total_and_per_day_counts(client: TestClient, factory: SessionFactory) -> None:
    headers = new_user(client)
    code, link_id = make_link(client, headers)
    add_clicks(factory, link_id, at(1), at(1, 18), at(3), at(3, 1), at(3, 23))
    response = client.get(f"/links/{code}/stats", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == code
    assert body["title"] == "Example"
    assert body["total_clicks"] == 5
    # Dec 2 had no clicks, so it isn't listed
    assert body["by_day"] == [
        {"date": "2026-12-01", "clicks": 2},
        {"date": "2026-12-03", "clicks": 3},
    ]


def test_no_clicks_gives_zero_and_an_empty_list(client: TestClient) -> None:
    headers = new_user(client)
    code, _ = make_link(client, headers)
    body = client.get(f"/links/{code}/stats", headers=headers).json()
    assert body["total_clicks"] == 0
    assert body["by_day"] == []


def test_days_are_utc_days(client: TestClient, factory: SessionFactory) -> None:
    headers = new_user(client)
    code, link_id = make_link(client, headers)
    # 23:30 in New York on Dec 1 is 04:30 UTC on Dec 2
    new_york = dt.timezone(dt.timedelta(hours=-5))
    add_clicks(factory, link_id, dt.datetime(2026, 12, 1, 23, 30, tzinfo=new_york))
    body = client.get(f"/links/{code}/stats", headers=headers).json()
    assert body["by_day"] == [{"date": "2026-12-02", "clicks": 1}]


def test_to_date_includes_its_whole_day_half_open(
    client: TestClient, factory: SessionFactory
) -> None:
    headers = new_user(client)
    code, link_id = make_link(client, headers)
    add_clicks(
        factory,
        link_id,
        at(30, 23, 59, 59, month=11),  # just before `from`: out
        at(1, 0, 0, 0),  # the first instant of `from`: in
        at(3, 23, 59, 59),  # the last second of `to`: in
        at(4, 0, 0, 0),  # midnight after `to`: out
    )
    body = client.get(
        f"/links/{code}/stats?from=2026-12-01&to=2026-12-03", headers=headers
    ).json()
    assert body["total_clicks"] == 2
    assert body["by_day"] == [
        {"date": "2026-12-01", "clicks": 1},
        {"date": "2026-12-03", "clicks": 1},
    ]


def test_from_and_to_can_be_used_alone(
    client: TestClient, factory: SessionFactory
) -> None:
    headers = new_user(client)
    code, link_id = make_link(client, headers)
    add_clicks(factory, link_id, at(1), at(2), at(3))
    only_from = client.get(
        f"/links/{code}/stats?from=2026-12-02", headers=headers
    ).json()
    only_to = client.get(f"/links/{code}/stats?to=2026-12-02", headers=headers).json()
    assert only_from["total_clicks"] == 2
    assert only_to["total_clicks"] == 2


def test_single_day_range(client: TestClient, factory: SessionFactory) -> None:
    headers = new_user(client)
    code, link_id = make_link(client, headers)
    add_clicks(factory, link_id, at(1), at(2, 0), at(2, 23), at(3))
    body = client.get(
        f"/links/{code}/stats?from=2026-12-02&to=2026-12-02", headers=headers
    ).json()
    assert body["total_clicks"] == 2


def test_other_links_clicks_are_not_counted(
    client: TestClient, factory: SessionFactory
) -> None:
    headers = new_user(client)
    code, link_id = make_link(client, headers)
    _, other_id = make_link(client, headers)
    add_clicks(factory, link_id, at(1))
    add_clicks(factory, other_id, at(1), at(1))
    assert (
        client.get(f"/links/{code}/stats", headers=headers).json()["total_clicks"] == 1
    )


# ---------- errors and their order: 401 → 404 → 403 → 422 ----------


def test_needs_a_token(client: TestClient) -> None:
    code, _ = make_link(client, new_user(client))
    assert client.get(f"/links/{code}/stats").status_code == 401


def test_unknown_code_is_404(client: TestClient) -> None:
    headers = new_user(client)
    assert client.get("/links/ZZZZZZZZ/stats", headers=headers).status_code == 404


def test_someone_elses_link_is_403(client: TestClient) -> None:
    owner = new_user(client, "owner@example.com")
    other = new_user(client, "other@example.com")
    code, _ = make_link(client, owner)
    response = client.get(f"/links/{code}/stats", headers=other)
    assert response.status_code == 403


@pytest.mark.parametrize(
    "query",
    [
        "from=yesterday",
        "to=2026-13-01",
        "from=2026-02-30",
        "from=2026-12-1",
        "from=2026-12-05&to=2026-12-01",
    ],
)
def test_bad_dates_are_422(client: TestClient, query: str) -> None:
    headers = new_user(client)
    code, _ = make_link(client, headers)
    assert (
        client.get(f"/links/{code}/stats?{query}", headers=headers).status_code == 422
    )


def test_check_order(client: TestClient) -> None:
    owner = new_user(client, "owner@example.com")
    other = new_user(client, "other@example.com")
    code, _ = make_link(client, owner)
    bad = "from=nonsense"
    # no token beats everything else
    assert client.get(f"/links/ZZZZZZZZ/stats?{bad}").status_code == 401
    # unknown code beats a bad date
    assert client.get(f"/links/ZZZZZZZZ/stats?{bad}", headers=other).status_code == 404
    # not yours beats a bad date
    assert client.get(f"/links/{code}/stats?{bad}", headers=other).status_code == 403
