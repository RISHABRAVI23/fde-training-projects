"""Token bucket rate limiter in pure Python, with an injectable clock."""

import time
from collections.abc import Callable


class TokenBucket:
    """Holds up to `capacity` tokens and refills 1 every `seconds_per_token`."""

    def __init__(
        self,
        capacity: int,
        seconds_per_token: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # TODO: store the settings (capacity, seconds_per_token, clock)
        if capacity <= 0 or seconds_per_token <= 0:
            raise ValueError("capacity or seconds_per_token cannot be negative")
        self.capacity = capacity
        self.seconds_per_token = seconds_per_token
        self.clock = clock
        # TODO: store the two values that change over time
        self.available_tokens = capacity
        self.last_check = clock()

    def allow(self) -> bool:
        """Return True if the request is allowed, False if not."""
        # TODO 1: how much time has passed since the last check?
        now = self.clock()
        time_passed = now - self.last_check

        # TODO 2: add the tokens earned in that time (what is the maximum?)
        tokens_to_be_added = time_passed / self.seconds_per_token
        self.available_tokens = min(
            self.capacity, tokens_to_be_added + self.available_tokens
        )

        # TODO 3: remember when you checked
        self.last_check = now

        # TODO 4: if there is a token, take it and allow; otherwise refuse
        if self.available_tokens >= 1:
            self.available_tokens -= 1
            return True

        return False
