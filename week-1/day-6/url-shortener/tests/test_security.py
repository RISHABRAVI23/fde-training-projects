import re

import pytest

from shortener.security import (
    dummy_password_hash,
    hash_password,
    new_token,
    token_digest,
    verify_password,
)


def test_right_password_verifies() -> None:
    stored = hash_password("sunshine123")
    assert verify_password("sunshine123", stored)


def test_wrong_password_fails() -> None:
    stored = hash_password("sunshine123")
    assert not verify_password("sunshine124", stored)
    assert not verify_password("", stored)


def test_same_password_gives_different_hashes_because_of_the_salt() -> None:
    assert hash_password("sunshine123") != hash_password("sunshine123")


def test_stored_format_holds_algorithm_settings_salt_and_hash() -> None:
    stored = hash_password("sunshine123")
    assert re.fullmatch(
        r"scrypt\$n=\d+,r=\d+,p=\d+\$[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+", stored
    )
    assert "sunshine123" not in stored


def test_unicode_password_round_trips() -> None:
    stored = hash_password("pässwörd-密码")
    assert verify_password("pässwörd-密码", stored)


def test_malformed_stored_hash_raises_instead_of_passing() -> None:
    with pytest.raises(ValueError):
        verify_password("x", "not-a-hash")
    with pytest.raises(ValueError):
        verify_password("x", "md5$n=1,r=1,p=1$AAAA$AAAA")


def test_dummy_hash_is_stable_and_matches_nothing_obvious() -> None:
    assert dummy_password_hash() == dummy_password_hash()  # computed once
    assert not verify_password("password", dummy_password_hash())


def test_tokens_are_random_and_long() -> None:
    tokens = {new_token() for _ in range(100)}
    assert len(tokens) == 100
    assert all(len(t) == 43 for t in tokens)


def test_token_digest_is_sha256_hex_and_deterministic() -> None:
    token = new_token()
    assert re.fullmatch(r"[0-9a-f]{64}", token_digest(token))
    assert token_digest(token) == token_digest(token)
    assert token_digest(token) != token_digest(token + "x")
