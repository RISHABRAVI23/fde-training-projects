"""Shared fixtures: every API test gets a client talking to FRESH, EMPTY stores (no state leaks between tests)."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from notes_api.deps import get_note_store, get_user_store
from notes_api.main import app
from notes_api.store import NoteStore, UserStore

from tests.helpers import ticking_clock


@pytest.fixture
def client() -> Iterator[TestClient]:
    users = UserStore(clock=ticking_clock())
    # ticking clock: every write is 1 s later, so a changed updated_at is visible
    notes = NoteStore(clock=ticking_clock())
    app.dependency_overrides[get_user_store] = lambda: users
    app.dependency_overrides[get_note_store] = lambda: notes
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()  # undo the swap, even if the test failed


def make_user(client: TestClient, username: str = "rishab") -> dict[str, str]:
    """Create a user; return the headers that identify them."""
    response = client.post("/users", json={"username": username})
    assert response.status_code == 201, response.text
    return {"X-User-Id": response.json()["id"]}
