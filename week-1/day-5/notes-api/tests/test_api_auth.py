"""/auth/register and /auth/login, access-token checks, plus the generic error shapes (404, 405).

Threat model rows tested here: 5 (enumeration), 6 (hashes only), 7 (forged / tampered tokens),
12 (role never from the body), 13 (no secret, no start).
"""

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient
from notes_api import security
from notes_api.main import app
from sqlalchemy import Engine, text

from tests.conftest import make_user
from tests.helpers import TEST_JWT_SECRET, TEST_PASSWORD

JSON = {"Content-Type": "application/json"}


def assert_error(response_json: dict[str, object], code: str) -> None:
    error = response_json["error"]
    assert isinstance(error, dict)
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    assert isinstance(error["details"], list)


def register(
    client: TestClient,
    email: str = "rishab@example.com",
    username: str = "rishab",
    password: str = TEST_PASSWORD,
) -> Any:
    return client.post(
        "/auth/register",
        json={"email": email, "username": username, "password": password},
    )


def login(
    client: TestClient, email: str = "rishab@example.com", password: str = TEST_PASSWORD
) -> Any:
    return client.post("/auth/login", json={"email": email, "password": password})


# ---------- register ----------


def test_register_202_with_a_generic_message(client: TestClient) -> None:
    response = register(client)
    assert response.status_code == 202
    assert set(response.json()) == {"message"}


def test_register_taken_email_gives_the_same_response(client: TestClient) -> None:
    """Row 5 / D7: the response can't reveal that the email already has an account."""
    first = register(client, username="rishab")
    again = register(client, username="someone_else", password="a different password")
    assert (again.status_code, again.json()) == (first.status_code, first.json())


def test_register_taken_email_changes_nothing(client: TestClient) -> None:
    register(client, password=TEST_PASSWORD)
    register(client, username="attacker", password="attacker password")
    assert login(client, password=TEST_PASSWORD).status_code == 200
    assert login(client, password="attacker password").status_code == 401


def probe_email(client: TestClient, email: str, fresh_username: str) -> int:
    """The attack: claim a fresh username with the target email, then try it again."""
    register(client, email=email, username=fresh_username)
    return int(
        register(
            client, email="prober@example.com", username=fresh_username
        ).status_code
    )


@pytest.mark.xfail(
    strict=True,
    reason="Known gap (CONTRACT.md, threat model section 7): the username 409 reveals "
    "whether an email is registered. Fixed when accounts wait for email verification.",
)
def test_register_does_not_reveal_registered_emails_via_username(
    client: TestClient,
) -> None:
    register(client, email="victim@example.com", username="victim")
    registered = probe_email(client, "victim@example.com", "probe_one")
    unregistered = probe_email(client, "nobody@example.com", "probe_two")
    assert registered == unregistered


def test_register_email_is_case_insensitive(client: TestClient) -> None:
    register(client, email="Rishab@Example.com")
    assert login(client, email="rishab@example.com").status_code == 200


def test_duplicate_username_409_case_insensitive(client: TestClient) -> None:
    register(client, email="a@example.com", username="rishab")
    response = register(client, email="b@example.com", username="RISHAB")
    assert response.status_code == 409
    assert_error(response.json(), "username_taken")


def test_invalid_username_422_with_field_details(client: TestClient) -> None:
    response = register(client, username="a b")
    assert response.status_code == 422
    assert_error(response.json(), "validation_error")
    assert response.json()["error"]["details"][0]["field"] == "username"


def test_short_password_422(client: TestClient) -> None:
    response = register(client, password="7 chars")
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["field"] == "password"


def test_missing_fields_are_required(client: TestClient) -> None:
    response = client.post("/auth/register", json={})
    assert response.status_code == 422
    fields = {d["field"] for d in response.json()["error"]["details"]}
    assert fields == {"email", "username", "password"}


