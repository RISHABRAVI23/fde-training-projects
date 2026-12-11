"""The login and password-reset limits, kept in Redis so every server shares the counts.

One sorted set per email or IP. Each member is one event; its score is when it happened, in
microseconds. "How many in the last 15 minutes" = remove older scores, count what is left.

Redis unreachable → ThrottleUnavailableError, and the caller refuses the request: without the
counts, an attacker could guess passwords without limit (fail closed).
"""

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, cast

from redis import Redis
from redis.exceptions import RedisError

from notes_api.store import Clock
from notes_api.throttle import AuthThrottle, Limit, ThrottleUnavailableError

log = logging.getLogger(__name__)

# Count and add as one step, so two requests can't both take the last slot.
TRY_RECORD = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then
    return 0
end
redis.call('ZADD', KEYS[1], ARGV[3], ARGV[4])
redis.call('PEXPIRE', KEYS[1], ARGV[5])
return 1
"""


def _microseconds(moment: datetime) -> int:
    return round(moment.timestamp() * 1_000_000)


@contextmanager
def _fail_closed() -> Iterator[None]:
    try:
        yield
    except RedisError as e:
        log.exception("refusing the request: Redis is unavailable")
        raise ThrottleUnavailableError from e


class RedisSlidingWindowLimiter:
    """The same methods as SlidingWindowLimiter, with the events in Redis."""

    def __init__(self, redis: Redis, name: str, limit: Limit, clock: Clock) -> None:
        self._redis = redis
        self._prefix = f"throttle:{name}:"
        self._limit = limit
        self._clock = clock
        self._window = limit.window // timedelta(microseconds=1)
        self._try_record = redis.register_script(TRY_RECORD)

    def retry_after(self, key: str) -> timedelta | None:
        name = self._prefix + key
        now = _microseconds(self._clock())
        with _fail_closed():
            self._redis.zremrangebyscore(name, "-inf", now - self._window)
            if self._redis.zcard(name) < self._limit.count:
                return None
            oldest = cast(
                "list[tuple[Any, float]]",
                self._redis.zrange(name, 0, 0, withscores=True),
            )
        if not oldest:  # cleared between the two commands
            return None
        return timedelta(microseconds=int(oldest[0][1]) + self._window - now)

    def record(self, key: str) -> None:
        name = self._prefix + key
        now = _microseconds(self._clock())
        with _fail_closed():
            # a pipeline sends these together and Redis runs them as one transaction
            pipe = self._redis.pipeline()
            pipe.zremrangebyscore(name, "-inf", now - self._window)
            # the member must be unique, or two events at the same moment count once
            pipe.zadd(name, {uuid.uuid4().hex: now})
            pipe.pexpire(name, self._limit.window)  # idle keys delete themselves
            pipe.execute()

    def try_record(self, key: str) -> bool:
        now = _microseconds(self._clock())
        with _fail_closed():
            added = self._try_record(
                keys=[self._prefix + key],
                args=[
                    now - self._window,
                    self._limit.count,
                    now,
                    uuid.uuid4().hex,
                    self._window // 1000,  # PEXPIRE takes milliseconds
                ],
            )
        return bool(added == 1)

    def clear(self, key: str) -> None:
        with _fail_closed():
            self._redis.delete(self._prefix + key)


def redis_auth_throttle(redis: Redis, clock: Clock) -> AuthThrottle:
    def limiter(name: str, limit: Limit, clock: Clock) -> RedisSlidingWindowLimiter:
        return RedisSlidingWindowLimiter(redis, name, limit, clock)

    return AuthThrottle(clock, make_limiter=limiter)
