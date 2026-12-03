"""N+1 guard: listing notes must use a FIXED number of SQL queries, however many notes there are.

How it counts: SQLAlchemy fires a "before_cursor_execute" event for every statement it sends,
so a listener can record them (the same statements SQL_ECHO=1 prints).

History: before eager loading was added to PgNoteStore.list, this test measured
14 queries for 5 notes and 45 for 20 notes (one tag_links query per note, plus extra
queries for each author and each tag the first time they were touched).
"""

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi.testclient import TestClient
from sqlalchemy import Engine, event


@contextmanager
def recorded_queries(engine: Engine) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany) -> None:  # type: ignore[no-untyped-def]
        statements.append(" ".join(statement.split()))  # one line per statement

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


def add_notes(client: TestClient, username: str, count: int) -> None:
    user_id = client.post("/users", json={"username": username}).json()["id"]
    for i in range(count):
        response = client.post(
            "/notes",
            json={"title": f"{username} {i}", "tags": [f"{username}{i}", "shared"]},
            headers={"X-User-Id": user_id},
        )
        assert response.status_code == 201


def queries_for_listing(client: TestClient, engine: Engine) -> list[str]:
    with recorded_queries(engine) as statements:
        response = client.get("/notes", params={"limit": 100})
    assert response.status_code == 200
    return statements


def describe(statements: list[str]) -> str:
    repeated = [f"{n}x  {s[:110]}" for s, n in Counter(statements).items() if n > 1]
    return "repeated statements:\n" + "\n".join(repeated)


def test_listing_notes_uses_a_fixed_number_of_queries(
    client: TestClient, engine: Engine
) -> None:
    add_notes(client, "rishab", 5)
    few = queries_for_listing(client, engine)

    add_notes(client, "priya", 15)  # 20 notes, 2 authors, 22 distinct tags
    many = queries_for_listing(client, engine)

    print(f"\nqueries to list 5 notes: {len(few)}, to list 20 notes: {len(many)}")
    assert len(many) == len(few), (
        f"N+1: {len(few)} queries for 5 notes, {len(many)} for 20\n{describe(many)}"
    )
    assert len(many) <= 4
