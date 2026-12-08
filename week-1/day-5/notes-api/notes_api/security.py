"""Passwords (Argon2id), access tokens (HS256 JWTs) and refresh tokens. No FastAPI or SQLAlchemy here.

Threat model rows covered: 5 (equal timing for unknown emails), 6 (hashes only), 7 (token checks).
"""

import hashlib
import os
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from functools import cache

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from notes_api.store import Clock

# ---------- passwords ----------

# argon2-cffi's defaults are Argon2id with the RFC 9106 "low memory" parameters.
_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    """An Argon2id hash string: algorithm, cost settings, random salt and hash, all in one."""
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """True if the password matches. A malformed stored hash raises: that's a bug, not a wrong password."""
    try:
        return _hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False


@cache  # computed once, on first use, not at import time (hashing is deliberately slow)
def _dummy_hash() -> str:
    return _hasher.hash("not a real password: used only to equalise timing")


def spend_password_check_time(password: str) -> None:
    """Run one full Argon2 verify for an email that has no account.

    Without this, "no such email" answers in ~1 ms and "wrong password" in ~50 ms,
    and the difference reveals which emails are registered (threat model row 5).
    """
    verify_password(_dummy_hash(), password)


# ---------- access tokens ----------

ALGORITHM = "HS256"  # fixed by the server; never read from the token's header
ISSUER = "notes-api"
AUDIENCE = "notes-api"
ACCESS_TOKEN_LIFETIME = timedelta(minutes=15)  # decision D2
MIN_SECRET_LENGTH = 32


class InvalidTokenError(Exception):
    """The token is missing a part, tampered with, expired, or not meant for this API."""


def load_jwt_secret() -> str:
    """JWT_SECRET from the environment. Missing or short → crash at startup, never a default."""
    secret = os.environ.get("JWT_SECRET")
    if not secret:
        raise RuntimeError("JWT_SECRET is not set. Set it in the environment.")
    if len(secret) < MIN_SECRET_LENGTH:
        raise RuntimeError(
            f"JWT_SECRET must be at least {MIN_SECRET_LENGTH} characters."
        )
    return secret


def now() -> datetime:
    """The current UTC time (the default clock; tests pass their own)."""
    return datetime.now(UTC)


_now = now  # TokenCodec's default clock


# ---------- refresh and password-reset tokens ----------

REFRESH_TOKEN_LIFETIME = timedelta(days=14)  # decision D3
REFRESH_GRACE_WINDOW = timedelta(seconds=30)  # decision D3
RESET_TOKEN_LIFETIME = timedelta(minutes=30)  # decision D6


def new_random_token() -> str:
    """32 random bytes from the OS's secure generator, URL-safe text. Unguessable."""
    return secrets.token_urlsafe(32)


def hash_random_token(token: str) -> str:
    """SHA-256, hex. A FAST hash is right here (unlike passwords): the token is 256 random
    bits, so there is nothing to guess, and a plain hash lets us look it up directly."""
    return hashlib.sha256(token.encode()).hexdigest()


class TokenCodec:
    """Issues and checks access tokens. The clock is injectable so tests can make expired tokens."""

    def __init__(self, secret: str, clock: Clock = _now) -> None:
        self._secret = secret
        self._clock = clock

    def issue(self, user_id: uuid.UUID) -> str:
        now = self._clock()
        claims = {
            "sub": str(user_id),
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + ACCESS_TOKEN_LIFETIME,
        }
        return jwt.encode(claims, self._secret, algorithm=ALGORITHM)

    def verify(self, token: str) -> uuid.UUID:
        """The user id in a valid token, or InvalidTokenError.

        PyJWT checks, in this order: the algorithm is in our allow-list (so `alg: none` and
        any other algorithm fail), the signature, then exp, iss and aud. `require` makes a
        token that simply leaves a claim out fail too, instead of skipping that check.
        """
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=[ALGORITHM],
                issuer=ISSUER,
                audience=AUDIENCE,
                options={"require": ["sub", "iss", "aud", "iat", "exp"]},
            )
            return uuid.UUID(claims["sub"])
        except (jwt.InvalidTokenError, ValueError, TypeError) as e:
            raise InvalidTokenError(str(e)) from None
