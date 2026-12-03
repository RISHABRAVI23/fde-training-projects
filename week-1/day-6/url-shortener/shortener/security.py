"""Passwords and login tokens (DESIGN.md section 2, "Authentication: login tokens"). Standard library only.

Passwords: scrypt, a deliberately slow hash, with a random salt per user. The stored string holds
everything needed to check a password later:  scrypt$n=16384,r=8,p=1$<salt>$<hash>

Tokens: fully random, so a fast hash (SHA-256) is enough to store them safely.
"""

import base64
import hashlib
import hmac
import secrets
from functools import cache

# scrypt cost settings. n = CPU/memory cost (a power of 2), r = block size, p = parallelism.
# Memory used is about 128 * n * r bytes = 16 MiB here. Higher n is slower for attackers AND for us;
# check the current OWASP Password Storage Cheat Sheet before choosing values for production.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
HASH_BYTES = 32
# OpenSSL refuses scrypt above its memory limit unless we raise it
MAXMEM = 64 * 1024 * 1024


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=MAXMEM,
        dklen=HASH_BYTES,
    )


def hash_password(password: str) -> str:
    """Hash a new password with a fresh random salt. Returns the string to store in users.password_hash."""
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    params = f"n={SCRYPT_N},r={SCRYPT_R},p={SCRYPT_P}"
    return f"scrypt${params}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """Re-hash `password` with the salt and settings saved in `stored`, and compare.

    Nothing is ever "unhashed": we repeat the same calculation and check the results match.
    """
    try:
        algorithm, params, salt_b64, digest_b64 = stored.split("$")
        settings = dict(item.split("=") for item in params.split(","))
        n, r, p = int(settings["n"]), int(settings["r"]), int(settings["p"])
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
    except (ValueError, KeyError) as exc:
        # A malformed stored hash is a bug or corrupted data: fail loudly, never "log in anyway".
        raise ValueError("stored password hash is malformed") from exc
    if algorithm != "scrypt":
        raise ValueError(f"unknown password hash algorithm: {algorithm!r}")
    actual = _scrypt(password, salt, n, r, p)
    # compare_digest takes the same time whether the first or the last byte differs
    return hmac.compare_digest(actual, expected)


@cache
def dummy_password_hash() -> str:
    """A hash of a random password nobody knows. Login checks against it when the email doesn't exist,
    so "unknown email" takes as long as "wrong password" (see DESIGN.md: timing)."""
    return hash_password(secrets.token_urlsafe(32))


def new_token() -> str:
    """A login token: 32 random bytes, URL-safe text (43 characters). Given to the client once."""
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    """What the sessions table stores instead of the token: its SHA-256, as 64 hex characters."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
