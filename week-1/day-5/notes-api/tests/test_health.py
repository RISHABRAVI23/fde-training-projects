"""Health endpoints: live never depends on anything; ready says which dependency is down, not why."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from notes_api.deps import get_redis, get_session
from notes_api.main import app


class DeadRedis:
    def ping(self) -> None:
        raise ConnectionError("redis://:hunter2@internal-host:6379 refused")


class DeadSession:
    def execute(self, *_: Any) -> None:
        raise RuntimeError("postgresql://app:hunter2@internal-host/notes is down")


@pytest.fixture
def break_dependencies() -> Iterator[None]:
    yield
    app.dependency_overrides.pop(get_redis, None)
    app.dependency_overrides.pop(get_session, None)


def test_live_and_ready_when_everything_works(client: TestClient) -> None:
    assert client.get("/health/live").json() == {"status": "ok"}
    ready = client.get("/health/ready")
    assert (ready.status_code, ready.json()) == (200, {"status": "ok"})


def test_ready_names_redis_when_redis_is_down(
    client: TestClient, break_dependencies: None
) -> None:
    app.dependency_overrides[get_redis] = DeadRedis
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "failing": ["redis"]}


def test_ready_names_the_database_when_it_is_down(
    client: TestClient, break_dependencies: None
) -> None:
    app.dependency_overrides[get_session] = DeadSession
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "failing": ["database"]}


def test_ready_never_shows_why(client: TestClient, break_dependencies: None) -> None:
    app.dependency_overrides[get_redis] = DeadRedis
    app.dependency_overrides[get_session] = DeadSession
    response = client.get("/health/ready")
    assert response.json()["failing"] == ["database", "redis"]
    assert "hunter2" not in response.text and "internal-host" not in response.text


def test_live_stays_up_when_dependencies_are_down(
    client: TestClient, break_dependencies: None
) -> None:
    app.dependency_overrides[get_redis] = DeadRedis
    app.dependency_overrides[get_session] = DeadSession
    assert client.get("/health/live").status_code == 200
