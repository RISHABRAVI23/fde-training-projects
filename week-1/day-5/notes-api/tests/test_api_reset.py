"""Password reset through HTTP.

Threat model rows tested here: 5 (same answer for unknown emails), 6 (only hashes stored),
9 (a reset logs out every device), 10 (tokens are single-use and expire), 14 (no secrets in logs).
"""

import hashlib
import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.helpers import TEST_PASSWORD, Deliver, MovableClock, RecordingMailer
from tests.test_api_refresh import cookie_of, log_in, refresh

EMAIL = "rishab@example.com"
NEW_PASSWORD = "a brand new passphrase"


def request_reset(client: TestClient, email: str = EMAIL) -> Any:
    return client.post("/auth/password-reset/request", json={"email": email})


def confirm(client: TestClient, token: str, password: str = NEW_PASSWORD) -> Any:
    return client.post(
        "/auth/password-reset/confirm",
        json={"token": token, "new_password": password},
    )


def login(client: TestClient, password: str) -> int:
    response = client.post("/auth/login", json={"email": EMAIL, "password": password})
    status: int = response.status_code
    return status


def emailed_token(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver
) -> str:
    assert request_reset(client).status_code == 202
    deliver()  # the request only queued the email; the worker sends it
    email, token = mailbox.sent[-1]
    assert email == EMAIL
    return token


def assert_invalid_token(response: Any) -> None:
    assert response.status_code == 400
    assert response.json() == {
        "error": {
            "code": "invalid_reset_token",
            "message": "This reset link is invalid, used or expired. Request a new one.",
            "details": [],
        }
    }


# ---------- the happy path ----------


def test_reset_changes_the_password(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver
) -> None:
    log_in(client)
    token = emailed_token(client, mailbox, deliver)
    response = confirm(client, token)
    assert response.status_code == 204
    assert login(client, NEW_PASSWORD) == 200
    assert login(client, TEST_PASSWORD) == 401


# ---------- row 5: the request answers the same either way ----------


def test_unknown_email_gets_the_same_answer_and_no_email(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver
) -> None:
    log_in(client)
    known = request_reset(client, EMAIL)
    unknown = request_reset(client, "nobody@example.com")
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    assert known.status_code == 202
    deliver()
    assert [email for email, _ in mailbox.sent] == [EMAIL]


def test_reset_requests_are_limited_silently(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver, clock: MovableClock
) -> None:
    """3 emails per hour per address; the 4th request gets the same 202 but no email."""
    log_in(client)
    answers = [request_reset(client).json() for _ in range(4)]
    assert len(set(map(str, answers))) == 1  # all four answers identical
    deliver()
    assert len(mailbox.sent) == 3
    clock.advance(hours=1)
    request_reset(client)
    deliver()
    assert len(mailbox.sent) == 4


# ---------- row 6: only the hash is stored ----------


def test_only_the_tokens_hash_is_stored(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver, engine: Engine
) -> None:
    log_in(client)
    token = emailed_token(client, mailbox, deliver)
    with engine.connect() as conn:
        stored = conn.execute(
            text("SELECT token_hash FROM password_reset_tokens")
        ).all()
    assert stored == [(hashlib.sha256(token.encode()).hexdigest(),)]


# ---------- row 9: a reset logs out every device (D6) ----------


def test_reset_revokes_every_refresh_token(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver
) -> None:
    laptop = cookie_of(log_in(client))
    phone = cookie_of(log_in(client))
    response = confirm(client, emailed_token(client, mailbox, deliver))
    assert response.status_code == 204
    assert (
        "refresh_token=" in response.headers["set-cookie"]
    )  # this device's cookie cleared
    assert refresh(client, laptop).status_code == 401
    assert refresh(client, phone).status_code == 401


# ---------- row 10: single-use, expiring, unguessable ----------


def test_a_token_works_only_once(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver
) -> None:
    log_in(client)
    token = emailed_token(client, mailbox, deliver)
    assert confirm(client, token).status_code == 204
    assert_invalid_token(confirm(client, token, "yet another passphrase"))
    assert login(client, NEW_PASSWORD) == 200  # the second attempt changed nothing


def test_a_token_expires_after_30_minutes(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver, clock: MovableClock
) -> None:
    log_in(client)
    token = emailed_token(client, mailbox, deliver)
    clock.advance(minutes=30)
    assert_invalid_token(confirm(client, token))
    assert login(client, TEST_PASSWORD) == 200  # password unchanged


def test_a_token_works_just_before_it_expires(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver, clock: MovableClock
) -> None:
    log_in(client)
    token = emailed_token(client, mailbox, deliver)
    clock.advance(minutes=29, seconds=59)
    assert confirm(client, token).status_code == 204


def test_using_one_token_cancels_the_others(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver
) -> None:
    log_in(client)
    first = emailed_token(client, mailbox, deliver)
    second = emailed_token(client, mailbox, deliver)
    assert confirm(client, second).status_code == 204
    assert_invalid_token(confirm(client, first, "yet another passphrase"))


@pytest.mark.parametrize("token", ["made-up-token", "x" * 43])
def test_unknown_token_is_refused_the_same_way(client: TestClient, token: str) -> None:
    log_in(client)
    assert_invalid_token(confirm(client, token))


def test_new_password_must_follow_the_policy(
    client: TestClient, mailbox: RecordingMailer, deliver: Deliver
) -> None:
    log_in(client)
    token = emailed_token(client, mailbox, deliver)
    assert confirm(client, token, "x" * 7).status_code == 422
    assert confirm(client, token).status_code == 204  # the 422 didn't use the token up


def test_link_carries_the_token_after_a_hash(
    client: TestClient,
    mailbox: RecordingMailer,
    deliver: Deliver,
    caplog: pytest.LogCaptureFixture,
) -> None:
    log_in(client)
    token = emailed_token(client, mailbox, deliver)
    assert f"http://testserver/reset-password#token={token}" in caplog.text


# ---------- row 14: no passwords or tokens in the logs ----------


def test_no_secrets_reach_the_logs(
    client: TestClient,
    mailbox: RecordingMailer,
    deliver: Deliver,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Capture EVERY log record (all loggers, DEBUG and up) through a whole session."""
    with caplog.at_level(logging.DEBUG):
        login_response = log_in(client)
        access = login_response.json()["access_token"]
        refreshed = refresh(client, cookie_of(login_response))
        token = emailed_token(client, mailbox, deliver)
        assert confirm(client, token).status_code == 204

    secrets = {
        "password": TEST_PASSWORD,
        "new password": NEW_PASSWORD,
        "access token": access,
        "first refresh token": cookie_of(login_response),
        "second refresh token": cookie_of(refreshed),
    }
    for name, secret in secrets.items():
        assert secret not in caplog.text, f"{name} appeared in the logs"
    # the one accepted exception (threat model section 7): the dev "email" log
    holders = {r.name for r in caplog.records if token in r.getMessage()}
    assert holders == {"notes_api.mail"}
