"""The connection to Redis. Used for the cache and the rate limits (the next steps)."""

import os

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

# A request must not hang because Redis is slow or gone: give up quickly instead.
TIMEOUT_SECONDS = 0.5


def redis_url() -> str:
    """REDIS_URL from the environment. Missing → RuntimeError, the same rule as DATABASE_URL."""
    url = os.environ.get("REDIS_URL")
    if not url:
        raise RuntimeError("REDIS_URL is not set. Set it in the environment.")
    return url


def make_redis(url: str | None = None) -> Redis:
    """A client with its own connection pool. It connects on first use, not here.

    decode_responses=True: replies come back as str instead of bytes.
    """
    return Redis.from_url(
        url or redis_url(),
        decode_responses=True,
        socket_timeout=TIMEOUT_SECONDS,
        socket_connect_timeout=TIMEOUT_SECONDS,
        retry=Retry(NoBackoff(), 0),  # no retries: they would multiply the wait
    )
