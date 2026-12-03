from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tickets_api.main import app


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """A fresh, empty database file for every test."""
    monkeypatch.setenv("TICKETS_DB", str(tmp_path / "test.db"))
    with TestClient(app) as c:  # `with` runs the lifespan, which creates the tables
        yield c
