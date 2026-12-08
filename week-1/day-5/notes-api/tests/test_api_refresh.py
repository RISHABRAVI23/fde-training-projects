"""Refresh tokens: the cookie, rotation, the grace window, reuse detection, logout, logout-all.

Threat model rows tested here: 6 (only hashes stored), 8 (stolen refresh token), 9 (logout).
Time is moved with the `clock` fixture instead of waiting.
"""

import hashlib
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.conftest import make_user
from tests.helpers import TEST_PASSWORD, MovableClock

JSON = {"Content-Type": "application/json"}


def log_in(client: TestClient, username: str = "rishab") -> Any:
    """Log in (registering first if needed); return the response."""
    email = f"{username}@example.com"
    client.post(
        "/auth/register",
        json={"email": email, "username": username, "password": TEST_PASSWORD},
    )
    response = client.post(
        "/auth/login", json={"email": email, "password": TEST_PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response


def cookie_of(response: Any) -> str:
    token = response.cookies.get("refresh_token")
    assert token, f"no refresh_token cookie in {response.headers}"
    return str(token)


def refresh(client: TestClient, token: str | None) -> Any:
    # The cookie is Secure, and the test client talks plain http, so it would never send
    # the cookie by itself: pass it by hand, as the browser would over HTTPS.
    headers = dict(JSON)
    if token is not None:
        headers["Cookie"] = f"refresh_token={token}"
    return client.post("/auth/refresh", content=b"{}", headers=headers)


def logout(client: TestClient, token: str | None) -> Any:
    headers = dict(JSON)
    if token is not None:
        headers["Cookie"] = f"refresh_token={token}"
    return client.post("/auth/logout", content=b"{}", headers=headers)


def assert_refused(response: Any) -> None:
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_refresh_token"


# ---------- the cookie ----------


def test_login_sets_a_locked_down_refresh_cookie(client: TestClient) -> None:
    response = log_in(client)
    set_cookie = response.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "secure" in set_cookie
    assert "samesite=strict" in set_cookie
    assert "path=/auth" in set_cookie
    assert "max-age=1209600" in set_cookie  # 14 days
    # never in the body: JavaScript must not be able to read it
    assert cookie_of(response) not in response.text


def test_only_the_hash_is_stored(client: TestClient, engine: Engine) -> None:
    """Row 6: a database leak must not hand out working refresh tokens."""
    token = cookie_of(log_in(client))
    with engine.connect() as conn:
        stored = conn.execute(text("SELECT token_hash FROM refresh_tokens")).scalars()
        hashes = list(stored)
    assert hashes == [hashlib.sha256(token.encode()).hexdigest()]
    assert token not in hashes


# ---------- rotation ----------


def test_refresh_returns_a_working_access_token_and_a_new_cookie(
    client: TestClient,
) -> None:
    first = cookie_of(log_in(client))
    response = refresh(client, first)
    assert response.status_code == 200
    second = cookie_of(response)
    assert second != first
    access = response.json()["access_token"]
    note = client.post(
        "/notes", json={"title": "t"}, headers={"Authorization": f"Bearer {access}"}
    )
    assert note.status_code == 201


def test_rotation_can_go_on_and_on(client: TestClient, clock: MovableClock) -> None:
    token = cookie_of(log_in(client))
    for _ in range(3):
        clock.advance(minutes=15)
        response = refresh(client, token)
        assert response.status_code == 200
        token = cookie_of(response)


def test_reused_token_revokes_the_whole_family(
    client: TestClient, clock: MovableClock
) -> None:
    """Row 8, the guide's Verify test: an old token coming back means theft."""
    r1 = cookie_of(log_in(client))
    r2 = cookie_of(refresh(client, r1))  # the real client rotates
    clock.advance(seconds=31)  # past the grace window
    assert_refused(refresh(client, r1))  # the thief replays the old token...
    assert_refused(refresh(client, r2))  # ...and the real client's token is dead too


def test_reuse_does_not_touch_other_devices(
    client: TestClient, clock: MovableClock
) -> None:
    laptop = cookie_of(log_in(client))
    phone = cookie_of(log_in(client))  # second login = a second family
    refresh(client, laptop)
    clock.advance(seconds=31)
    assert_refused(refresh(client, laptop))  # the laptop's family is revoked
    assert refresh(client, phone).status_code == 200  # the phone is fine


# ---------- the grace window ----------


def test_retry_within_the_grace_window_succeeds(
    client: TestClient, clock: MovableClock
) -> None:
    """The client sent R1, the server rotated it to R2, the response was lost; the client retries."""
    r1 = cookie_of(log_in(client))
    lost_r2 = cookie_of(refresh(client, r1))
    clock.advance(seconds=10)
    retry = refresh(client, r1)
    assert retry.status_code == 200
    r3 = cookie_of(retry)
    assert_refused(refresh(client, lost_r2))  # the lost replacement was cancelled
    assert refresh(client, r3).status_code == 200  # the fresh one works


def test_no_grace_once_the_replacement_was_used(
    client: TestClient, clock: MovableClock
) -> None:
    """If R2 was already used, R1 coming back can't be a lost response: treat it as theft."""
    r1 = cookie_of(log_in(client))
    r2 = cookie_of(refresh(client, r1))
    r3 = cookie_of(refresh(client, r2))
    clock.advance(seconds=5)  # still inside 30 s
    assert_refused(refresh(client, r1))
    assert_refused(refresh(client, r3))  # family revoked


def test_retries_cannot_stretch_the_grace_window(
    client: TestClient, clock: MovableClock
) -> None:
    """The window counts from the FIRST use, not from the latest retry."""
    r1 = cookie_of(log_in(client))
    refresh(client, r1)
    clock.advance(seconds=20)
    assert refresh(client, r1).status_code == 200  # 20 s after first use: retry
    clock.advance(seconds=20)
    assert_refused(refresh(client, r1))  # 40 s after first use: reuse


# ---------- refused tokens ----------


def test_no_cookie_401(client: TestClient) -> None:
    assert_refused(refresh(client, None))


def test_unknown_token_401_and_cookie_cleared(client: TestClient) -> None:
    response = refresh(client, "made-up-token")
    assert_refused(response)
    set_cookie = response.headers["set-cookie"].lower()
    assert "refresh_token=" in set_cookie
    assert "max-age=0" in set_cookie  # tells the browser to delete it


def test_expired_token_401(client: TestClient, clock: MovableClock) -> None:
    token = cookie_of(log_in(client))
    clock.advance(days=14, seconds=1)
    assert_refused(refresh(client, token))


def test_every_refusal_looks_the_same(client: TestClient, clock: MovableClock) -> None:
    r1 = cookie_of(log_in(client))
    refresh(client, r1)
    clock.advance(seconds=31)
    reused = refresh(client, r1).json()
    unknown = refresh(client, "made-up-token").json()
    assert reused == unknown


def test_refresh_needs_a_json_content_type(client: TestClient) -> None:
    """Part of the CSRF defence: a cross-site form post can't send application/json."""
    token = cookie_of(log_in(client))
    response = client.post(
        "/auth/refresh",
        content=b"{}",
        headers={"Content-Type": "text/plain", "Cookie": f"refresh_token={token}"},
    )
    assert response.status_code == 415


# ---------- logout ----------


def test_logout_revokes_this_device_only(client: TestClient) -> None:
    laptop = cookie_of(log_in(client))
    phone = cookie_of(log_in(client))
    response = logout(client, laptop)
    assert response.status_code == 204
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert_refused(refresh(client, laptop))
    assert refresh(client, phone).status_code == 200


def test_logout_without_a_token_is_not_an_error(client: TestClient) -> None:
    assert logout(client, None).status_code == 204
    assert logout(client, "made-up-token").status_code == 204


def test_logout_twice_is_fine(client: TestClient) -> None:
    token = cookie_of(log_in(client))
    assert logout(client, token).status_code == 204
    assert logout(client, token).status_code == 204


def test_logout_all_revokes_every_device(client: TestClient) -> None:
    """Row 9: after "log out everywhere", no earlier refresh token works."""
    laptop = cookie_of(log_in(client))
    phone_login = log_in(client)
    phone = cookie_of(phone_login)
    access = phone_login.json()["access_token"]
    response = client.post(
        "/auth/logout-all", json={}, headers={"Authorization": f"Bearer {access}"}
    )
    assert response.status_code == 204
    assert_refused(refresh(client, laptop))
    assert_refused(refresh(client, phone))


def test_logout_all_leaves_other_users_alone(client: TestClient) -> None:
    mine = log_in(client, "rishab")
    theirs = cookie_of(log_in(client, "priya"))
    client.post(
        "/auth/logout-all",
        json={},
        headers={"Authorization": f"Bearer {mine.json()['access_token']}"},
    )
    assert refresh(client, theirs).status_code == 200


def test_logout_all_needs_an_access_token(client: TestClient) -> None:
    response = client.post("/auth/logout-all", json={})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


def test_make_user_still_works_with_refresh(client: TestClient) -> None:
    """Guard: the helper most tests rely on still logs in successfully."""
    headers = make_user(client)
    assert headers["Authorization"].startswith("Bearer ")
