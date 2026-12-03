"""Shared fixtures. Needs the compose database:  docker compose up -d db

Every test gets an EMPTY shortener_test database (all tables truncated first),
so no state leaks between tests.
"""

import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from shortener.db import make_engine, make_session_factory
from shortener.deps import SessionFactory, get_session_factory
from shortener.main import app

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://app:app_dev_password@127.0.0.1:15433/shortener_test",
)


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    """One engine (and connection pool) for the whole test run, pointed at shortener_test."""
    eng = make_engine(TEST_DATABASE_URL)
    yield eng
    eng.dispose()


@pytest.fixture
def factory(engine: Engine) -> SessionFactory:
    with engine.begin() as conn:
        conn.execute(
            text("TRUNCATE clicks, links, sessions, users RESTART IDENTITY CASCADE")
        )
    return make_session_factory(engine)


@pytest.fixture
def client(factory: SessionFactory) -> Iterator[TestClient]:
    """The real app, talking to an EMPTY shortener_test database."""
    app.dependency_overrides[get_session_factory] = lambda: factory
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()  # undo the swap, even if the test failed


def sign_up(
    client: TestClient,
    email: str = "rishab@example.com",
    password: str = "sunshine123",
    name: str = "Rishab",
) -> dict[str, object]:
    response = client.post(
        "/users", json={"name": name, "email": email, "password": password}
    )
    assert response.status_code == 201, response.text
    body: dict[str, object] = response.json()
    return body


def log_in(
    client: TestClient, email: str = "rishab@example.com", password: str = "sunshine123"
) -> dict[str, str]:
    """Return the headers that authenticate as this user."""
    response = client.post("/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def new_user(client: TestClient, email: str = "rishab@example.com") -> dict[str, str]:
    """Sign up and log in; return the auth headers."""
    sign_up(client, email=email)
    return log_in(client, email=email)
