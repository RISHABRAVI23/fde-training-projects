"""Sign in with Google through the real app, with a fake Google (threat model row 11).

The browser's part is played by hand: follow_redirects=False everywhere, and the cookies
are Secure while the test client talks plain http, so they are passed in a Cookie header,
as a browser would over HTTPS.
"""

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from notes_api.deps import get_app_base_url, get_google_client, get_google_settings
from notes_api.google import AUTHORIZE_URL, pkce_challenge
from notes_api.main import app

from tests.conftest import make_user
from tests.google_fake import (
    SETTINGS,
    FakeTokenEndpoint,
    fake_client,
    id_token,
)
from tests.helpers import TEST_PASSWORD, Deliver, RecordingMailer

APP = "https://app.example/"  # where a finished sign-in lands
JSON = {"Content-Type": "application/json"}


@pytest.fixture
def google(client: TestClient) -> FakeTokenEndpoint:
    """Google is configured, and its token endpoint is this fake (conftest undoes it)."""
    endpoint = FakeTokenEndpoint()
    app.dependency_overrides[get_google_settings] = lambda: SETTINGS
    app.dependency_overrides[get_google_client] = lambda: fake_client(endpoint)
    app.dependency_overrides[get_app_base_url] = lambda: APP
    return endpoint


class Flow:
    """One browser's sign-in: what /start handed out."""

    def __init__(self, client: TestClient) -> None:
        self.response = client.get("/auth/google/start", follow_redirects=False)
        assert self.response.status_code == 302, self.response.text
        query = urlsplit(self.response.headers["location"]).query
        self.params: dict[str, str] = {k: v[0] for k, v in parse_qs(query).items()}
        self.cookie = str(self.response.cookies.get("google_login"))

    @property
    def state(self) -> str:
        return self.params["state"]

    @property
    def nonce(self) -> str:
        return self.params["nonce"]


def callback(
    client: TestClient,
    *,
    cookie: str | None,
    state: str | None,
    code: str | None = "the-code",
    **extra: str,
) -> Any:
    params = {k: v for k, v in {"code": code, "state": state, **extra}.items() if v}
    headers = {} if cookie is None else {"Cookie": f"google_login={cookie}"}
    return client.get(
        "/auth/google/callback", params=params, headers=headers, follow_redirects=False
    )


def sign_in(client: TestClient, google: FakeTokenEndpoint, **claims: Any) -> Any:
    flow = Flow(client)
    google.id_token = id_token(flow.nonce, **claims)
    return callback(client, cookie=flow.cookie, state=flow.state)


def set_cookies(response: Any) -> list[str]:
    return [c.lower() for c in response.headers.get_list("set-cookie")]


def refresh_with(client: TestClient, response: Any) -> Any:
    token = response.cookies.get("refresh_token")
    assert token, set_cookies(response)
    return client.post(
        "/auth/refresh",
        content=b"{}",
        headers={**JSON, "Cookie": f"refresh_token={token}"},
    )


def error_code(response: Any) -> str:
    return str(response.json()["error"]["code"])


def assert_flow_cookie_cleared(response: Any) -> None:
    cleared = [c for c in set_cookies(response) if c.startswith("google_login=")]
    assert len(cleared) == 1 and "max-age=0" in cleared[0], set_cookies(response)


# ---------- not configured ----------


@pytest.mark.parametrize("path", ["/auth/google/start", "/auth/google/callback"])
def test_without_configuration_the_routes_are_not_found(
    client: TestClient, path: str
) -> None:
    app.dependency_overrides[get_google_settings] = lambda: None
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 404
    assert error_code(response) == "not_found"


# ---------- /start ----------


