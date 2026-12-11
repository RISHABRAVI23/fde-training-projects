"""The per-user rate limit: the bucket itself, then what a caller of the API sees."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from notes_api.deps import get_rate_limiter
from notes_api.main import app
from notes_api.rate_limit import RateLimiter, rate_limiter_from_env
from notes_api.redis_client import make_redis
from redis import Redis

from tests.conftest import make_user


class Seconds:
    """A clock in seconds that only moves when a test moves it."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


# ---------- the bucket ----------


def test_a_burst_is_allowed_then_refused_with_the_wait(redis: Redis) -> None:
    limiter = RateLimiter(redis, capacity=3, seconds_per_token=10, clock=Seconds())

    assert [limiter.seconds_to_wait("a") for _ in range(4)] == [0, 0, 0, 10]


def test_tokens_come_back_with_time(redis: Redis) -> None:
    clock = Seconds()
    limiter = RateLimiter(redis, capacity=1, seconds_per_token=10, clock=clock)
    assert limiter.seconds_to_wait("a") == 0

    clock.now += 9.5
    assert limiter.seconds_to_wait("a") == 1  # 0.5 s left, rounded up, never 0

    clock.now += 0.5
    assert limiter.seconds_to_wait("a") == 0


def test_each_key_has_its_own_bucket(redis: Redis) -> None:
    limiter = RateLimiter(redis, capacity=1, clock=Seconds())
    assert limiter.seconds_to_wait("a") == 0
    assert limiter.seconds_to_wait("a") > 0

    assert limiter.seconds_to_wait("b") == 0


def test_an_idle_bucket_expires(redis: Redis) -> None:
    RateLimiter(redis, capacity=5, seconds_per_token=2).seconds_to_wait("a")

    assert 0 < redis.ttl("rate:a") <= 10


def test_simultaneous_requests_cannot_beat_the_limit(redis: Redis) -> None:
    limiter = RateLimiter(redis, capacity=5, clock=Seconds())

    with ThreadPoolExecutor(max_workers=20) as pool:
        waits = list(pool.map(limiter.seconds_to_wait, ["a"] * 50))

    assert waits.count(0) == 5


def test_redis_unreachable_allows_the_request() -> None:
    limiter = RateLimiter(make_redis("redis://127.0.0.1:1/0"), capacity=1)

    assert [limiter.seconds_to_wait("a") for _ in range(3)] == [0, 0, 0]


@pytest.mark.parametrize(("capacity", "seconds"), [(0, 1.0), (1, 0.0), (1, -1.0)])
def test_nonsense_limits_are_rejected(
    redis: Redis, capacity: int, seconds: float
) -> None:
    with pytest.raises(ValueError):
        RateLimiter(redis, capacity=capacity, seconds_per_token=seconds)


def test_limits_can_be_set_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, redis: Redis
) -> None:
    monkeypatch.setenv("RATE_LIMIT_BURST", "2")
    monkeypatch.setenv("RATE_LIMIT_SECONDS_PER_TOKEN", "30")
    limiter = rate_limiter_from_env(redis)

    assert [limiter.seconds_to_wait("a") for _ in range(3)] == [0, 0, 30]


# ---------- the API ----------


def limit_to(redis: Redis, capacity: int) -> None:
    limiter = RateLimiter(
        redis, capacity=capacity, seconds_per_token=60, clock=Seconds()
    )
    app.dependency_overrides[get_rate_limiter] = lambda: limiter


def test_too_many_requests_get_429_with_retry_after(
    client: TestClient, redis: Redis
) -> None:
    asha = make_user(client, "asha")
    limit_to(redis, 2)

    statuses = [client.get("/notes", headers=asha).status_code for _ in range(2)]
    refused = client.get("/notes", headers=asha)

    assert statuses == [200, 200]
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limited"
    assert refused.headers["Retry-After"] == "60"


def test_one_user_hitting_the_limit_does_not_block_another(
    client: TestClient, redis: Redis
) -> None:
    asha, ravi = make_user(client, "asha"), make_user(client, "ravi")
    limit_to(redis, 1)
    client.get("/notes", headers=asha)
    assert client.get("/notes", headers=asha).status_code == 429

    assert client.get("/notes", headers=ravi).status_code == 200


def test_a_request_with_a_body_costs_only_one_token(
    client: TestClient, redis: Redis
) -> None:
    # current_user is needed twice here (the route and the body); it must run once
    asha = make_user(client, "asha")
    limit_to(redis, 2)
    note = {"title": "t", "body": "b", "tags": []}

    statuses = [
        client.post("/notes", json=note, headers=asha).status_code for _ in range(3)
    ]

    assert statuses == [201, 201, 429]


def test_a_bad_token_is_401_not_429(client: TestClient, redis: Redis) -> None:
    limit_to(redis, 1)
    bad = {"Authorization": "Bearer nonsense"}

    statuses = [client.get("/notes", headers=bad).status_code for _ in range(3)]

    assert statuses == [401, 401, 401]