def test_role_in_body_is_rejected(client: TestClient) -> None:
    """Row 12: nobody can make themselves admin at signup."""
    response = client.post(
        "/auth/register",
        json={
            "email": "a@example.com",
            "username": "rishab",
            "password": TEST_PASSWORD,
            "role": "admin",
        },
    )
    assert response.status_code == 422


def test_malformed_json_422(client: TestClient) -> None:
    response = client.post("/auth/register", content=b'{"email": ', headers=JSON)
    assert response.status_code == 422
    assert_error(response.json(), "validation_error")


def test_auth_routes_get_the_413_and_415_checks(client: TestClient) -> None:
    big = client.post("/auth/login", content=b"x" * 5000, headers=JSON)
    assert big.status_code == 413
    wrong_type = client.post(
        "/auth/login", content=b"{}", headers={"Content-Type": "text/plain"}
    )
    assert wrong_type.status_code == 415


def test_password_is_stored_as_an_argon2id_hash(
    client: TestClient, engine: Engine
) -> None:
    """Row 6: only the hash is stored, never the password."""
    register(client)
    with engine.connect() as conn:
        stored = conn.execute(text("SELECT password_hash, role FROM users")).one()
    assert stored.password_hash.startswith("$argon2id$")
    assert TEST_PASSWORD not in stored.password_hash
    assert stored.role == "user"


# ---------- login ----------


def test_login_200_returns_a_bearer_token(client: TestClient) -> None:
    register(client)
    response = login(client)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"access_token", "token_type", "expires_in"}
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900


def test_unknown_email_and_wrong_password_look_identical(client: TestClient) -> None:
    """Row 5: the two failures can't be told apart from the response."""
    register(client)
    wrong_password = login(client, password="not the password")
    unknown_email = login(client, email="nobody@example.com")
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()
    assert_error(wrong_password.json(), "invalid_credentials")


