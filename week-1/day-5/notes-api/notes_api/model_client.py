"""Calling the model: a slow, metered, unreliable API somewhere else on the network.

ModelClient is the Protocol the rest of the app sees. StubModelClient talks to the stub server
(week-3/day-2/stub_model_server.py). In Week 4 a real provider becomes a second implementation.

Rules:
- Retry only while NOTHING has been received. After that a retry would repeat text on screen.
- Retry what may pass by itself (no connection, 429, 5xx). Never a 4xx: it would fail again.
- A read timeout is not retried: the model may already be working, and billing, for that call.
- Honour Retry-After. If it asks for longer than a person will wait, tell them instead.
- Leaving the `async for` early (Stop, a closed tab) closes the connection to the model.

No web framework or storage imports here.
"""

import asyncio
import logging
import random
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from typing import Literal, Protocol

import httpx
from pydantic import ValidationError

from notes_api import request_id
from notes_api.stream_contract import StreamEvent, stream_event_adapter

log = logging.getLogger("notes_api.model")

ErrorCode = Literal["rate_limited", "timeout", "upstream_error", "internal"]

ATTEMPTS = 3
MAX_WAIT_SECONDS = 10.0  # longest Retry-After we sit through on the user's behalf
MAX_CONCURRENT_CALLS = 20  # per process
TIMEOUT = httpx.Timeout(
    connect=3.0,
    write=5.0,
    pool=5.0,
    read=30.0,  # the longest SILENCE allowed, not the longest reply
)


class ModelError(Exception):
    """The call failed. `message` is safe to show to the user; the details are only logged."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after


class ModelClient(Protocol):
    def stream(self, message: str) -> AsyncGenerator[StreamEvent]:
        """The reply, event by event, ending with message_end or error. Raises ModelError.

        Use it inside contextlib.aclosing(), so that leaving early closes the call AT ONCE."""
        ...


class _TryAgain(Exception):
    """Failed before anything arrived, in a way that may pass."""

    def __init__(self, error: ModelError) -> None:
        self.error = error


def _backoff(attempt: int) -> float:
    """Up to 0.5 s, then 1 s, then 2 s... Random, so many clients do not retry in step."""
    return random.uniform(0, 0.5 * 2 ** (attempt - 1))


def _retry_after(response: httpx.Response) -> float | None:
    # The header may also hold a date. We then fall back to our own backoff.
    value = response.headers.get("retry-after", "")
    return float(value) if value.isdigit() else None


def _unavailable() -> ModelError:
    return ModelError(
        "upstream_error", "The assistant is not available right now.", retryable=True
    )


def _broken_reply() -> ModelError:
    return ModelError(
        "upstream_error", "The assistant's reply was interrupted.", retryable=True
    )


class StubModelClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        max_concurrent: int = MAX_CONCURRENT_CALLS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._http = http
        self._slots = asyncio.Semaphore(max_concurrent)
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._http.aclose()

    async def stream(self, message: str) -> AsyncGenerator[StreamEvent]:
        async with self._slots:
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    async with aclosing(self._one_call(message)) as events:
                        async for event in events:
                            yield event
                    return
                except _TryAgain as again:
                    error = again.error
                    wait = error.retry_after
                    if wait is None:
                        wait = _backoff(attempt)
                    if attempt == ATTEMPTS or wait > MAX_WAIT_SECONDS:
                        log.warning(
                            "giving up after attempt %d: %s", attempt, error.code
                        )
                        raise error from None
                    log.info(
                        "attempt %d failed (%s), next in %.1fs",
                        attempt,
                        error.code,
                        wait,
                    )
                    await self._sleep(wait)

    async def _one_call(self, message: str) -> AsyncGenerator[StreamEvent]:
        received = False
        try:
            async with self._http.stream(
                "POST",
                "/v1/chat",
                json={"message": message},
                headers={request_id.HEADER: request_id.current()},
            ) as response:
                _check_status(response)
                async with aclosing(_events(response)) as events:
                    async for event in events:
                        received = True
                        yield event
                        if event.type in {"message_end", "error"}:
                            return
        except httpx.ReadTimeout:
            raise ModelError(
                "timeout", "The assistant took too long to answer.", retryable=True
            ) from None
        except httpx.TransportError as error:  # could not connect, or the line dropped
            log.warning("connection to the model failed: %r", error)
            if received:
                raise _broken_reply() from None
            raise _TryAgain(_unavailable()) from None
        except ValidationError as error:
            # Which rule broke, never the content: the content is the user's conversation.
            log.error(
                "the model broke the stream contract: %s", error.errors()[0]["type"]
            )
            raise _broken_reply() from None

        log.warning("the model closed the stream without an ending")
        raise _broken_reply()


def _check_status(response: httpx.Response) -> None:
    status = response.status_code
    if status == 200:
        return
    if status == 429:
        raise _TryAgain(
            ModelError(
                "rate_limited",
                "The assistant is busy.",
                retryable=True,
                retry_after=_retry_after(response),
            )
        )
    if status >= 500:
        raise _TryAgain(_unavailable())
    log.error("the model refused our request: HTTP %d", status)
    raise ModelError("internal", "The assistant could not be asked.", retryable=False)


async def _events(response: httpx.Response) -> AsyncGenerator[StreamEvent]:
    """Server-Sent Events to checked contract events. aiter_lines handles split chunks."""
    data: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif line == "" and data:
            yield stream_event_adapter.validate_json("\n".join(data))
            data = []
