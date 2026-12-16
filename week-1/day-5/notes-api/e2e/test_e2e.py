"""End to end through the proxy, against a RUNNING stack (compose.yaml). Not part of the unit tests.

    E2E_BASE_URL=http://localhost:8080 E2E_MAILPIT_URL=http://localhost:8025 python -m pytest e2e

register -> log in -> create -> share -> the email is in Mailpit -> export -> download.
Each run makes new users, so it can be run again against the same database.
"""

import io
import os
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator

import httpx
import pytest

BASE_URL = os.environ.get("E2E_BASE_URL", "http://localhost:8080")
MAILPIT_URL = os.environ.get("E2E_MAILPIT_URL", "http://localhost:8025")
PASSWORD = "Correct-horse-battery-9"
# the worker polls about once a second; far longer than that means it is not working
WAIT_SECONDS = 30


@pytest.fixture
def api() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=BASE_URL, timeout=10) as client:
        yield client


def wait_for[T](what: str, probe: Callable[[], T | None]) -> T:
    """Call `probe` until it returns something. Background work has no fixed finishing time."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        found = probe()
        if found is not None:
            return found
        time.sleep(0.5)
    raise AssertionError(f"gave up after {WAIT_SECONDS}s waiting for {what}")


def new_user(api: httpx.Client, name: str) -> tuple[str, str, dict[str, str]]:
    username = f"{name}{uuid.uuid4().hex[:8]}"
    email = f"{username}@example.com"
    account = {"email": email, "username": username, "password": PASSWORD}
    api.post("/auth/register", json=account).raise_for_status()
    login = api.post("/auth/login", json={"email": email, "password": PASSWORD})
    login.raise_for_status()
    return username, email, {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_from_registering_to_downloading_an_export(api: httpx.Client) -> None:
    _, _, owner = new_user(api, "owner")
    friend_name, friend_email, friend = new_user(api, "friend")

    note = api.post("/notes", json={"title": "Plan", "body": "ship it"}, headers=owner)
    assert note.status_code == 201, note.text
    note_id = note.json()["id"]

    trace = f"e2e-{uuid.uuid4().hex[:12]}"
    shared = api.put(
        f"/notes/{note_id}/shares/{friend_name}",
        json={"role": "viewer"},
        headers={**owner, "X-Request-ID": trace},
    )
    assert shared.status_code == 204, shared.text
    assert shared.headers["X-Request-ID"] == trace  # survived the proxy, both ways
    assert api.get(f"/notes/{note_id}", headers=friend).status_code == 200

    def email_to_friend() -> str | None:
        found = httpx.get(
            f"{MAILPIT_URL}/api/v1/search",
            params={"query": f"to:{friend_email}"},
            timeout=10,
        ).json()["messages"]
        return str(found[0]["Subject"]) if found else None

    assert wait_for("the share email", email_to_friend) == "A note was shared with you"

    asked = api.post("/exports", json={}, headers=owner)
    assert asked.status_code == 202, asked.text
    export_url = f"/exports/{asked.json()['id']}"

    def finished() -> str | None:
        status = str(api.get(export_url, headers=owner).json()["status"])
        return status if status in {"done", "failed"} else None

    assert wait_for("the export", finished) == "done"

    # someone else cannot fetch it, even knowing the address
    assert api.get(f"{export_url}/download", headers=friend).status_code == 404

    download = api.get(f"{export_url}/download", headers=owner)
    assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        [name] = archive.namelist()
        assert "ship it" in archive.read(name).decode()
