"""The Redis version of the login limits: same behaviour, shared between servers, fails closed."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from notes_api.deps import get_auth_throttle
from notes_api.main import app
from notes_api.redis_client import make_redis
from notes_api.redis_throttle import RedisSlidingWindowLimiter, redis_auth_throttle
from notes_api.throttle import Limit
from redis import Redis

from tests.conftest import make_user
from tests.helpers import TEST_PASSWORD, MovableClock

THREE_PER_MINUTE = Limit(3, timedelta(minutes=1))


def limiter(redis: Redis, clock: MovableClock) -> RedisSlidingWindowLimiter:
    return RedisSlidingWindowLimiter(redis, "test", THREE_PER_MINUTE, clock)


def test_window_slides_one_event_at_a_time(redis: Redis, clock: MovableClock) -> None:
    lim = limiter(redis, clock)
    lim.record("k")  # t=0
    clock.advance(seconds=20)
    lim.record("k")  # t=20
    assert lim.retry_after("k") is None
    lim.record("k")  # t=20, the same instant: must still count as a third event
    clock.advance(seconds=30)  # t=50: the t=0 event leaves at t=60
    assert lim.retry_after("k") == timedelta(seconds=10)
    clock.advance(seconds=10)
    assert lim.retry_after("k") is None


def test_two_servers_share_one_count(redis: Redis, clock: MovableClock) -> None:
    first, second = limiter(redis, clock), limiter(redis, clock)
    for _ in range(3):
        first.record("k")

    assert second.retry_after("k") == timedelta(minutes=1)


def test_clear_forgets_a_key(redis: Redis, clock: MovableClock) -> None:
    lim = limiter(redis, clock)
    for _ in range(3):
        lim.record("k")
    lim.clear("k")

    assert lim.retry_after("k") is None


@pytest.mark.parametrize("method", ["record", "try_record"])
def test_idle_keys_expire(redis: Redis, clock: MovableClock, method: str) -> None:
    getattr(limiter(redis, clock), method)("k")

    assert 0 < redis.ttl("throttle:test:k") <= 60


def test_simultaneous_requests_cannot_take_more_than_the_limit(
    redis: Redis, clock: MovableClock
) -> None:
    lim = limiter(redis, clock)

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lim.try_record, ["k"] * 50))

    assert results.count(True) == 3


# ---------- Redis unreachable ----------


def take_redis_down(clock: MovableClock) -> None:
    """Point the app's login limits at a Redis that isn't there."""
    throttle = redis_auth_throttle(make_redis("redis://127.0.0.1:1/0"), clock)
    app.dependency_overrides[get_auth_throttle] = lambda: throttle


def test_login_is_refused_even_with_the_right_password(
    client: TestClient, clock: MovableClock
) -> None:
    make_user(client, "asha")
    take_redis_down(clock)

    response = client.post(
        "/auth/login", json={"email": "asha@example.com", "password": TEST_PASSWORD}
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "temporarily_unavailable"
    assert response.headers["Retry-After"] == "5"
    assert "access_token" not in response.text


def test_password_reset_request_is_refused(
    client: TestClient, clock: MovableClock
) -> None:
    take_redis_down(clock)

    response = client.post(
        "/auth/password-reset/request", json={"email": "nobody@example.com"}
    )

    assert response.status_code == 503


def test_someone_already_logged_in_can_still_read_notes(
    client: TestClient, clock: MovableClock
) -> None:
    asha = make_user(client, "asha")
    take_redis_down(clock)

    assert client.get("/notes", headers=asha).status_code == 200
