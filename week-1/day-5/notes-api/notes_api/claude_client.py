"""Claude as a ModelClient: the Messages API over plain httpx, translated to our stream contract.

Timeouts, retries and stream reading are shared with the stub (see model_client.py). What is
Claude's own is here: the request, the meaning of its events, and the record of what a call cost.

No web framework or storage imports here.
"""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Literal

import httpx
from pydantic import BaseModel

from notes_api.model_client import (
    MAX_CONCURRENT_CALLS,
    TIMEOUT,
    Sleep,
    broken_reply,
    one_attempt,
    sse_data,
    with_retries,
)
from notes_api.model_settings import ClaudeSettings, TokenCounts
from notes_api.prompts import Prompt
from notes_api.stream_contract import (
    MessageEnd,
    MessageStart,
    StreamError,
    StreamEvent,
    TextDelta,
)

log = logging.getLogger("notes_api.model")

BASE_URL = "https://api.anthropic.com"
API_VERSION = "2026-10-21"

StopReason = Literal["end_turn", "max_tokens", "refusal", "other"]
STOP_REASONS: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "stop_sequence": "end_turn",
    "max_tokens": "max_tokens",
    "model_context_window_exceeded": "max_tokens",
    "refusal": "refusal",
}


# ---------- Claude's events: only the fields we read, the rest is ignored ----------


class _Usage(BaseModel):
    input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    output_tokens: int | None = None


class _Message(BaseModel):
    id: str
    usage: _Usage


class _Delta(BaseModel):
    type: str | None = None
    text: str | None = None
    stop_reason: str | None = None


class _Error(BaseModel):
    type: str


class _ClaudeEvent(BaseModel):
    type: str
    message: _Message | None = None  # message_start
    delta: _Delta | None = None  # content_block_delta, message_delta
    usage: _Usage | None = None  # message_delta
    error: _Error | None = None  # error


class ClaudeMapper:
    """Turns Claude's events into ours, remembering the counts that message_end needs."""

    def __init__(self) -> None:
        self.tokens = TokenCounts()
        self.started = False  # the counts mean something
        self.final = False  # the counts are complete
        self.stop_reason: str | None = None

    def map(self, event: _ClaudeEvent) -> StreamEvent | None:
        """One event of our contract, or None when there is nothing to send."""
        match event.type:
            case "message_start":
                if event.message is None:
                    raise broken_reply()
                self.started = True
                self._count(event.message.usage)
                return MessageStart(message_id=event.message.id)
            case "content_block_delta":
                # Also used for thinking, which has no text for the user.
                if event.delta is None or event.delta.type != "text_delta":
                    return None
                return TextDelta(text=event.delta.text or "")
            case "message_delta":
                if event.usage is not None:
                    self._count(event.usage)
                    self.final = True
                if event.delta is not None and event.delta.stop_reason is not None:
                    self.stop_reason = event.delta.stop_reason
                return None
            case "message_stop":
                return MessageEnd(
                    input_tokens=self.tokens.total_input,
                    output_tokens=self.tokens.output,
                    stop_reason=STOP_REASONS.get(self.stop_reason or "", "other"),
                )
            case "error":
                kind = event.error.type if event.error else ""
                log.warning("the model reported an error mid-stream")
                return StreamError(
                    code="rate_limited"
                    if kind == "rate_limit_error"
                    else "upstream_error",
                    message="The model stopped unexpectedly.",
                    retryable=True,
                )
            case _:  # ping, block start and stop, and any event added later
                return None

    def _count(self, usage: _Usage) -> None:
        """Counts are running totals, so a newer one replaces the older one."""

        def newest(new: int | None, old: int) -> int:
            return old if new is None else new

        old = self.tokens
        self.tokens = TokenCounts(
            input=newest(usage.input_tokens, old.input),
            cache_write=newest(usage.cache_creation_input_tokens, old.cache_write),
            cache_read=newest(usage.cache_read_input_tokens, old.cache_read),
            output=newest(usage.output_tokens, old.output),
        )


class ClaudeModelClient:
    def __init__(
        self,
        settings: ClaudeSettings,
        prompt: Prompt,
        *,
        transport: httpx.AsyncBaseTransport | None = None,  # tests pass a fake one
        max_concurrent: int = MAX_CONCURRENT_CALLS,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._prompt = prompt
        self._http = httpx.AsyncClient(
            base_url=BASE_URL, timeout=TIMEOUT, transport=transport
        )
        self._slots = asyncio.Semaphore(max_concurrent)
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._http.aclose()

    async def stream(self, message: str) -> AsyncGenerator[StreamEvent]:
        def attempt() -> AsyncGenerator[StreamEvent]:
            return self._one_attempt(message)

        async with self._slots, aclosing(with_retries(attempt, self._sleep)) as events:
            async for event in events:
                yield event

    def _body(self, message: str) -> dict[str, object]:
        return {
            "model": self._settings.model,
            "max_tokens": self._settings.max_tokens,  # thinking counts towards this too
            "output_config": {"effort": self._settings.effort},
            "stream": True,
            # Stable text first, so it can be cached. A prompt under the model's minimum
            # (512 tokens or more) is not cached, and Claude does not say so.
            "system": [
                {
                    "type": "text",
                    "text": self._prompt.text,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": [{"role": "user", "content": message}],
        }

    async def _one_attempt(self, message: str) -> AsyncGenerator[StreamEvent]:
        mapper = ClaudeMapper()
        started = time.perf_counter()
        first_text: float | None = None
        provider_id = "none"
        outcome = "failed"

        async def read_events(response: httpx.Response) -> AsyncGenerator[StreamEvent]:
            async with aclosing(sse_data(response)) as items:
                async for data in items:
                    ours = mapper.map(_ClaudeEvent.model_validate_json(data))
                    if ours is not None:
                        yield ours

        def remember_id(response: httpx.Response) -> None:
            nonlocal provider_id
            provider_id = response.headers.get("request-id", "none")

        try:
            async with aclosing(
                one_attempt(
                    self._http,
                    "/v1/messages",
                    body=self._body(message),
                    headers={
                        "x-api-key": self._settings.api_key,
                        "anthropic-version": API_VERSION,
                    },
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
                mapper, outcome, provider_id, first_text, time.perf_counter() - started
            )

    def _record(
        self,
        mapper: ClaudeMapper,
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
