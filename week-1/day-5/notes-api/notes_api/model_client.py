"""Calling the model: a slow, metered, unreliable API somewhere else on the network.

ModelClient is the Protocol the rest of the app sees. StubModelClient talks to the stub server
(week-3/day-2/stub_model_server.py); claude_client.py talks to Claude. Both use the functions at
the bottom of this file, so the rules below hold for every provider.

Rules:
- Retry only while NOTHING has been received. After that a retry would repeat text on screen.
- Retry what may pass by itself (no connection, 429, 5xx). Never a 4xx: it would fail again.
- A read timeout is not retried: the model may already be working, and billing, for that call.
- Honour Retry-After. If it asks for longer than a person will wait, tell them instead.
- Leaving the `async for` early (Stop, a closed tab) closes the connection to the model.

No web framework or storage imports here.
"""

import asyncio
import codecs
import json
import logging
import random
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import aclosing
from typing import Any, Literal, Protocol

import httpx
from pydantic import ValidationError

from notes_api import request_id
from notes_api.stream_contract import StreamEvent, stream_event_adapter

log = logging.getLogger("notes_api.model")

ErrorCode = Literal["rate_limited", "timeout", "upstream_error", "internal"]

ATTEMPTS = 3
MAX_WAIT_SECONDS = 10.0  # longest Retry-After we sit through on the user's behalf
MAX_CONCURRENT_CALLS = 20  # per process
Sleep = Callable[[float], Awaitable[None]]
ReadEvents = Callable[[httpx.Response], AsyncGenerator[StreamEvent]]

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


class StubModelClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        max_concurrent: int = MAX_CONCURRENT_CALLS,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._http = http
        self._slots = asyncio.Semaphore(max_concurrent)
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._http.aclose()

    async def stream(self, message: str) -> AsyncGenerator[StreamEvent]:
        def attempt() -> AsyncGenerator[StreamEvent]:
            return one_attempt(
                self._http,
                "/v1/chat",
                body={"message": message},
                headers={request_id.HEADER: request_id.current()},
                read_events=_stub_events,
            )

        async with self._slots, aclosing(with_retries(attempt, self._sleep)) as events:
            async for event in events:
                yield event


async def _stub_events(response: httpx.Response) -> AsyncGenerator[StreamEvent]:
    """The stub already speaks our contract, so its events only need checking."""
    async with aclosing(sse_data(response)) as items:
        async for data in items:
            yield stream_event_adapter.validate_json(data)


# ---------- shared by every provider ----------


class TryAgain(Exception):
    """Failed before anything arrived, in a way that may pass."""

    def __init__(self, error: ModelError) -> None:
        self.error = error


def unavailable() -> ModelError:
    return ModelError(
        "upstream_error", "The assistant is not available right now.", retryable=True
    )


def broken_reply() -> ModelError:
    return ModelError(
        "upstream_error", "The assistant's reply was interrupted.", retryable=True
    )


async def with_retries(
    attempt: Callable[[], AsyncGenerator[StreamEvent]], sleep: Sleep
) -> AsyncGenerator[StreamEvent]:
    for number in range(1, ATTEMPTS + 1):
        try:
            async with aclosing(attempt()) as events:
                async for event in events:
                    yield event
            return
        except TryAgain as again:
            error = again.error
            wait = error.retry_after
            if wait is None:
                wait = _backoff(number)
            if number == ATTEMPTS or wait > MAX_WAIT_SECONDS:
                log.warning("giving up after attempt %d: %s", number, error.code)
                raise error from None
            log.info("attempt %d failed (%s), next in %.1fs", number, error.code, wait)
            await sleep(wait)


async def one_attempt(
    http: httpx.AsyncClient,
    path: str,
    *,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    read_events: ReadEvents,
    on_response: Callable[[httpx.Response], None] = lambda _response: None,
) -> AsyncGenerator[StreamEvent]:
    """One request. Raises TryAgain if it may be repeated, ModelError if it may not."""
    received = False
    try:
        async with http.stream("POST", path, json=body, headers=headers) as response:
            on_response(
                response
            )  # before the check: a refused call has a request id too
            await _check_status(response)
            async with aclosing(read_events(response)) as events:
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
        # The type only: some of these messages quote the headers, and one holds the API key.
        log.warning("connection to the model failed: %s", type(error).__name__)
        if received:
            raise broken_reply() from None
        raise TryAgain(unavailable()) from None
    except ValidationError as error:
        # Which rule broke, never the content: the content is the user's conversation.
        log.error("the model sent an invalid event: %s", error.errors()[0]["type"])
        raise broken_reply() from None

    log.warning("the model closed the stream without an ending")
    raise broken_reply()


async def sse_data(response: httpx.Response) -> AsyncGenerator[str]:
    """The data of each Server-Sent Event. Chunks may be cut anywhere, even inside a character.

    Not response.aiter_lines(): it also splits at characters such as U+2028, which are allowed
    inside JSON text, and would cut an event in half.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    buffer = ""
    data: list[str] = []
    async for chunk in response.aiter_bytes():
        *lines, buffer = (buffer + decoder.decode(chunk)).split("\n")
        for raw_line in lines:
            line = raw_line.removesuffix("\r")
            if line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
            elif line == "" and data:
                yield "\n".join(data)
                data = []


def _backoff(attempt: int) -> float:
    """Up to 0.5 s, then 1 s, then 2 s... Random, so many clients do not retry in step."""
    return random.uniform(0, 0.5 * 2 ** (attempt - 1))


def _retry_after(response: httpx.Response, error: dict[str, Any]) -> float | None:
    # The header may also hold a date. We then fall back to our own backoff.
    value = response.headers.get("retry-after", "")
    if value.isdigit():
        return float(value)
    for detail in _details(error):  # Google's way: {"retryDelay": "34.5s"}
        delay = re.fullmatch(r"(\d{1,9}(?:\.\d+)?)s", str(detail.get("retryDelay")))
        if delay:
            return float(delay[1])
    return None


async def _check_status(response: httpx.Response) -> None:
    status = response.status_code
    if status == 200:
        return
    error = _error_in(await response.aread())
    if status == 429:
        raise TryAgain(
            ModelError(
                "rate_limited",
                "The assistant is busy.",
                retryable=True,
                retry_after=_retry_after(response, error),
            )
        )
    if status >= 500:
        raise TryAgain(unavailable())
    log.error("the model refused our request: HTTP %d %s", status, _error_kind(error))
    raise ModelError("internal", "The assistant could not be asked.", retryable=False)


def _error_in(body: bytes) -> dict[str, Any]:
    """The provider's error, or {} when the body holds something else, such as a proxy's page."""
    try:
        error = json.loads(body)["error"]
    except (ValueError, KeyError, TypeError):
        return {}
    return error if isinstance(error, dict) else {}


def _details(error: dict[str, Any]) -> list[dict[str, Any]]:
    details = error.get("details")
    if not isinstance(details, list):
        return []
    return [detail for detail in details if isinstance(detail, dict)]


def _error_kind(error: dict[str, Any]) -> str:
    """Such as "authentication_error" (Claude) or "INVALID_ARGUMENT API_KEY_INVALID" (Gemini).
    Never the message beside it: that may quote the request."""
    found = [error.get("type"), error.get("status")]
    found += [detail.get("reason") for detail in _details(error)]
    kinds = [str(kind) for kind in found if kind is not None]
    if not kinds:
        return "(no error type)"
    if not all(re.fullmatch(r"[A-Za-z_]{1,60}", kind) for kind in kinds):
        return "(odd error type)"
    return " ".join(kinds)
