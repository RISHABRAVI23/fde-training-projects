"""Sign in with Google: the OAuth 2.0 authorization code flow with PKCE (threat model row 11).

No FastAPI here. The only outbound calls go to Google's FIXED URLs below (never to a URL from
a request), with a timeout and without following redirects.

The flow:
1. start_login(): random `state`, PKCE `code_verifier` and `nonce`; the URL to send the browser to.
2. Google sends the browser back to our callback with `code` and `state` (the route checks state).
3. GoogleClient.finish_login(): swap the code for tokens (proving we hold the verifier), then
   verify the ID token and return who the user is.
"""

import base64
import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx
import jwt

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
KEYS_URL = (
    "https://www.googleapis.com/oauth2/v3/certs"  # Google's public signing keys (JWKS)
)
ISSUERS = ("https://accounts.google.com", "accounts.google.com")  # Google uses both
ALGORITHM = "RS256"  # pinned: never taken from the token's header
HTTP_TIMEOUT = 10.0  # seconds
DEFAULT_REDIRECT_URI = "http://localhost:8000/auth/google/callback"


class GoogleLoginError(Exception):
    """Anything wrong with the exchange or the ID token. One error: the reason goes to logs only."""


@dataclass(frozen=True)
class GoogleSettings:
    client_id: str
    client_secret: str
    redirect_uri: str  # must match the one registered with Google EXACTLY


def load_google_settings() -> GoogleSettings | None:
    """None when Google login isn't configured (it's optional). Half-configured → crash at startup."""
    client_id = os.environ.get("GOOGLE_CLIENT_ID")
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET")
    if not client_id and not client_secret:
        return None
    if not client_id or not client_secret:
        raise RuntimeError(
            "Set both GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET, or neither."
        )
    return GoogleSettings(
        client_id,
        client_secret,
        os.environ.get("GOOGLE_REDIRECT_URI", DEFAULT_REDIRECT_URI),
    )


# ---------- step 1: where to send the browser ----------


@dataclass(frozen=True)
class LoginStart:
    url: str
    state: str  # must come back unchanged: proves the callback answers OUR request (login CSRF)
    code_verifier: (
        str  # PKCE: only its hash goes to Google now; the verifier itself goes later
    )
    nonce: str  # must appear inside the ID token: ties the token to this login


def pkce_challenge(code_verifier: str) -> str:
    """S256: base64url(SHA-256(verifier)), without "=" padding (RFC 7636)."""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def start_login(settings: GoogleSettings) -> LoginStart:
    state = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)  # 86 characters (PKCE allows 43-128)
    nonce = secrets.token_urlsafe(32)
    query = urlencode(
        {
            "response_type": "code",
            "client_id": settings.client_id,
            "redirect_uri": settings.redirect_uri,
            "scope": "openid email",  # who you are and your email; nothing else
            "state": state,
            "code_challenge": pkce_challenge(code_verifier),
            "code_challenge_method": "S256",
            "nonce": nonce,
        }
    )
    return LoginStart(f"{AUTHORIZE_URL}?{query}", state, code_verifier, nonce)


# ---------- step 3: code → verified identity ----------


@dataclass(frozen=True)
class GoogleIdentity:
    subject: str  # Google's permanent id for the account (`sub`)
    email: str  # verified by Google, lowercased


class SigningKeys(Protocol):
    """What we need from a JWKS client. jwt.PyJWKClient matches; tests pass a fake."""

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK: ...


class GoogleClient:
    def __init__(
        self, settings: GoogleSettings, http: httpx.Client, keys: SigningKeys
    ) -> None:
        self._settings = settings
        self._http = http
        self._keys = keys

    def finish_login(
        self, *, code: str, code_verifier: str, nonce: str
    ) -> GoogleIdentity:
        return self.verify_id_token(self._exchange(code, code_verifier), nonce=nonce)

    def _exchange(self, code: str, code_verifier: str) -> str:
        """POST the code to Google's token endpoint; return the ID token."""
        try:
            response = self._http.post(
                TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": code_verifier,  # Google checks it against the challenge
                    "client_id": self._settings.client_id,
                    "client_secret": self._settings.client_secret,
                    "redirect_uri": self._settings.redirect_uri,
                },
                timeout=HTTP_TIMEOUT,
                follow_redirects=False,
            )
        except httpx.HTTPError as e:
            raise GoogleLoginError(
                f"token request failed: {type(e).__name__}"
            ) from None
        if response.status_code != 200:
            raise GoogleLoginError(f"token endpoint answered {response.status_code}")
        try:
            id_token = response.json()["id_token"]
        except (ValueError, KeyError, TypeError):
            raise GoogleLoginError("no id_token in the token response") from None
        if not isinstance(id_token, str):
            raise GoogleLoginError("id_token is not a string")
        return id_token

    def verify_id_token(self, id_token: str, *, nonce: str) -> GoogleIdentity:
        """Every check, in order. Any failure → GoogleLoginError."""
        try:
            # The header's `kid` is read (unverified) ONLY to pick which Google key to try.
            key = self._keys.get_signing_key_from_jwt(id_token)
            # Pinned algorithm: alg:none, HS256-with-the-public-key etc. all fail.
            # The signature is checked first, then exp and aud.
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key.key,
                algorithms=[ALGORITHM],
                audience=self._settings.client_id,  # issued for US, not another app
                options={"require": ["iss", "aud", "exp", "iat", "sub"]},
            )
        except (jwt.PyJWTError, ValueError, TypeError) as e:
            raise GoogleLoginError(f"invalid ID token: {type(e).__name__}") from None

        if claims["iss"] not in ISSUERS:
            raise GoogleLoginError("ID token not issued by Google")
        token_nonce = claims.get("nonce")
        # bytes: compare_digest raises TypeError on non-ASCII str
        if not isinstance(token_nonce, str) or not hmac.compare_digest(
            token_nonce.encode(), nonce.encode()
        ):
            raise GoogleLoginError("nonce mismatch")
        if claims.get("email_verified") is not True:
            raise GoogleLoginError("email not verified by Google")
        email = claims.get("email")
        if not isinstance(email, str) or "@" not in email:
            raise GoogleLoginError("no email in ID token")
        return GoogleIdentity(subject=str(claims["sub"]), email=email.lower())


def make_google_client(settings: GoogleSettings) -> GoogleClient:
    """The real client. PyJWKClient caches Google's keys and refetches on an unknown `kid`."""
    keys = jwt.PyJWKClient(KEYS_URL, cache_keys=True, timeout=int(HTTP_TIMEOUT))
    return GoogleClient(settings, httpx.Client(), keys)
