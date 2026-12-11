"""The load test: simulated users reading, searching and editing their notes.

Run from the notes-api folder, with the app running and seeded:
    locust -f loadtest/locustfile.py --host http://127.0.0.1:9000 --headless -u 20 -r 5 -t 2m
"""

import random

from common import PASSWORD, USER_COUNT, WORDS, email_for
from locust import HttpUser, between, task

HOT_NOTES = 5  # real traffic is uneven: a few notes get most of the reads


class NotesUser(HttpUser):
    wait_time = between(0.1, 0.5)  # seconds a user "thinks" between requests

    def on_start(self) -> None:
        """Runs once per simulated user: log in and find some of their notes."""
        number = random.randrange(USER_COUNT)
        response = self.client.post(
            "/auth/login", json={"email": email_for(number), "password": PASSWORD}
        )
        response.raise_for_status()
        self.client.headers["Authorization"] = (
            f"Bearer {response.json()['access_token']}"
        )

        response = self.client.get("/notes?limit=100", name="/notes (setup)")
        response.raise_for_status()
        self.note_ids = [note["id"] for note in response.json()["items"]]
        if not self.note_ids:
            raise RuntimeError("No notes found: run loadtest/seed.py first.")

    def pick_note(self) -> str:
        """80% of the time one of the hot notes, otherwise any note."""
        if random.random() < 0.8:
            return random.choice(self.note_ids[:HOT_NOTES])
        return random.choice(self.note_ids)

    # The number in @task is a weight: reading happens 10 times as often as editing.
    # name= groups all note ids into one line of the report.

    @task(10)
    def read_note(self) -> None:
        self.client.get(f"/notes/{self.pick_note()}", name="/notes/{id}")

    @task(3)
    def search(self) -> None:
        self.client.get(f"/notes?q={random.choice(WORDS)}", name="/notes?q=")

    @task(2)
    def list_notes(self) -> None:
        self.client.get("/notes", name="/notes")

    @task(1)
    def edit_note(self) -> None:
        url = f"/notes/{self.pick_note()}"
        current = self.client.get(url, name="/notes/{id}")
        if current.status_code != 200:
            return  # already counted as a failure in the report
        with self.client.patch(
            url,
            json={"body": f"Edited: {random.choice(WORDS)}"},
            headers={"If-Match": current.headers["ETag"]},
            name="/notes/{id} (edit)",
            catch_response=True,
        ) as response:
            # 412 means another simulated user edited it first: the app working correctly
            if response.status_code == 412:
                response.success()
