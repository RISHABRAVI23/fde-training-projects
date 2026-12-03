"""The happy path. These pass; they say nothing about whether the code is correct."""

from fastapi.testclient import TestClient


def make_user(client: TestClient, name: str = "Asha") -> int:
    r = client.post(
        "/users", json={"name": name, "email": f"{name.lower()}@example.com"}
    )
    assert r.status_code == 201
    return int(r.json()["id"])


def make_event(client: TestClient, **overrides: object) -> int:
    body = {
        "name": "Jazz Night",
        "venue": "Blue Frog",
        "starts_at": "2026-12-20T14:30:00Z",
        "capacity": 50,
        "price_paise": 75000,
    } | overrides
    r = client.post("/events", json=body)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def test_create_and_get_event(client: TestClient) -> None:
    event_id = make_event(client)
    r = client.get(f"/events/{event_id}")
    assert r.status_code == 200
    assert r.json()["seats_left"] == 50
    assert r.json()["starts_at"] == "2026-12-20T14:30:00"


def test_book_and_see_it_in_my_bookings(client: TestClient) -> None:
    user_id = make_user(client)
    event_id = make_event(client)
    r = client.post(
        f"/events/{event_id}/bookings",
        json={"quantity": 2},
        headers={"X-User-Id": str(user_id)},
    )
    assert r.status_code == 201
    assert r.json()["total_paise"] == 150000
    mine = client.get("/me/bookings", headers={"X-User-Id": str(user_id)}).json()
    assert [b["event_name"] for b in mine] == ["Jazz Night"]
    assert client.get(f"/events/{event_id}").json()["seats_left"] == 48


def test_guest_booking_needs_an_email(client: TestClient) -> None:
    event_id = make_event(client)
    r = client.post(f"/events/{event_id}/bookings", json={"quantity": 1})
    assert r.status_code == 422
    r = client.post(
        f"/events/{event_id}/bookings",
        json={"quantity": 1, "guest_email": "guest@example.com"},
    )
    assert r.status_code == 201


def test_cancel_frees_the_seats(client: TestClient) -> None:
    user_id = make_user(client)
    event_id = make_event(client, capacity=3)
    headers = {"X-User-Id": str(user_id)}
    booking = client.post(
        f"/events/{event_id}/bookings", json={"quantity": 3}, headers=headers
    ).json()
    assert client.get(f"/events/{event_id}").json()["seats_left"] == 0
    r = client.post(f"/bookings/{booking['id']}/cancel", headers=headers)
    assert r.status_code == 200
    assert r.json()["status"] == "cancelled"
    assert client.get(f"/events/{event_id}").json()["seats_left"] == 3


def test_search_by_name(client: TestClient) -> None:
    make_event(client, name="Jazz Night")
    make_event(client, name="Comedy Hour")
    names = [
        e["name"] for e in client.get("/events", params={"q": "jazz"}).json()["items"]
    ]
    assert names == ["Jazz Night"]
