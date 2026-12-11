"""Rate limits for login and password-reset requests (threat model row 4). Standard library only.

AuthThrottle holds the rules; where the events are stored is a Limiter. The app uses the Redis
one (redis_throttle.py), shared by every server. The in-memory one here needs nothing else
running, so unit tests use it.
"""

import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from notes_api.store import Clock


class TooManyAttemptsError(Exception):
    def __init__(self, retry_after: timedelta) -> None:
        super().__init__(retry_after)
        self.retry_after = retry_after


class ThrottleUnavailableError(Exception):
    """The counts can't be read or written, so nothing can safely be allowed."""


@dataclass(frozen=True)
class Limit:
    count: int  # at most this many events...
    window: timedelta  # ...in any window this long (a SLIDING window, not fixed clock slots)


class Limiter(Protocol):
    def retry_after(self, key: str) -> timedelta | None: ...
    def record(self, key: str) -> None: ...
    def try_record(self, key: str) -> bool: ...
    def clear(self, key: str) -> None: ...


# (name, limit, clock) -> a limiter. The name keeps the three sets of counts apart.
LimiterFactory = Callable[[str, Limit, Clock], Limiter]


class SlidingWindowLimiter:
    """Remembers when each event happened, per key, and forgets events older than the window."""

    SWEEP_AT = 10_000  # keys; above this, drop keys whose events have all expired

    def __init__(self, limit: Limit, clock: Clock) -> None:
        self._limit = limit
        self._clock = clock
        self._events: dict[str, deque[datetime]] = {}
        self._lock = threading.Lock()  # routes run in a thread pool

    def retry_after(self, key: str) -> timedelta | None:
        """None if another event is allowed now; otherwise how long until one is."""
        with self._lock:
            now = self._clock()
            events = self._recent(key, now)
            if len(events) < self._limit.count:
                return None
            # the oldest event leaving the window frees one slot
            return events[0] + self._limit.window - now

    def record(self, key: str) -> None:
        with self._lock:
            self._add(key, self._clock())

    def try_record(self, key: str) -> bool:
        """Record an event if one is allowed now. Check and record under ONE lock, so two
        requests at the same moment can't both take the last slot."""
        with self._lock:
            now = self._clock()
            if len(self._recent(key, now)) >= self._limit.count:
                return False
            self._add(key, now)
            return True

    def clear(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    # ---------- helpers (call with the lock held) ----------

    def _recent(self, key: str, now: datetime) -> deque[datetime]:
        """The key's events inside the window. READ-ONLY for unknown keys: it never adds one,
        because check() runs on every login and must not fill memory by itself."""
        events = self._events.get(key)
        if events is None:
            return deque()
        while events and events[0] <= now - self._limit.window:
            events.popleft()
        if not events:
            del self._events[key]
        return events

    def _add(self, key: str, now: datetime) -> None:
        """The ONLY place events are stored, so every way of recording also sweeps."""
        self._recent(key, now)  # drop this key's expired events first
        self._events.setdefault(key, deque()).append(now)
        if len(self._events) > self.SWEEP_AT:
            self._sweep(now)

    def _sweep(self, now: datetime) -> None:
        """Without this, every email ever tried would stay in memory forever."""
        cutoff = now - self._limit.window
        for key in [k for k, ev in self._events.items() if not ev or ev[-1] <= cutoff]:
            del self._events[key]


def in_memory_limiter(name: str, limit: Limit, clock: Clock) -> Limiter:
    return SlidingWindowLimiter(limit, clock)


# Phase 4 decision b.
FAILED_LOGINS_PER_EMAIL = Limit(5, timedelta(minutes=15))
FAILED_LOGINS_PER_IP = Limit(20, timedelta(minutes=15))
RESET_REQUESTS_PER_EMAIL = Limit(3, timedelta(hours=1))


class AuthThrottle:
    """Counts FAILED logins per email and per IP address, and password-reset requests per email.

    The email is the one that was TYPED, whether or not an account has it: otherwise
    "throttled" vs "never throttled" would reveal which emails are registered (row 5).
    """

    def __init__(
        self,
        clock: Clock,
        per_email: Limit = FAILED_LOGINS_PER_EMAIL,
        per_ip: Limit = FAILED_LOGINS_PER_IP,
        resets_per_email: Limit = RESET_REQUESTS_PER_EMAIL,
        make_limiter: LimiterFactory = in_memory_limiter,
    ) -> None:
        self._by_email = make_limiter("login-email", per_email, clock)
        self._by_ip = make_limiter("login-ip", per_ip, clock)
        self._resets = make_limiter("reset-email", resets_per_email, clock)

    def check(self, email: str, ip: str) -> None:
        """Raise TooManyAttemptsError if either limit is used up. Call BEFORE checking the password.

        Not atomic with failed(): a burst of parallel guesses can overshoot the limit by a few,
        since each is checked before any of them is recorded. Accepted (phase 4 limitations)."""
        waits = [
            wait
            for wait in (self._by_email.retry_after(email), self._by_ip.retry_after(ip))
            if wait is not None
        ]
        if waits:
            raise TooManyAttemptsError(max(waits))

    def failed(self, email: str, ip: str) -> None:
        self._by_email.record(email)
        self._by_ip.record(ip)

    def succeeded(self, email: str) -> None:
        """The right password proves this email's earlier failures were (probably) typos.
        The IP's failures stay: one address may be trying many accounts."""
        self._by_email.clear(email)

    def allow_reset_request(self, email: str) -> bool:
        """True (and counted) if another reset email may be sent to this address now.
        Stops anyone from flooding a victim's inbox with reset emails."""
        return self._resets.try_record(email)
