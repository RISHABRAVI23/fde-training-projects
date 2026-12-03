from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from shortener.db import make_engine, make_session_factory
from shortener.deps import get_session_factory
from shortener.main import app


def test_health_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.fixture
def client_without_database() -> Iterator[TestClient]:
    # Port 1 on this PC: nothing listens there, so every connection attempt is refused.
    dead = make_engine("postgresql+psycopg://app:x@127.0.0.1:1/none?connect_timeout=2")
    app.dependency_overrides[get_session_factory] = lambda: make_session_factory(dead)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    dead.dispose()


def test_health_is_503_when_the_database_is_unreachable(
    client_without_database: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    response = client_without_database.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "database unreachable"}
    assert "database unreachable" in caplog.text