def test_unknown_email_still_spends_a_password_check(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Row 5 (timing): an unknown email runs one Argon2 check, like a real login.

    Measuring time in a test would be flaky, so this checks the check is MADE.
    """
    calls: list[str] = []
    monkeypatch.setattr(security, "spend_password_check_time", calls.append)
    login(client, email="nobody@example.com", password="guess")
    assert calls == ["guess"]


# ---------- access tokens (row 7) ----------


def note_with_token(client: TestClient, token: str) -> Any:
    return client.post(
        "/notes", json={"title": "t"}, headers={"Authorization": f"Bearer {token}"}
    )


def b64url(data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def user_id_in(token: str) -> str:
    claims = jwt.decode(token, options={"verify_signature": False})
    return str(claims["sub"])


def forge(**claims: Any) -> str:
    """A token signed with the REAL test secret, so only the claims are wrong."""
    now = datetime.now(UTC)
    base = {
        "sub": str(uuid.uuid4()),
        "iss": "notes-api",
        "aud": "notes-api",
        "iat": now,
        "exp": now + timedelta(minutes=15),
    }
    payload = {k: v for k, v in {**base, **claims}.items() if v is not None}
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


def test_a_real_token_works(client: TestClient) -> None:
    headers = make_user(client)
    response = client.post("/notes", json={"title": "t"}, headers=headers)
    assert response.status_code == 201


def test_tampered_payload_401(client: TestClient) -> None:
    """Change the payload but keep the old signature: the signature no longer matches."""
    token = make_user(client)["Authorization"].removeprefix("Bearer ")
    header, _, signature = token.split(".")
    other = make_user(client, "priya")["Authorization"].removeprefix("Bearer ")
    tampered_payload = b64url(
        {
            "sub": user_id_in(other),  # pretend to be priya
            "iss": "notes-api",
            "aud": "notes-api",
            "iat": 1,
            "exp": 9999999999,
        }
    )
    response = note_with_token(client, f"{header}.{tampered_payload}.{signature}")
    assert response.status_code == 401
    assert_error(response.json(), "unauthenticated")


def test_alg_none_401(client: TestClient) -> None:
    """An unsigned token that names a real user must still be refused."""
    token = make_user(client)["Authorization"].removeprefix("Bearer ")
    claims = {
        "sub": user_id_in(token),
        "iss": "notes-api",
        "aud": "notes-api",
        "iat": 1,
        "exp": 9999999999,
    }
    unsigned = f"{b64url({'alg': 'none', 'typ': 'JWT'})}.{b64url(claims)}."
    assert note_with_token(client, unsigned).status_code == 401


def test_wrong_audience_401(client: TestClient) -> None:
    token = make_user(client)["Authorization"].removeprefix("Bearer ")
    assert (
        note_with_token(
            client, forge(sub=user_id_in(token), aud="other-app")
        ).status_code
        == 401
    )


def test_wrong_issuer_401(client: TestClient) -> None:
    token = make_user(client)["Authorization"].removeprefix("Bearer ")
    assert (
        note_with_token(
            client, forge(sub=user_id_in(token), iss="someone-else")
        ).status_code
        == 401
    )


def test_expired_token_401(client: TestClient) -> None:
    """A token from the real codec, issued 16 minutes in the past, has expired."""
    token = make_user(client)["Authorization"].removeprefix("Bearer ")
    sixteen_minutes_ago = datetime.now(UTC) - timedelta(minutes=16)
    old = security.TokenCodec(TEST_JWT_SECRET, clock=lambda: sixteen_minutes_ago)
    expired = old.issue(uuid.UUID(user_id_in(token)))
    assert note_with_token(client, expired).status_code == 401


def test_token_without_exp_401(client: TestClient) -> None:
    """`require` makes a missing claim fail, instead of silently skipping its check."""
    token = make_user(client)["Authorization"].removeprefix("Bearer ")
    assert (
        note_with_token(client, forge(sub=user_id_in(token), exp=None)).status_code
        == 401
    )


def test_token_signed_with_another_secret_401(client: TestClient) -> None:
    token = make_user(client)["Authorization"].removeprefix("Bearer ")
    other = security.TokenCodec("a-completely-different-secret-0123456789")
    assert (
        note_with_token(client, other.issue(uuid.UUID(user_id_in(token)))).status_code
        == 401
    )


def test_genuine_token_for_an_unknown_user_401(client: TestClient) -> None:
    assert note_with_token(client, forge()).status_code == 401  # random sub


def test_all_token_failures_share_one_message(client: TestClient) -> None:
    """The client isn't told WHY a token failed (expired vs bad signature)."""
    token = make_user(client)["Authorization"].removeprefix("Bearer ")
    bad_aud = note_with_token(client, forge(sub=user_id_in(token), aud="x")).json()
    bad_sig = note_with_token(client, token[:-2] + "xx").json()
    assert bad_aud == bad_sig


# ---------- startup (row 13) ----------


@pytest.mark.parametrize("secret", [None, "too-short"])
def test_app_refuses_to_start_without_a_proper_secret(
    monkeypatch: pytest.MonkeyPatch, secret: str | None
) -> None:
    if secret is None:
        monkeypatch.delenv("JWT_SECRET", raising=False)
    else:
        monkeypatch.setenv("JWT_SECRET", secret)
    with pytest.raises(RuntimeError, match="JWT_SECRET"), TestClient(app):
        pass


# ---------- generic error shapes ----------


def test_unknown_path_404_in_contract_shape(client: TestClient) -> None:
    response = client.get("/nope")
    assert response.status_code == 404
    assert_error(response.json(), "not_found")


def test_wrong_method_405_with_allow_header(client: TestClient) -> None:
    response = client.get("/auth/login")  # /auth/login only supports POST
    assert response.status_code == 405
    assert_error(response.json(), "method_not_allowed")
    assert "POST" in response.headers["allow"]
