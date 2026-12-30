"""Claude as a ModelClient: the Messages API over plain httpx, translated to our stream contract.

Only what is Claude's own is here: the request and the meaning of its events. Retries, stream
reading and the record of each call are shared: see model_client.py and metered_client.py.

No web framework or storage imports here.
"""

import asyncio
import logging

import httpx
from pydantic import BaseModel

from notes_api.metered_client import Call, Mapper, MeteredModelClient, StopReason
from notes_api.model_client import MAX_CONCURRENT_CALLS, Sleep, broken_reply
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
        self.reply_id = ""
        self.stop_reason: str | None = None

    def map(self, data: str) -> list[StreamEvent]:
        ours = self._map(_ClaudeEvent.model_validate_json(data))
        return [] if ours is None else [ours]

    def at_the_end(self) -> list[StreamEvent]:
        return []  # Claude ends with an event of its own: message_stop

    def _map(self, event: _ClaudeEvent) -> StreamEvent | None:
        """One event of our contract, or None when there is nothing to send."""
        match event.type:
            case "message_start":
                if event.message is None:
                    raise broken_reply()
                self.started = True
                self.reply_id = event.message.id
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


class ClaudeModelClient(MeteredModelClient):
    def __init__(
        self,
        settings: ClaudeSettings,
        prompt: Prompt,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_concurrent: int = MAX_CONCURRENT_CALLS,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        super().__init__(
            BASE_URL,
            settings,
            prompt,
            transport=transport,
            max_concurrent=max_concurrent,
            sleep=sleep,
        )

    def _new_mapper(self) -> Mapper:
        return ClaudeMapper()

    def _call(self, message: str) -> Call:
        headers = {
            "x-api-key": self._settings.api_key,
            "anthropic-version": API_VERSION,
        }
        return Call("/v1/messages", headers, self._body(message))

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
