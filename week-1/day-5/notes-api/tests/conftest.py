"""Shared fixtures: every test gets an EMPTY notes_test database (tables truncated first), so no state leaks between tests."""

from collections.abc import Iterator
from typing import Annotated

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from notes_api.cache import CachedNoteRepo
from notes_api.db import make_engine, make_session_factory
from notes_api.deps import (
    get_auth_throttle,
    get_clock,
    get_mailer,
    get_note_store,
    get_rate_limiter,
    get_session,
    get_token_codec,
    get_user_store,
)
from notes_api.main import app
from notes_api.rate_limit import RateLimiter
from notes_api.redis_client import make_redis
from notes_api.redis_throttle import redis_auth_throttle
from notes_api.security import TokenCodec
from notes_api.store import NoteRepo, UserRepo
from notes_api.store_pg import PgNoteStore, PgUserStore
from redis import Redis
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tests.helpers import (
    TEST_DATABASE_URL,
    TEST_JWT_SECRET,
    TEST_PASSWORD,
    TEST_REDIS_URL,
    MovableClock,
    RecordingMailer,
    ticking_clock,
)


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    """One engine (and connection pool) for the whole test run, pointed at notes_test."""
    eng = make_engine(TEST_DATABASE_URL)
    yield eng
    eng.dispose()


def empty_database(eng: Engine) -> None:
    with eng.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE social_identities, password_reset_tokens, refresh_tokens, note_shares,"
                " note_tags, notes, tags, users, audit_log"  # audit_log: every partition too
                " RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    """A session on an EMPTY notes_test database (tables truncated before each test)."""
    empty_database(engine)
    with make_session_factory(engine)() as s:
        yield s


@pytest.fixture
def redis() -> Iterator[Redis]:
    """The test Redis database, emptied before each test."""
    client = make_redis(TEST_REDIS_URL)
    client.flushdb()  # only database 15, not the app's data
    yield client
    client.close()


@pytest.fixture
def clock() -> MovableClock:
    """The refresh-token clock. Request this fixture to move time forward in a test."""
    return MovableClock()


@pytest.fixture
def mailbox() -> RecordingMailer:
    """Every "email" the app sends during the test. Request this fixture to read them."""
    return RecordingMailer()


@pytest.fixture
def client(
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    clock: MovableClock,
    mailbox: RecordingMailer,
    redis: Redis,
) -> Iterator[TestClient]:
    """The real app, talking to an EMPTY notes_test database through the Postgres stores."""
    # The app checks JWT_SECRET at startup; monkeypatch undoes this after the test.
    monkeypatch.setenv("JWT_SECRET", TEST_JWT_SECRET)
    # also checked at startup; the stores below use the test engine whatever it says
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("REDIS_URL", TEST_REDIS_URL)
    empty_database(engine)
    factory = make_session_factory(engine)
    # ticking clocks: every write is 1 s later, so a changed updated_at is visible
    user_clock, note_clock = ticking_clock(), ticking_clock()

    def test_session() -> Iterator[Session]:
        with factory() as s:
            yield s

    def test_user_store(session: Annotated[Session, Depends(get_session)]) -> UserRepo:
        return PgUserStore(session, clock=user_clock)

    def test_note_store(session: Annotated[Session, Depends(get_session)]) -> NoteRepo:
        return CachedNoteRepo(PgNoteStore(session, clock=note_clock), redis)

    app.dependency_overrides[get_session] = test_session
    app.dependency_overrides[get_user_store] = test_user_store
    app.dependency_overrides[get_note_store] = test_note_store
    app.dependency_overrides[get_token_codec] = lambda: TokenCodec(TEST_JWT_SECRET)
    app.dependency_overrides[get_clock] = lambda: clock
    # the Redis throttle (its database is emptied per test), on the movable clock
    throttle = redis_auth_throttle(redis, clock)
    app.dependency_overrides[get_auth_throttle] = lambda: throttle
    app.dependency_overrides[get_mailer] = lambda: mailbox
    # a limit no ordinary test can reach; test_rate_limit.py swaps in a small one
    limiter = RateLimiter(redis, capacity=10_000)
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()  # undo the swap, even if the test failed


def make_user(client: TestClient, username: str = "rishab") -> dict[str, str]:
    """Register and log in a user; return the headers that identify them."""
    email = f"{username}@example.com"
    response = client.post(
        "/auth/register",
        json={"email": email, "username": username, "password": TEST_PASSWORD},
    )
    assert response.status_code == 202, response.text
    response = client.post(
        "/auth/login", json={"email": email, "password": TEST_PASSWORD}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}
