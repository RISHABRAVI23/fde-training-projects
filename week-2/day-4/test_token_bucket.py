"""Tests for TokenBucket. A fake clock lets time jump without waiting."""

import pytest
from token_bucket import TokenBucket


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_full_bucket_allows_capacity_then_refuses() -> None:
    clock = FakeClock()
    bucket = TokenBucket(capacity=5, seconds_per_token=12, clock=clock)

    results = [bucket.allow() for _ in range(7)]

    assert results == [True] * 5 + [False] * 2


def test_tokens_refill_over_time() -> None:
    # TODO: empty the bucket, move clock.now to 24, check how many are allowed
    clock = FakeClock()
    bucket = TokenBucket(5, 12, clock)
    bucket.available_tokens = 0
    clock.now = 24
    allowed = 0
    while bucket.allow():
        allowed += 1

    assert allowed == 2


def test_refill_never_goes_above_capacity() -> None:
    # TODO: wait an hour, check how many are allowed
    clock = FakeClock()
    bucket = TokenBucket(5, 12, clock)
    clock.now = 3600
    allowed = 0
    while bucket.allow():
        allowed += 1

    assert allowed == 5


def test_partial_refill_is_not_lost() -> None:
    # TODO: empty the bucket, call allow() at 6 seconds, then again at 12.
    # What should each call return?
    clock = FakeClock()
    bucket = TokenBucket(5, 12, clock)
    bucket.available_tokens = 0
    clock.now = 6
    assert not bucket.allow()
    clock.now = 12
    assert bucket.allow()


@pytest.mark.parametrize(("capacity", "seconds_per_token"), [(0, 12), (5, 0), (-1, 12)])
def test_invalid_settings_are_rejected(capacity: int, seconds_per_token: float) -> None:
    # TODO: decide which error TokenBucket should raise, then use pytest.raises
    clock = FakeClock()
    with pytest.raises(ValueError):
        TokenBucket(capacity, seconds_per_token, clock)
