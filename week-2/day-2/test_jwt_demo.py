"""Tests for jwt_demo.py: genuine tokens are accepted, everything else raises InvalidToken."""

import hashlib
import hmac
import json
import time

import pytest
from jwt_demo import InvalidToken, b64url_encode, sign, verify

SECRET = b"test-secret"
HEADER = {"alg": "HS256", "typ": "JWT"}


def part(data: object) -> str:
    """A dict (or any JSON value) as one Base64url token part."""
    return b64url_encode(json.dumps(data).encode())


def make_token(header_part: str, payload_part: str, secret: bytes = SECRET) -> str:
    """A CORRECTLY signed token from any two parts: for headers sign() won't produce."""
    message = header_part + "." + payload_part
    signature = hmac.new(secret, message.encode(), hashlib.sha256).digest()
    return message + "." + b64url_encode(signature)


def fresh_payload(**extra: object) -> dict[str, object]:
    """A payload that expires in one minute, plus any extra claims."""
    return {"sub": "rishab", "exp": int(time.time()) + 60, **extra}


# ---------- worked examples ----------


def test_genuine_token_is_accepted() -> None:
    payload = fresh_payload()
    assert verify(sign(payload, SECRET), SECRET) == payload


def test_tampered_payload_is_rejected() -> None:
    header_part, _, signature = sign(fresh_payload(), SECRET).split(".")
    forged = header_part + "." + part(fresh_payload(sub="priya")) + "." + signature
    with pytest.raises(InvalidToken):
        verify(forged, SECRET)


# ---------- forged or wrongly signed ----------


def test_wrong_secret_is_rejected() -> None:
    token = sign(fresh_payload(), SECRET)
    with pytest.raises(InvalidToken, match="signature"):
        verify(token, b"some-other-secret")


def test_alg_none_is_rejected() -> None:
    token = part({"alg": "none", "typ": "JWT"}) + "." + part(fresh_payload()) + "."
    with pytest.raises(InvalidToken, match="algorithm"):
        verify(token, SECRET)


def test_non_ascii_signature_is_rejected() -> None:
    header_part, payload_part, _ = sign(fresh_payload(), SECRET).split(".")
    with pytest.raises(InvalidToken, match="signature"):
        verify(header_part + "." + payload_part + ".é", SECRET)


# ---------- expiry ----------


def test_expired_token_is_rejected() -> None:
    token = sign(fresh_payload(exp=int(time.time()) - 60), SECRET)
    with pytest.raises(InvalidToken, match="expired"):
        verify(token, SECRET)


def test_missing_exp_is_rejected() -> None:
    token = sign({"sub": "rishab"}, SECRET)
    with pytest.raises(InvalidToken, match="no expiry"):
        verify(token, SECRET)


@pytest.mark.parametrize("bad_exp", ["9999999999", None, True])
def test_non_number_exp_is_rejected(bad_exp: object) -> None:
    token = sign(fresh_payload(exp=bad_exp), SECRET)
    with pytest.raises(InvalidToken, match="invalid expiry"):
        verify(token, SECRET)


# ---------- malformed tokens ----------


@pytest.mark.parametrize("token", ["", "only.two", "one.two.three.four"])
def test_wrong_number_of_parts_is_rejected(token: str) -> None:
    with pytest.raises(InvalidToken, match="number of parts"):
        verify(token, SECRET)


def test_header_that_is_not_json_is_rejected() -> None:
    token = make_token(b64url_encode(b"nope"), part(fresh_payload()))
    with pytest.raises(InvalidToken, match="json"):
        verify(token, SECRET)


def test_signed_payload_that_is_not_json_is_rejected() -> None:
    token = make_token(part(HEADER), b64url_encode(b"nope"))
    with pytest.raises(InvalidToken, match="json"):
        verify(token, SECRET)
