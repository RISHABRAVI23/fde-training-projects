import datetime as dt

from fastapi.testclient import TestClient
from sqlalchemy import text

from shortener import repo
from shortener.deps import SessionFactory
from tests.conftest import log_in, sign_up

# ---------- POST /users ----------


def test_sign_up_returns_201_without_any_password_field(client: TestClient) -> None:
    body = sign_up(client, email="Rishab@Example.com")
    assert set(body) == {"id", "name", "email", "created_at"}
    assert body["email"] == "Rishab@Example.com"
    assert body["name"] == "Rishab"


def test_password_is_stored_hashed(client: TestClient, factory: SessionFactory) -> None:
    sign_up(client, password="sunshine123")
    with factory() as s:
        stored = s.execute(text("SELECT password_hash FROM users")).scalar_one()
    assert stored.startswith("scrypt$")
    assert "sunshine123" not in stored


def test_duplicate_email_is_409_ignoring_case(client: TestClient) -> None:
    sign_up(client, email="rishab@example.com")
    response = client.post(
        "/users",
        json={"name": "Other", "email": "RISHAB@example.COM", "password": "different1"},
    )
    assert response.status_code == 409
    assert response.json() == {"detail": "email already registered"}


def test_deleted_users_email_can_be_registered_again(
    client: TestClient, factory: SessionFactory
) -> None:
    sign_up(client)
    with factory() as s:
        s.execute(text("UPDATE users SET deleted_at = now()"))
        s.commit()
    sign_up(client)  # the partial unique index ignores the deleted row


def test_invalid_sign_up_is_422(client: TestClient) -> None:
    response = client.post(
        "/users", json={"name": "R", "email": "r@x.com", "password": "short"}
    )
    assert response.status_code == 422


# ---------- POST /login ----------


def test_login_returns_a_token_valid_for_7_days(client: TestClient) -> None:
    sign_up(client)
    response = client.post(
        "/login", json={"email": "rishab@example.com", "password": "sunshine123"}
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["token"]) == 43
    expires_at = dt.datetime.fromisoformat(body["expires_at"])
    remaining = expires_at - dt.datetime.now(dt.UTC)
    assert dt.timedelta(days=6, hours=23) < remaining <= dt.timedelta(days=7)


def test_login_email_is_case_insensitive(client: TestClient) -> None:
    sign_up(client, email="rishab@example.com")
    log_in(client, email="RISHAB@EXAMPLE.COM")


def test_wrong_password_and_unknown_email_get_the_same_401(client: TestClient) -> None:
    sign_up(client)
    wrong_password = client.post(
        "/login", json={"email": "rishab@example.com", "password": "nope"}
    )
    unknown_email = client.post(
        "/login", json={"email": "nobody@example.com", "password": "nope"}
    )
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert (
        wrong_password.json()
        == unknown_email.json()
        == {"detail": "wrong email or password"}
    )


def test_deleted_user_cannot_log_in(
    client: TestClient, factory: SessionFactory
) -> None:
    sign_up(client)
    with factory() as s:
        s.execute(text("UPDATE users SET deleted_at = now()"))
        s.commit()
    response = client.post(
        "/login", json={"email": "rishab@example.com", "password": "sunshine123"}
    )
    assert response.status_code == 401


def test_only_the_tokens_hash_is_stored(
    client: TestClient, factory: SessionFactory
) -> None:
    sign_up(client)
    token = log_in(client)["Authorization"].removeprefix("Bearer ")
    with factory() as s:
        stored = s.execute(text("SELECT token_hash FROM sessions")).scalar_one()
    assert stored != token
    assert len(stored) == 64


# ---------- token lookup (used by every (auth) route) ----------


def _token(client: TestClient) -> str:
    sign_up(client)
    return log_in(client)["Authorization"].removeprefix("Bearer ")


def test_valid_token_gives_the_user(
    client: TestClient, factory: SessionFactory
) -> None:
    token = _token(client)
    with factory() as s:
        assert repo.user_for_token(s, token) == 1


def test_unknown_token_gives_nobody(
    client: TestClient, factory: SessionFactory
) -> None:
    _token(client)
    with factory() as s:
        assert repo.user_for_token(s, "made-up-token") is None


def test_expired_token_gives_nobody(
    client: TestClient, factory: SessionFactory
) -> None:
    token = _token(client)
    with factory() as s:
        s.execute(text("UPDATE sessions SET expires_at = now() - interval '1 second'"))
        s.commit()
        assert repo.user_for_token(s, token) is None


def test_deleted_users_token_stops_working(
    client: TestClient, factory: SessionFactory
) -> None:
    token = _token(client)
    with factory() as s:
        s.execute(text("UPDATE users SET deleted_at = now()"))
        s.commit()
        assert repo.user_for_token(s, token) is None
