"""The per-user rate limit: a token bucket kept in Redis, so every server shares the count."""

import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

from redis import Redis
from redis.exceptions import RedisError

log = logging.getLogger(__name__)

SCRIPT = Path(__file__).with_name("token_bucket.lua").read_text(encoding="utf-8")

DEFAULT_BURST = 60
DEFAULT_SECONDS_PER_TOKEN = 1.0


class RateLimiter:
    def __init__(
        self,
        redis: Redis,
        capacity: int = DEFAULT_BURST,
        seconds_per_token: float = DEFAULT_SECONDS_PER_TOKEN,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        if seconds_per_token <= 0:
            raise ValueError("seconds_per_token must be positive")
        self._script = redis.register_script(SCRIPT)
        self._capacity = capacity
        self._seconds_per_token = seconds_per_token
        self._clock = clock

    def seconds_to_wait(self, key: str) -> int:
        """Take one token. 0 means go ahead; anything else is how long to wait.

        Redis unreachable → 0: reading your notes matters more than the limit (fail open).
        """
        try:
            wait = self._script(
                keys=[f"rate:{key}"],
                args=[self._capacity, self._seconds_per_token, self._clock()],
            )
        except RedisError:
            log.warning("rate limit skipped: Redis is unavailable", exc_info=True)
            return 0
        return int(str(wait))


def rate_limiter_from_env(redis: Redis) -> RateLimiter:
    """RATE_LIMIT_BURST and RATE_LIMIT_SECONDS_PER_TOKEN override the defaults."""
    return RateLimiter(
        redis,
        capacity=int(os.environ.get("RATE_LIMIT_BURST", DEFAULT_BURST)),
        seconds_per_token=float(
            os.environ.get("RATE_LIMIT_SECONDS_PER_TOKEN", DEFAULT_SECONDS_PER_TOKEN)
        ),
    )
