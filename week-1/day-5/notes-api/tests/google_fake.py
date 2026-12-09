"""A fake Google for tests: its own RSA keys, ID tokens it signs, and a fake token endpoint.

Nothing here touches the network. The keys are made fresh for each test run.
"""

import base64
import hashlib
import hmac
import json
import time
from functools import cache
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from notes_api.google import TOKEN_URL, GoogleClient, GoogleSettings

CLIENT_ID = "test-client.apps.googleusercontent.com"
SETTINGS = GoogleSettings(
    CLIENT_ID, "test-client-secret", "http://testserver/auth/google/callback"
)
KID = "fake-google-key-1"
SUBJECT = "100000000000000000001"
EMAIL = "rishab@gmail.com"


@cache
def google_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@cache
def other_key() -> rsa.RSAPrivateKey:
    """Someone else's key: tokens signed with it must be rejected."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeKeys:
    """Google's key set (JWKS): it knows only Google's public key, under KID."""

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        if jwt.get_unverified_header(token).get("kid") != KID:
            raise jwt.PyJWKClientError("no key with that kid")
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(
            google_key().public_key(), as_dict=True
        )
        return jwt.PyJWK({**jwk, "kid": KID, "alg": "RS256", "use": "sig"})


def claims(nonce: str, /, **changes: Any) -> dict[str, Any]:
    """Valid ID-token claims; pass a change to break one (or value None to remove it)."""
    now = int(time.time())
    base = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": SUBJECT,
        "email": EMAIL,
        "email_verified": True,
        "nonce": nonce,
        "iat": now,
        "exp": now + 3600,
    }
    base.update(changes)
    return {k: v for k, v in base.items() if v is not None}


def id_token(
    nonce: str,
    /,
    *,
    key: rsa.RSAPrivateKey | None = None,
    kid: str = KID,
    **changes: Any,
) -> str:
    return jwt.encode(
        claims(nonce, **changes),
        key or google_key(),
        algorithm="RS256",
        headers={"kid": kid},
    )


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unsigned_token(nonce: str) -> str:
    """alg: none, no signature."""
    header = b64url(json.dumps({"alg": "none", "kid": KID}).encode())
    return f"{header}.{b64url(json.dumps(claims(nonce)).encode())}."


def key_confusion_token(nonce: str) -> str:
    """HS256 "signed" with Google's PUBLIC key as the HMAC secret: anyone can make this.
    A server that let the token pick its algorithm would accept it."""
    public_pem = (
        google_key()
        .public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    header = b64url(json.dumps({"alg": "HS256", "kid": KID}).encode())
    payload = b64url(json.dumps(claims(nonce)).encode())
    signature = hmac.new(public_pem, f"{header}.{payload}".encode(), hashlib.sha256)
    return f"{header}.{payload}.{b64url(signature.digest())}"


class FakeTokenEndpoint:
    """Google's token endpoint. Set `id_token` (or `status`) before the exchange happens."""

    def __init__(self) -> None:
        self.id_token: str | None = None
        self.status = 200
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if str(request.url) != TOKEN_URL:
            return httpx.Response(404)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"id_token": self.id_token})

    def form(self) -> dict[str, str]:
        """The form fields of the last request we received."""
        body = self.requests[-1].content.decode()
        return dict(pair.split("=", 1) for pair in body.split("&"))


def fake_client(endpoint: FakeTokenEndpoint) -> GoogleClient:
    http = httpx.Client(transport=httpx.MockTransport(endpoint))
    return GoogleClient(SETTINGS, http, FakeKeys())
