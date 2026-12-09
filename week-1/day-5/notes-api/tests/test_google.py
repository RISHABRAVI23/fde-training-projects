"""google.py against a fake Google: the redirect URL, the code exchange, every ID-token check."""

import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import pytest
from notes_api.google import (
    AUTHORIZE_URL,
    TOKEN_URL,
    GoogleClient,
    GoogleLoginError,
    load_google_settings,
    pkce_challenge,
    start_login,
)

from tests.google_fake import (
    CLIENT_ID,
    EMAIL,
    SETTINGS,
    SUBJECT,
    FakeKeys,
    FakeTokenEndpoint,
    fake_client,
    id_token,
    key_confusion_token,
    other_key,
    unsigned_token,
)

NONCE = "the-nonce-we-made"


@pytest.fixture
def client() -> GoogleClient:
    return fake_client(FakeTokenEndpoint())


# ---------- settings ----------


def test_google_login_is_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    assert load_google_settings() is None


@pytest.mark.parametrize("present", ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"])
def test_half_configured_google_fails_loudly(
    monkeypatch: pytest.MonkeyPatch, present: str
) -> None:
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    monkeypatch.setenv(present, "x")
    with pytest.raises(RuntimeError, match="both"):
        load_google_settings()


# ---------- step 1: the redirect URL ----------


def test_start_login_builds_googles_url_with_pkce() -> None:
    start = start_login(SETTINGS)
    url = urlsplit(start.url)
    assert f"{url.scheme}://{url.netloc}{url.path}" == AUTHORIZE_URL
    params = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert params == {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": SETTINGS.redirect_uri,
        "scope": "openid email",
        "state": start.state,
        "code_challenge": pkce_challenge(start.code_verifier),
        "code_challenge_method": "S256",
        "nonce": start.nonce,
    }
    assert start.code_verifier not in start.url  # only its hash goes out now


def test_each_login_gets_fresh_random_values() -> None:
    a, b = start_login(SETTINGS), start_login(SETTINGS)
    assert (
        len({a.state, b.state, a.code_verifier, b.code_verifier, a.nonce, b.nonce}) == 6
    )
    assert 43 <= len(a.code_verifier) <= 128


def test_pkce_challenge_matches_the_rfc_example() -> None:
    """RFC 7636 appendix B: a known verifier and its known S256 challenge."""
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert pkce_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


# ---------- step 3a: the code exchange ----------


def test_exchange_sends_code_verifier_and_secret_then_verifies() -> None:
    endpoint = FakeTokenEndpoint()
    endpoint.id_token = id_token(NONCE)
    identity = fake_client(endpoint).finish_login(
        code="the-code", code_verifier="the-verifier", nonce=NONCE
    )
    assert (identity.subject, identity.email) == (SUBJECT, EMAIL)
    form = {k: unquote(v) for k, v in endpoint.form().items()}
    assert form == {
        "grant_type": "authorization_code",
        "code": "the-code",
        "code_verifier": "the-verifier",
        "client_id": CLIENT_ID,
        "client_secret": "test-client-secret",
        "redirect_uri": SETTINGS.redirect_uri,
    }


@pytest.mark.parametrize("status", [400, 302, 500])
def test_exchange_refused_or_redirected_fails(status: int) -> None:
    """302 too: redirects are never followed, so the code can't be sent somewhere else."""
    endpoint = FakeTokenEndpoint()
    endpoint.status = status
    with pytest.raises(GoogleLoginError):
        fake_client(endpoint).finish_login(code="c", code_verifier="v", nonce=NONCE)


def test_exchange_never_follows_a_redirect_to_another_host() -> None:
    """The request carries the code and the client secret: it must never be sent on."""
    requests: list[httpx.Request] = []

    def redirecting(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})

    google = GoogleClient(
        SETTINGS, httpx.Client(transport=httpx.MockTransport(redirecting)), FakeKeys()
    )
    with pytest.raises(GoogleLoginError):
        google.finish_login(code="c", code_verifier="v", nonce=NONCE)
    assert [str(r.url) for r in requests] == [TOKEN_URL]  # nothing went to evil.example


def test_exchange_without_an_id_token_fails() -> None:
    with pytest.raises(GoogleLoginError):
        fake_client(FakeTokenEndpoint()).finish_login(
            code="c", code_verifier="v", nonce=NONCE
        )  # endpoint.id_token is None


def test_network_failure_is_a_login_error() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out")

    google = GoogleClient(
        SETTINGS, httpx.Client(transport=httpx.MockTransport(broken)), FakeKeys()
    )
    with pytest.raises(GoogleLoginError):
        google.finish_login(code="c", code_verifier="v", nonce=NONCE)


# ---------- step 3b: every ID-token check ----------


def test_a_valid_id_token_gives_the_identity(client: GoogleClient) -> None:
    identity = client.verify_id_token(
        id_token(NONCE, email="Rishab@Gmail.com"), nonce=NONCE
    )
    assert (identity.subject, identity.email) == (SUBJECT, "rishab@gmail.com")


def an_hour_ago() -> int:
    return int(time.time()) - 3600


BAD_TOKENS: dict[str, Any] = {
    "issued for another app (aud)": lambda: id_token(NONCE, aud="some-other-app"),
    "not from Google (iss)": lambda: id_token(NONCE, iss="https://evil.example"),
    "expired": lambda: id_token(NONCE, iat=an_hour_ago() - 60, exp=an_hour_ago()),
    "another login's nonce": lambda: id_token("someone-elses-nonce"),
    "no nonce": lambda: id_token(NONCE, nonce=None),
    "email not verified": lambda: id_token(NONCE, email_verified=False),
    "email_verified missing": lambda: id_token(NONCE, email_verified=None),
    "email_verified as a string": lambda: id_token(NONCE, email_verified="true"),
    "no email": lambda: id_token(NONCE, email=None),
    "no sub": lambda: id_token(NONCE, sub=None),
    "signed with another key": lambda: id_token(NONCE, key=other_key()),
    "unknown kid": lambda: id_token(NONCE, kid="not-googles"),
    "alg none": lambda: unsigned_token(NONCE),
    "HS256 with the public key": lambda: key_confusion_token(NONCE),
    "tampered payload": lambda: tamper(id_token(NONCE)),
    "not a JWT": lambda: "not-a-jwt",
}


def tamper(token: str) -> str:
    """Swap the payload for one saying a different `sub`, keeping the original signature."""
    header, _, signature = token.split(".")
    other = id_token(NONCE, sub="attacker").split(".")[1]
    return f"{header}.{other}.{signature}"


@pytest.mark.parametrize("make", BAD_TOKENS.values(), ids=BAD_TOKENS.keys())
def test_a_bad_id_token_is_rejected(client: GoogleClient, make: Any) -> None:
    with pytest.raises(GoogleLoginError):
        client.verify_id_token(make(), nonce=NONCE)
