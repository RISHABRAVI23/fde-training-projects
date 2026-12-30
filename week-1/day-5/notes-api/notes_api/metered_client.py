"""What every paid provider shares: a limit on calls at once, retries, and one record per call.

claude_client.py and gemini_client.py add what differs: the request, and a mapper that turns the
provider's events into our stream contract.

No web framework or storage imports here.
"""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any, Literal, NamedTuple, Protocol

import httpx

from notes_api.model_client import (
    MAX_CONCURRENT_CALLS,
    TIMEOUT,
    Sleep,
    one_attempt,
    sse_data,
    with_retries,
)
from notes_api.model_settings import PaidSettings, TokenCounts
from notes_api.prompts import Prompt
from notes_api.stream_contract import StreamEvent

log = logging.getLogger("notes_api.model")

StopReason = Literal["end_turn", "max_tokens", "refusal", "other"]  # as in MessageEnd


class Call(NamedTuple):
    path: str
    headers: dict[
        str, str
    ]  # the key goes here, never in the path: httpx logs addresses
    body: dict[str, Any]


class Mapper(Protocol):
    """Reads one reply. A new one is made for every attempt."""

    tokens: TokenCounts
    started: bool  # the counts mean something
    final: bool  # the counts are complete
    reply_id: str  # the provider's name for this reply

    def map(self, data: str) -> list[StreamEvent]:
        """One event of the provider, as none, one or more of ours."""
        ...

    def at_the_end(self) -> list[StreamEvent]:
        """Called when the provider has closed the stream."""
        ...


class MeteredModelClient:
    def __init__(
        self,
        base_url: str,
        settings: PaidSettings,
        prompt: Prompt,
        *,
        transport: httpx.AsyncBaseTransport | None = None,  # tests pass a fake one
        max_concurrent: int = MAX_CONCURRENT_CALLS,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._prompt = prompt
        self._http = httpx.AsyncClient(
            base_url=base_url, timeout=TIMEOUT, transport=transport
        )
        self._slots = asyncio.Semaphore(max_concurrent)
        self._sleep = sleep

    def _call(self, message: str) -> Call:
        raise NotImplementedError

    def _new_mapper(self) -> Mapper:
        raise NotImplementedError

    async def aclose(self) -> None:
        await self._http.aclose()

    async def stream(self, message: str) -> AsyncGenerator[StreamEvent]:
        def attempt() -> AsyncGenerator[StreamEvent]:
            return self._one_attempt(message)

        async with self._slots, aclosing(with_retries(attempt, self._sleep)) as events:
            async for event in events:
                yield event

    async def _one_attempt(self, message: str) -> AsyncGenerator[StreamEvent]:
        call = self._call(message)
        mapper = self._new_mapper()
        started = time.perf_counter()
        first_text: float | None = None
        request_id = ""
        outcome = "failed"

        async def read_events(response: httpx.Response) -> AsyncGenerator[StreamEvent]:
            async with aclosing(sse_data(response)) as items:
                async for data in items:
                    for ours in mapper.map(data):
                        yield ours
            for ours in mapper.at_the_end():
                yield ours

        def remember_id(response: httpx.Response) -> None:
            nonlocal request_id
            request_id = response.headers.get("request-id", "")

        try:
            async with aclosing(
                one_attempt(
                    self._http,
                    call.path,
                    body=call.body,
                    headers=call.headers,
                    read_events=read_events,
                    on_response=remember_id,
                )
            ) as events:
                async for event in events:
                    if event.type == "text_delta" and first_text is None:
                        first_text = time.perf_counter() - started
                    # Set before the yield: the reader may stop right after an ending.
                    if event.type == "message_end":
                        outcome = event.stop_reason
                    elif event.type == "error":
                        outcome = event.code
                    yield event
        except (asyncio.CancelledError, GeneratorExit):
            if outcome == "failed":  # not when the whole reply had already arrived
                outcome = "cancelled"
            raise
        finally:
            self._record(
                mapper,
                outcome,
                request_id or mapper.reply_id or "none",
                first_text,
                time.perf_counter() - started,
            )

    def _record(
        self,
        mapper: Mapper,
        outcome: str,
        provider_id: str,
        first_text: float | None,
        seconds: float,
    ) -> None:
        """One line per request sent, however it ended. Never the question or the answer."""
        tokens = mapper.tokens
        if mapper.started:
            # Without the final counts the output, and so the cost, is only a lower bound.
            sign = "=" if mapper.final else ">="
            cost = self._settings.prices.cost(tokens)
            counts = (
                f"input={tokens.input} cache_write={tokens.cache_write} "
                f"cache_read={tokens.cache_read} output{sign}{tokens.output} "
                f"cost_usd{sign}{cost:.8f}"
            )
        else:
            counts = "tokens=unknown cost_usd=unknown"
        first = "none" if first_text is None else f"{first_text:.2f}"
        log.info(
            "model_call model=%s prompt=%s outcome=%s %s first_text=%s seconds=%.2f "
            "provider_request=%s",
            self._settings.model,
            self._prompt.version,
            outcome,
            counts,
            first,
            seconds,
            provider_id,
        )
