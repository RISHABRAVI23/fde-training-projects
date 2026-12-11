"""The note cache: what it returns, when it forgets, and that it never leaks a note."""

import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from notes_api.cache import CachedNoteRepo, note_key
from notes_api.deps import get_note_store
from notes_api.redis_client import make_redis
from notes_api.store import Note, NoteStore, VersionConflictError
from notes_api.store_pg import PgNoteStore
from redis import Redis
from sqlalchemy.orm import Session

from tests.conftest import make_user


class CountingStore(NoteStore):
    """The in-memory store, counting how often a note is read from it."""

    def __init__(self, delay: float = 0) -> None:
        super().__init__()
        self.reads = 0
        self.delay = delay

    def get(self, note_id: uuid.UUID) -> Note | None:
        self.reads += 1
        time.sleep(self.delay)  # pretend the database is slow
        return super().get(note_id)


def a_note(store: NoteStore) -> Note:
    return store.create(author="asha", title="Secret", body="private", tags=["a", "b"])


# ---------- reading ----------


def test_second_read_comes_from_the_cache_and_is_identical(redis: Redis) -> None:
    store = CountingStore()
    repo = CachedNoteRepo(store, redis)
    note = a_note(store)

    first, second = repo.get(note.id), repo.get(note.id)

    assert first == second == note
    assert store.reads == 1
    assert 0 < redis.ttl(note_key(note.id)) <= 60


def test_a_missing_note_is_not_cached(redis: Redis) -> None:
    repo = CachedNoteRepo(CountingStore(), redis)
    note_id = uuid.uuid4()

    assert repo.get(note_id) is None
    assert redis.keys("*") == []  # no entry, and no lock left behind


def test_many_misses_at_once_read_the_database_only_once(redis: Redis) -> None:
    store = CountingStore(delay=0.1)
    repo = CachedNoteRepo(store, redis)
    note = a_note(store)

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: repo.get(note.id), range(20)))

    assert results == [note] * 20
    assert store.reads == 1


# ---------- every write forgets the cached copy ----------

WRITES: dict[str, Callable[[CachedNoteRepo, uuid.UUID], object]] = {
    "update": lambda r, i: r.update(i, expected_version=1, title="New"),
    "delete": lambda r, i: r.delete(i),
    "share": lambda r, i: r.put_share(i, "ben", "viewer"),
    "unshare": lambda r, i: r.delete_share(i, "ben"),
}


@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES.keys())
def test_write_removes_the_cached_note(
    redis: Redis, write: Callable[[CachedNoteRepo, uuid.UUID], object]
) -> None:
    store = CountingStore()
    repo = CachedNoteRepo(store, redis)
    note = a_note(store)
    repo.get(note.id)
    assert redis.exists(note_key(note.id))

    write(repo, note.id)

    assert not redis.exists(note_key(note.id))


def test_a_rejected_edit_also_removes_the_cached_note(redis: Redis) -> None:
    store = CountingStore()
    repo = CachedNoteRepo(store, redis)
    note = a_note(store)
    repo.get(note.id)

    with pytest.raises(VersionConflictError):
        repo.update(note.id, expected_version=99, title="New")

    assert not redis.exists(note_key(note.id))


# ---------- Redis is down ----------


def test_everything_still_works_when_redis_is_unreachable() -> None:
    nothing_listens_here = make_redis("redis://127.0.0.1:1/0")
    store = CountingStore()
    repo = CachedNoteRepo(store, nothing_listens_here)
    note = a_note(store)

    assert repo.get(note.id) == note
    assert repo.update(note.id, expected_version=1, title="New").title == "New"
    assert repo.delete(note.id) is True


# ---------- privacy, through the real API ----------


def test_a_cached_private_note_is_not_shown_to_someone_else(
    client: TestClient, redis: Redis
) -> None:
    asha, ben = make_user(client, "asha"), make_user(client, "ben")
    note_id = client.post("/notes", json={"title": "Secret"}, headers=asha).json()["id"]

    assert client.get(f"/notes/{note_id}", headers=asha).status_code == 200
    assert redis.exists(f"note:{note_id}")  # it really is cached now

    response = client.get(f"/notes/{note_id}", headers=ben)
    assert response.status_code == 404
    assert "Secret" not in response.text


def test_access_ends_immediately_when_a_share_is_removed(
    client: TestClient, redis: Redis
) -> None:
    asha, ben = make_user(client, "asha"), make_user(client, "ben")
    note_id = client.post("/notes", json={"title": "Secret"}, headers=asha).json()["id"]
    url = f"/notes/{note_id}"
    client.put(f"{url}/shares/ben", json={"role": "viewer"}, headers=asha)
    assert client.get(url, headers=ben).status_code == 200

    assert client.delete(f"{url}/shares/ben", headers=asha).status_code == 204
    client.get(url, headers=asha)  # Asha's read puts the note back in the cache
    assert redis.exists(f"note:{note_id}")

    assert client.get(url, headers=ben).status_code == 404


# ---------- the off switch ----------


@pytest.mark.parametrize(
    ("setting", "expected"), [("off", PgNoteStore), (None, CachedNoteRepo)]
)
def test_note_cache_off_skips_the_cache(
    monkeypatch: pytest.MonkeyPatch,
    redis: Redis,
    setting: str | None,
    expected: type,
) -> None:
    if setting is None:
        monkeypatch.delenv("NOTE_CACHE", raising=False)
    else:
        monkeypatch.setenv("NOTE_CACHE", setting)

    # Session() with no database is fine: building a store runs no queries
    assert type(get_note_store(Session(), redis)) is expected
