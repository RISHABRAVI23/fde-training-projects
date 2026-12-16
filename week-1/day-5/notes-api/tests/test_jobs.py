"""Tests for the pure job rules (jobs.py): no database needed."""

from datetime import timedelta

import pytest
from notes_api.jobs import retry_delay

BASE = timedelta(seconds=5)
CAP = timedelta(minutes=10)


def never_wait() -> float:
    return 0.0


def almost_max() -> float:
    return 0.999999


@pytest.mark.parametrize(
    ("attempts_made", "ceiling_seconds"),
    [(1, 5), (2, 10), (3, 20), (4, 40), (5, 80)],
)
def test_ceiling_doubles_with_every_failed_attempt(
    attempts_made: int, ceiling_seconds: int
) -> None:
    delay = retry_delay(attempts_made, base=BASE, cap=CAP, rng=almost_max)
    assert delay <= timedelta(seconds=ceiling_seconds)
    assert delay > timedelta(seconds=ceiling_seconds * 0.99)


def test_jitter_scales_the_wait_between_zero_and_the_ceiling() -> None:
    assert retry_delay(3, base=BASE, cap=CAP, rng=never_wait) == timedelta(0)
    assert retry_delay(3, base=BASE, cap=CAP, rng=lambda: 0.5) == timedelta(seconds=10)


def test_the_wait_never_exceeds_the_cap() -> None:
    assert retry_delay(12, base=BASE, cap=CAP, rng=almost_max) <= CAP


def test_a_huge_attempt_count_does_not_overflow() -> None:
    assert retry_delay(10_000, base=BASE, cap=CAP, rng=almost_max) <= CAP


def test_real_randomness_stays_inside_the_bounds() -> None:
    for _ in range(200):
        assert timedelta(0) <= retry_delay(4) <= timedelta(seconds=40)


@pytest.mark.parametrize("attempts_made", [0, -1])
def test_attempts_made_must_be_at_least_one(attempts_made: int) -> None:
    with pytest.raises(ValueError):
        retry_delay(attempts_made)
