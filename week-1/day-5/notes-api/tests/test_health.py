"""Health endpoints: live never depends on anything; ready says which dependency is down, not why."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from notes_api.deps import get_redis, get_session
from notes_api.main import app
from sqlalchemy.exc import OperationalError

from tests.conftest import make_user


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


def test_a_database_outage_is_503_with_retry_after_not_500(
    client: TestClient, break_dependencies: None, caplog: pytest.LogCaptureFixture
) -> None:
    headers = make_user(client)

    def down() -> None:
        raise OperationalError(
            "SELECT 1", {}, Exception("hunter2@internal-host refused")
        )

    app.dependency_overrides[get_session] = down
    response = client.get("/notes", headers=headers)
    assert response.status_code == 503, response.text
    assert response.headers["Retry-After"] == "5"
    assert response.json()["error"]["code"] == "temporarily_unavailable"
    assert "hunter2" not in response.text
    assert "database unavailable" in caplog.text  # handled, but not silently


def test_the_proxy_health_checks_liveness_not_readiness() -> None:
    # /health/ready fails when only Redis is down; used by the proxy, that takes the whole API offline
    caddyfile = Path(__file__).parent.parent / "deploy" / "Caddyfile"
    assert "health_uri /health/live" in caddyfile.read_text(encoding="utf-8")