def test_start_redirects_to_google_with_pkce_state_and_nonce(
    client: TestClient, google: FakeTokenEndpoint
) -> None:
    flow = Flow(client)
    location = urlsplit(flow.response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == AUTHORIZE_URL
    state, verifier, nonce = flow.cookie.split(".")
    assert (flow.state, flow.nonce) == (state, nonce)
    assert flow.params["code_challenge"] == pkce_challenge(verifier)
    assert flow.params["redirect_uri"] == SETTINGS.redirect_uri


def test_start_keeps_the_flow_in_a_locked_down_short_cookie(
    client: TestClient, google: FakeTokenEndpoint
) -> None:
    (cookie,) = set_cookies(Flow(client).response)
    assert cookie.startswith("google_login=")
    for part in (
        "httponly",
        "secure",
        "samesite=lax",
        "path=/auth/google",
        "max-age=600",
    ):
        assert part in cookie


def test_each_start_is_a_new_flow(
    client: TestClient, google: FakeTokenEndpoint
) -> None:
    assert Flow(client).cookie != Flow(client).cookie


# ---------- /callback: success ----------


def test_sign_in_sets_the_refresh_cookie_and_goes_to_the_app(
    client: TestClient, google: FakeTokenEndpoint
) -> None:
    response = sign_in(client, google)
    assert response.status_code == 302
    assert response.headers["location"] == APP  # fixed, and no token in it
    refresh_cookie = next(
        c for c in set_cookies(response) if c.startswith("refresh_token=")
    )
    for part in ("httponly", "secure", "samesite=strict", "path=/auth"):
        assert part in refresh_cookie
    assert_flow_cookie_cleared(response)

    refreshed = refresh_with(client, response)  # what the app does next
    assert refreshed.status_code == 200, refreshed.text
    me = {"Authorization": f"Bearer {refreshed.json()['access_token']}"}
    assert client.get("/notes", headers=me).status_code == 200


def test_the_verifier_from_the_cookie_is_sent_to_google(
    client: TestClient, google: FakeTokenEndpoint
) -> None:
    flow = Flow(client)
    google.id_token = id_token(flow.nonce)
    callback(client, cookie=flow.cookie, state=flow.state)
    assert google.form()["code_verifier"] == flow.cookie.split(".")[1]


def test_signing_in_again_is_the_same_account(
    client: TestClient, google: FakeTokenEndpoint
) -> None:
    def access(response: Any) -> dict[str, str]:
        token = refresh_with(client, response).json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    first = access(sign_in(client, google))
    client.post("/notes", json={"title": "mine"}, headers=first)
    again = access(sign_in(client, google, email="new-address@gmail.com"))
    titles = [n["title"] for n in client.get("/notes", headers=again).json()["items"]]
    assert titles == ["mine"]


# ---------- /callback: refused ----------


def test_wrong_state_is_refused_before_calling_google(
    client: TestClient, google: FakeTokenEndpoint
) -> None:
    flow = Flow(client)
    response = callback(client, cookie=flow.cookie, state=Flow(client).state)
    assert response.status_code == 400
    assert error_code(response) == "invalid_oauth_state"
    assert google.requests == []  # the code was never exchanged
    assert_flow_cookie_cleared(response)


@pytest.mark.parametrize(
    "cookie",
    [None, "", "only-one-part", "a.b", "a.b.c.d", "a..c"],
    ids=["no cookie", "empty", "1 part", "2 parts", "4 parts", "empty part"],
)
def test_missing_or_broken_flow_cookie_is_refused(
    client: TestClient, google: FakeTokenEndpoint, cookie: str | None
) -> None:
    """No cookie = the callback was opened in a browser that never started this sign-in:
    an attacker's link (login CSRF)."""
    flow = Flow(client)
    response = callback(client, cookie=cookie, state=flow.state)
    assert response.status_code == 400
    assert error_code(response) == "invalid_oauth_state"
    assert google.requests == []


@pytest.mark.parametrize("state", [None, "é-not-ascii"])
def test_missing_or_strange_state_is_refused(
    client: TestClient, google: FakeTokenEndpoint, state: str | None
) -> None:
    response = callback(client, cookie=Flow(client).cookie, state=state)
    assert response.status_code == 400
    assert error_code(response) == "invalid_oauth_state"


def test_cancel_at_google_is_a_failed_sign_in(
    client: TestClient, google: FakeTokenEndpoint
) -> None:
    flow = Flow(client)
    response = callback(
        client, cookie=flow.cookie, state=flow.state, code=None, error="access_denied"
    )
    assert response.status_code == 400
    assert error_code(response) == "google_login_failed"
    assert google.requests == []
    assert_flow_cookie_cleared(response)


@pytest.mark.parametrize(
    "claims",
    [
        {"nonce": "another-logins-nonce"},
        {"aud": "another-app"},
        {"email_verified": False},
    ],
    ids=["nonce", "aud", "unverified email"],
)
def test_a_bad_id_token_signs_no_one_in(
    client: TestClient, google: FakeTokenEndpoint, claims: dict[str, Any]
) -> None:
    flow = Flow(client)
    google.id_token = id_token(claims.pop("nonce", flow.nonce), **claims)
    response = callback(client, cookie=flow.cookie, state=flow.state)
    assert response.status_code == 400
    assert error_code(response) == "google_login_failed"
    assert not any(c.startswith("refresh_token=") for c in set_cookies(response))
    assert_flow_cookie_cleared(response)


def test_google_refusing_the_code_is_a_failed_sign_in(
    client: TestClient, google: FakeTokenEndpoint
) -> None:
    google.status = 400  # e.g. the code was already used
    flow = Flow(client)
    response = callback(client, cookie=flow.cookie, state=flow.state)
    assert response.status_code == 400
    assert error_code(response) == "google_login_failed"


# ---------- no automatic linking (pre-account takeover) ----------


def test_email_of_a_password_account_is_refused_not_linked(
    client: TestClient, google: FakeTokenEndpoint
) -> None:
    make_user(client, "rishab")  # registered rishab@example.com with a password
    response = sign_in(client, google, email="Rishab@Example.com")
    assert response.status_code == 409
    assert error_code(response) == "account_exists"
    assert not any(c.startswith("refresh_token=") for c in set_cookies(response))
    assert_flow_cookie_cleared(response)
    login = client.post(  # the password account is untouched and still works
        "/auth/login", json={"email": "rishab@example.com", "password": TEST_PASSWORD}
    )
    assert login.status_code == 200, login.text


def test_a_google_only_account_has_no_password_way_in(
    client: TestClient,
    google: FakeTokenEndpoint,
    mailbox: RecordingMailer,
    deliver: Deliver,
) -> None:
    sign_in(client, google, email="rishab@gmail.com")
    client.post(
        "/auth/password-reset/request", json={"email": "rishab@gmail.com"}, headers=JSON
    )
    deliver()  # run any job that was queued; there must be none that sends mail
    assert mailbox.sent == []  # no reset link: there's no password to reset
    register = client.post(
        "/auth/register",
        json={
            "email": "rishab@gmail.com",
            "username": "imposter",
            "password": "x" * 12,
        },
    )
    assert register.status_code == 202  # same answer as always (D7)...
    login = client.post(
        "/auth/login", json={"email": "rishab@gmail.com", "password": "x" * 12}
    )
    assert login.status_code == 401  # ...but no password account was created
