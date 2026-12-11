"""The rate limiters, with a clock the tests move by hand: no waiting, no HTTP."""

from datetime import timedelta

import pytest
from notes_api.throttle import (
    AuthThrottle,
    Limit,
    SlidingWindowLimiter,
    TooManyAttemptsError,
)

from tests.helpers import MovableClock

THREE_PER_MINUTE = Limit(3, timedelta(minutes=1))


@pytest.fixture
def clock() -> MovableClock:
    return MovableClock()


def test_allows_up_to_the_limit_then_refuses(clock: MovableClock) -> None:
    limiter = SlidingWindowLimiter(THREE_PER_MINUTE, clock)
    for _ in range(3):
        assert limiter.retry_after("k") is None
        limiter.record("k")
    assert limiter.retry_after("k") == timedelta(minutes=1)


def test_window_slides_one_event_at_a_time(clock: MovableClock) -> None:
    limiter = SlidingWindowLimiter(THREE_PER_MINUTE, clock)
    limiter.record("k")  # t=0
    clock.advance(seconds=20)
    limiter.record("k")  # t=20
    limiter.record("k")  # t=20
    clock.advance(seconds=30)  # t=50: the t=0 event leaves at t=60
    assert limiter.retry_after("k") == timedelta(seconds=10)
    clock.advance(seconds=10)  # t=60: exactly one window later, the first event is gone
    assert limiter.retry_after("k") is None


def test_keys_are_counted_separately(clock: MovableClock) -> None:
    limiter = SlidingWindowLimiter(THREE_PER_MINUTE, clock)
    for _ in range(3):
        limiter.record("a")
    assert limiter.retry_after("a") is not None
    assert limiter.retry_after("b") is None


def test_clear_forgets_a_key(clock: MovableClock) -> None:
    limiter = SlidingWindowLimiter(THREE_PER_MINUTE, clock)
    for _ in range(3):
        limiter.record("k")
    limiter.clear("k")
    assert limiter.retry_after("k") is None


def test_expired_keys_are_swept(
    clock: MovableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SlidingWindowLimiter, "SWEEP_AT", 2)
    limiter = SlidingWindowLimiter(THREE_PER_MINUTE, clock)
    limiter.record("old1")
    limiter.record("old2")
    clock.advance(minutes=2)
    limiter.record("new")  # 3 keys > 2: the two expired ones are dropped
    assert set(limiter._events) == {"new"}


# ---------- AuthThrottle ----------


def throttle(clock: MovableClock) -> AuthThrottle:
    return AuthThrottle(
        clock,
        per_email=Limit(5, timedelta(minutes=15)),
        per_ip=Limit(8, timedelta(minutes=15)),
    )


def fail(
    t: AuthThrottle, times: int, email: str = "a@x.com", ip: str = "1.1.1.1"
) -> None:
    for _ in range(times):
        t.check(email, ip)
        t.failed(email, ip)


def test_sixth_failure_for_an_email_is_refused(clock: MovableClock) -> None:
    t = throttle(clock)
    fail(t, 5)
    with pytest.raises(TooManyAttemptsError) as caught:
        t.check("a@x.com", "1.1.1.1")
    assert caught.value.retry_after == timedelta(minutes=15)
    t.check("b@x.com", "2.2.2.2")  # someone else is not affected


def test_ip_limit_catches_one_address_trying_many_emails(clock: MovableClock) -> None:
    t = throttle(clock)
    for i in range(8):
        fail(t, 1, email=f"user{i}@x.com")  # never more than 1 failure per email
    with pytest.raises(TooManyAttemptsError):
        t.check("fresh@x.com", "1.1.1.1")
    t.check("fresh@x.com", "9.9.9.9")  # another address is fine


def test_success_clears_the_emails_failures_but_not_the_ips(
    clock: MovableClock,
) -> None:
    t = throttle(clock)
    fail(t, 4)
    t.succeeded("a@x.com")
    # the email's count restarted, so 4 more failures are allowed again
    fail(t, 4)
    with pytest.raises(TooManyAttemptsError):
        t.check("other@x.com", "1.1.1.1")  # but the IP has 8 failures in the window


def test_retry_after_is_the_longer_of_the_two_waits(clock: MovableClock) -> None:
    t = throttle(clock)
    for i in range(8):
        fail(
            t, 1, email=f"user{i}@x.com", ip="1.1.1.1"
        )  # IP used up at t=0 -> free at t=15
    clock.advance(minutes=5)
    fail(t, 5, ip="2.2.2.2")  # a@x.com used up at t=5 -> free at t=20
    with pytest.raises(TooManyAttemptsError) as caught:
        t.check("a@x.com", "1.1.1.1")  # waits: IP 10 min, email 15 min
    assert caught.value.retry_after == timedelta(minutes=15)


def test_reset_requests_also_sweep_expired_emails(
    clock: MovableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reset route needs no login: random emails must not pile up in memory forever."""
    monkeypatch.setattr(SlidingWindowLimiter, "SWEEP_AT", 2)
    t = AuthThrottle(clock)
    for i in range(3):
        assert t.allow_reset_request(f"random{i}@x.com")
    clock.advance(hours=2)
    assert t.allow_reset_request("new@x.com")
    assert isinstance(t._resets, SlidingWindowLimiter)
    assert set(t._resets._events) == {"new@x.com"}


def test_checking_a_key_does_not_store_it(clock: MovableClock) -> None:
    """check() runs on EVERY login: merely asking must not add an entry."""
    limiter = SlidingWindowLimiter(THREE_PER_MINUTE, clock)
    assert limiter.retry_after("never-recorded") is None
    assert limiter._events == {}
