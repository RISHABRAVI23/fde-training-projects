"""Gemini as a ModelClient: streamGenerateContent over plain httpx, translated to our contract.

Only what is Gemini's own is here. Retries, stream reading and the record of each call are shared:
see model_client.py and metered_client.py.

Google's guides now show the newer Interactions API, which can keep a conversation on their
servers. This one keeps nothing: what the model should know is in the request.

No web framework or storage imports here.
"""

import asyncio

import httpx
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from notes_api.metered_client import Call, Mapper, MeteredModelClient, StopReason
from notes_api.model_client import MAX_CONCURRENT_CALLS, Sleep
from notes_api.model_settings import GeminiSettings, TokenCounts
from notes_api.prompts import Prompt
from notes_api.stream_contract import (
    MessageEnd,
    MessageStart,
    StreamError,
    StreamEvent,
    TextDelta,
)

BASE_URL = "https://generativelanguage.googleapis.com"

STOP_REASONS: dict[str, StopReason] = {
    "STOP": "end_turn",
    "MAX_TOKENS": "max_tokens",
    "SAFETY": "refusal",
    "RECITATION": "refusal",  # too close to a text it learned from
    "BLOCKLIST": "refusal",
    "PROHIBITED_CONTENT": "refusal",
    "SPII": "refusal",  # sensitive personal information
}


# ---------- Gemini's chunks: only the fields we read, the rest is ignored ----------


class _Part(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    text: str = ""
    thought: bool = False  # a summary of its thinking, not part of the answer


class _Content(BaseModel):
    parts: list[_Part] = Field(default_factory=list)


class _Candidate(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    content: _Content = Field(default_factory=_Content)
    finish_reason: str | None = None


class _PromptFeedback(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    block_reason: str | None = None


class _Usage(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    prompt_token_count: int = 0  # cached tokens included
    cached_content_token_count: int = 0
    candidates_token_count: int = 0  # the answer
    thoughts_token_count: int = 0  # apart from the answer, at the same price


class _Error(BaseModel):
    code: int = 0


class _Chunk(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    response_id: str = ""
    candidates: list[_Candidate] = Field(default_factory=list)
    prompt_feedback: _PromptFeedback | None = None
    usage_metadata: _Usage | None = None
    error: _Error | None = None


class GeminiMapper:
    """Gemini has no start or end events: every chunk looks alike, and the stream just closes."""

    def __init__(self) -> None:
        self.tokens = TokenCounts()
        self.started = False
        self.final = False
        self.reply_id = ""
        self._stop_reason: StopReason | None = None
        self._begun = False

    def map(self, data: str) -> list[StreamEvent]:
        chunk = _Chunk.model_validate_json(data)
        if chunk.error is not None:
            return [
                StreamError(
                    code="rate_limited"
                    if chunk.error.code == 429
                    else "upstream_error",
                    message="The model stopped unexpectedly.",
                    retryable=True,
                )
            ]
        ours: list[StreamEvent] = []
        if not self._begun:
            self._begun = True
            self.reply_id = chunk.response_id
            ours.append(MessageStart(message_id=chunk.response_id or "unknown"))
        if chunk.usage_metadata is not None:
            self._count(chunk.usage_metadata)
        if chunk.prompt_feedback and chunk.prompt_feedback.block_reason:
            self._stop_reason = "refusal"  # the question itself was refused
        for candidate in chunk.candidates[:1]:  # we never ask for more than one
            ours += [
                TextDelta(text=part.text)
                for part in candidate.content.parts
                if part.text and not part.thought
            ]
            if candidate.finish_reason is not None:
                self._stop_reason = STOP_REASONS.get(candidate.finish_reason, "other")
        self.final = self.started and self._stop_reason is not None
        return ours

    def at_the_end(self) -> list[StreamEvent]:
        """Without a reason to stop, the line was cut: no ending, and the caller reports that."""
        if self._stop_reason is None:
            return []
        return [
            MessageEnd(
                input_tokens=self.tokens.total_input,
                output_tokens=self.tokens.output,
                stop_reason=self._stop_reason,
            )
        ]

    def _count(self, usage: _Usage) -> None:
        """Counts are running totals, so a newer one replaces the older one."""
        self.started = True
        self.tokens = TokenCounts(
            input=usage.prompt_token_count - usage.cached_content_token_count,
            cache_read=usage.cached_content_token_count,
            output=usage.candidates_token_count + usage.thoughts_token_count,
        )


class GeminiModelClient(MeteredModelClient):
    def __init__(
        self,
        settings: GeminiSettings,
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
        return GeminiMapper()

    def _call(self, message: str) -> Call:
        return Call(
            path=f"/v1beta/models/{self._settings.model}:streamGenerateContent?alt=sse",
            headers={"x-goog-api-key": self._settings.api_key},
            body={
                "systemInstruction": {"parts": [{"text": self._prompt.text}]},
                "contents": [{"role": "user", "parts": [{"text": message}]}],
                # No temperature: current models ignore it.
                "generationConfig": {
                    "maxOutputTokens": self._settings.max_tokens,  # thinking included
                    "thinkingConfig": {"thinkingLevel": self._settings.effort.upper()},
                },
            },
        )
