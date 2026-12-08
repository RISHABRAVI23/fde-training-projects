"""Login throttling through HTTP (threat model row 4, without reopening row 5)."""

from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import make_user
from tests.helpers import TEST_PASSWORD, MovableClock

EMAIL = "rishab@example.com"


def login(
    client: TestClient, email: str = EMAIL, password: str = "wrong password"
) -> Any:
    return client.post("/auth/login", json={"email": email, "password": password})


def test_sixth_failed_login_gets_429_even_with_the_right_password(
    client: TestClient,
) -> None:
    make_user(client)
    assert [login(client).status_code for _ in range(5)] == [401] * 5
    blocked = login(client, password=TEST_PASSWORD)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "900"  # 15 minutes, in seconds
    assert blocked.json() == {
        "error": {
            "code": "too_many_attempts",
            "message": "Too many failed logins. Try again later.",
            "details": [],
        }
    }


def test_unknown_email_is_throttled_exactly_like_a_real_one(client: TestClient) -> None:
    """Otherwise "gets throttled" would reveal which emails have accounts (row 5)."""
    make_user(client)
    real = [login(client, EMAIL) for _ in range(6)]
    unknown = [login(client, "nobody@example.com") for _ in range(6)]
    assert [r.status_code for r in real] == [r.status_code for r in unknown]
    assert [r.json() for r in real] == [r.json() for r in unknown]
    assert real[-1].headers["Retry-After"] == unknown[-1].headers["Retry-After"]


def test_login_works_again_after_the_window(
    client: TestClient, clock: MovableClock
) -> None:
    make_user(client)
    for _ in range(5):
        login(client)
    clock.advance(minutes=14, seconds=59)
    assert login(client, password=TEST_PASSWORD).status_code == 429
    clock.advance(seconds=1)
    assert login(client, password=TEST_PASSWORD).status_code == 200


def test_successful_login_restarts_the_count(client: TestClient) -> None:
    make_user(client)  # this logs in once
    for _ in range(4):
        login(client)
    assert login(client, password=TEST_PASSWORD).status_code == 200
    assert [login(client).status_code for _ in range(5)] == [401] * 5


def test_one_address_trying_many_emails_is_throttled(client: TestClient) -> None:
    """Every TestClient request comes from the same address ("testclient")."""
    statuses = [login(client, f"user{i}@example.com").status_code for i in range(21)]
    assert statuses == [401] * 20 + [429]


def test_seven_character_password_is_rejected_at_register(client: TestClient) -> None:
    """Row 4's password policy (length-based, since phase 1)."""
    response = client.post(
        "/auth/register",
        json={"email": "a@example.com", "username": "aaa", "password": "x" * 7},
    )
    assert response.status_code == 422
