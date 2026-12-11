"""The Redis setting is required, and the test Redis is reachable."""

import pytest
from fastapi.testclient import TestClient
from notes_api.main import app
from notes_api.redis_client import make_redis, redis_url
from redis import Redis

from tests.helpers import TEST_DATABASE_URL, TEST_JWT_SECRET


@pytest.mark.parametrize("value", [None, ""], ids=["missing", "empty"])
def test_redis_url_is_required(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("REDIS_URL", raising=False)
    else:
        monkeypatch.setenv("REDIS_URL", value)
    with pytest.raises(RuntimeError, match="REDIS_URL"):
        redis_url()


def test_app_refuses_to_start_without_redis_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.delenv("REDIS_URL", raising=False)
    with pytest.raises(RuntimeError, match="REDIS_URL"), TestClient(app):
        pass


def test_a_value_can_be_stored_and_read_back(redis: Redis) -> None:
    redis.set("greeting", "hello")
    assert redis.get("greeting") == "hello"  # a str, not bytes


def test_a_bad_url_is_an_error_not_ignored() -> None:
    with pytest.raises(ValueError):
        make_redis("not-a-redis-url")
