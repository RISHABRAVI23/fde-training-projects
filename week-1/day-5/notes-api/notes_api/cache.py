"""Cache-aside for single-note reads.

CachedNoteRepo wraps another NoteRepo and has the same methods, so the routes and
NoteService don't know there is a cache.

Only the NOTE is cached, never who may see it: NoteService asks share_role() (not cached)
on every request, so unsharing takes effect immediately.

If Redis fails, everything still works from the database, with a warning in the log.
"""

import builtins
import json
import logging
import time
import uuid
from collections.abc import Iterable
from dataclasses import asdict
from datetime import datetime

from redis import Redis, RedisError

from notes_api.store import Note, NoteRepo, Share, ShareRole

log = logging.getLogger("notes_api.cache")

NOTE_TTL_SECONDS = 60  # the longest a stale copy can survive if invalidation ever fails
# Stampede protection: one request rebuilds, the others wait for it.
LOCK_SECONDS = 5  # the lock disappears by itself if its holder crashes
WAIT_SECONDS = 0.02
WAIT_ATTEMPTS = 25  # 25 x 0.02 s = give up waiting after half a second


def note_key(note_id: uuid.UUID) -> str:
    return f"note:{note_id}"


def _encode(note: Note) -> str:
    # default=str turns the UUID and the two datetimes into text
    return json.dumps(asdict(note), default=str)


def _decode(text: str) -> Note:
    data = json.loads(text)
    return Note(
        id=uuid.UUID(data["id"]),
        author=data["author"],
        title=data["title"],
        body=data["body"],
        tags=tuple(data["tags"]),  # JSON has no tuples: it comes back as a list
        created_at=datetime.fromisoformat(data["created_at"]),
        updated_at=datetime.fromisoformat(data["updated_at"]),
        version=data["version"],
    )


class CachedNoteRepo:
    def __init__(self, inner: NoteRepo, redis: Redis) -> None:
        self._inner = inner
        self._redis = redis

    # ---------- the cached read ----------

    def get(self, note_id: uuid.UUID) -> Note | None:
        key = note_key(note_id)
        lock = f"lock:{key}"
        try:
            cached = self._redis.get(key)
            if cached is not None:
                return _decode(str(cached))
            # a miss: try to become the one request that rebuilds this entry
            if not self._redis.set(lock, "1", nx=True, ex=LOCK_SECONDS):
                waited = self._wait_for(key, lock)
                return waited if waited is not None else self._inner.get(note_id)
            # we have the lock, but someone may have filled the cache since our miss
            cached = self._redis.get(key)
            if cached is not None:
                self._delete(lock)
                return _decode(str(cached))
        except RedisError:
            log.warning("cache unavailable, reading from the database", exc_info=True)
            return self._inner.get(note_id)

        try:
            note = self._inner.get(note_id)
            if note is not None:  # "no such note" is not cached
                self._store(key, note)
            return note
        finally:
            self._delete(lock)

    def _wait_for(self, key: str, lock: str) -> Note | None:
        """Wait for the lock holder to fill the cache. None if it didn't."""
        for _ in range(WAIT_ATTEMPTS):
            time.sleep(WAIT_SECONDS)
            # Order matters: check the lock FIRST. The holder saves the note and only then
            # unlocks, so "unlocked, and still nothing cached" really means nothing is coming.
            # The other way round, it could save and unlock between our two checks.
            locked = self._redis.exists(lock)
            cached = self._redis.get(key)
            if cached is not None:
                return _decode(str(cached))
            if not locked:
                break  # the holder finished without caching anything
        return None

    def _store(self, key: str, note: Note) -> None:
        try:
            self._redis.set(key, _encode(note), ex=NOTE_TTL_SECONDS)
        except RedisError:
            log.warning("could not write to the cache", exc_info=True)

    def _delete(self, key: str) -> None:
        # Not raised: the database write has already happened, so failing the request
        # would tell the user it didn't. The TTL removes the stale copy.
        try:
            self._redis.delete(key)
        except RedisError:
            log.warning("could not delete %s from the cache", key, exc_info=True)

    # ---------- writes: pass through, then forget the cached copy ----------
    # try/finally: forget it even if the write raised. After a version conflict, for
    # example, our cached copy may be the outdated one.

    def update(
        self,
        note_id: uuid.UUID,
        *,
        expected_version: int,
        title: str | None = None,
        body: str | None = None,
        tags: Iterable[str] | None = None,
        actor_id: uuid.UUID | None = None,
    ) -> Note:
        try:
            return self._inner.update(
                note_id,
                expected_version=expected_version,
                title=title,
                body=body,
                tags=tags,
                actor_id=actor_id,
            )
        finally:
            self._delete(note_key(note_id))

    def delete(self, note_id: uuid.UUID, *, actor_id: uuid.UUID | None = None) -> bool:
        try:
            return self._inner.delete(note_id, actor_id=actor_id)
        finally:
            self._delete(note_key(note_id))

    def put_share(self, note_id: uuid.UUID, username: str, role: ShareRole) -> None:
        try:
            self._inner.put_share(note_id, username, role)
        finally:
            self._delete(note_key(note_id))

    def delete_share(self, note_id: uuid.UUID, username: str) -> bool:
        try:
            return self._inner.delete_share(note_id, username)
        finally:
            self._delete(note_key(note_id))

    # ---------- not cached ----------

    def create(
        self,
        *,
        author: str,
        title: str,
        body: str,
        tags: Iterable[str],
        actor_id: uuid.UUID | None = None,
    ) -> Note:
        return self._inner.create(
            author=author, title=title, body=body, tags=tags, actor_id=actor_id
        )

    def list(
        self,
        *,
        q: str | None = None,
        tags: Iterable[str] = (),
        author: str | None = None,
        visible_to: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[builtins.list[Note], int]:
        return self._inner.list(
            q=q,
            tags=tags,
            author=author,
            visible_to=visible_to,
            offset=offset,
            limit=limit,
        )

    def share_role(self, note_id: uuid.UUID, username: str) -> ShareRole | None:
        return self._inner.share_role(note_id, username)

    def list_shares(self, note_id: uuid.UUID) -> builtins.list[Share]:
        return self._inner.list_shares(note_id)
