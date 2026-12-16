"""Fill a RUNNING app with test users and notes.

Run from the notes-api folder:  python loadtest/seed.py

Safe to run twice: a user who already has enough notes gets no more.
"""

import os
import random

import httpx
from common import (
    NOTES_PER_USER,
    PASSWORD,
    USER_COUNT,
    WORDS,
    email_for,
    username_for,
)

# 8000 is reserved by Windows here; for the containers, set LOAD_BASE_URL to the proxy
BASE_URL = os.environ.get("LOAD_BASE_URL", "http://127.0.0.1:9000")


def seed_user(client: httpx.Client, number: int) -> int:
    """Create one user and top their notes up to NOTES_PER_USER. Returns how many were added."""
    response = client.post(
        "/auth/register",
        json={
            "email": email_for(number),
            "username": username_for(number),
            "password": PASSWORD,
        },
    )
    # 409 = the username exists already, from an earlier run
    if response.status_code != 409:
        response.raise_for_status()

    response = client.post(
        "/auth/login", json={"email": email_for(number), "password": PASSWORD}
    )
    response.raise_for_status()
    headers = {"Authorization": f"Bearer {response.json()['access_token']}"}

    response = client.get(
        "/notes", params={"author": username_for(number)}, headers=headers
    )
    response.raise_for_status()
    missing = max(0, NOTES_PER_USER - response.json()["total"])

    for _ in range(missing):
        words = random.sample(WORDS, 3)
        response = client.post(
            "/notes",
            json={
                "title": f"Notes about {words[0]}",
                "body": f"Remember the {words[1]} and the {words[2]}. " * 4,
                "tags": [words[0]],
            },
            headers=headers,
        )
        response.raise_for_status()
    return missing


def main() -> None:
    with httpx.Client(base_url=BASE_URL, timeout=30) as client:
        for number in range(USER_COUNT):
            added = seed_user(client, number)
            print(f"{username_for(number)}: added {added} notes")


if __name__ == "__main__":
    main()
