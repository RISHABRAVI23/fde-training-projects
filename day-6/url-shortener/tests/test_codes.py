import re

from shortener.codes import ALPHABET, CODE_PATTERN, new_code


def test_codes_match_the_database_check() -> None:
    for _ in range(1000):
        assert re.fullmatch(CODE_PATTERN, new_code())


def test_alphabet_is_62_characters() -> None:
    assert len(set(ALPHABET)) == 62


def test_codes_are_random() -> None:
    codes = {new_code() for _ in range(1000)}
    assert len(codes) == 1000  # a repeat in 1000 draws from 2.2e14 would be astonishing


def test_both_cases_and_digits_appear() -> None:
    chars = "".join(new_code() for _ in range(1000))
    assert re.search("[a-z]", chars)
    assert re.search("[A-Z]", chars)
    assert re.search("[0-9]", chars)
