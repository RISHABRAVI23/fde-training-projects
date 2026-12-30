"""GeminiModelClient against a fake transport: no network, no key, no cost.

What all paid providers share (records, cancelling, retry rules) is tested in test_claude_client.py.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from decimal import Decimal

import httpx
import pytest
from notes_api.deps import get_model_client
from notes_api.gemini_client import GeminiModelClient
from notes_api.model_client import ModelError
from notes_api.model_settings import GeminiSettings, Prices
from notes_api.prompts import load_prompt
from notes_api.stream_contract import (
    MessageEnd,
    MessageStart,
    StreamError,
    StreamEvent,
    TextDelta,
)

KEY = "test-secret"
QUESTION = "PRIVATE QUESTION"
SETTINGS = GeminiSettings(
    api_key=KEY,
    model="gemini-3.5-flash-lite",
    prices=Prices(
        input=Decimal(1),
        output=Decimal(10),
        cache_write=Decimal(0),
        cache_read=Decimal("0.5"),
    ),
)

Json = dict[str, object]


def chunk(*texts: str, stop: str | None = None, **usage: int) -> Json:
    candidate: Json = {
        "content": {"role": "model", "parts": [{"text": t} for t in texts]}
    }
    if stop:
        candidate["finishReason"] = stop
    counts = {"promptTokenCount": 12, "candidatesTokenCount": 5} | usage
    return {"candidates": [candidate], "usageMetadata": counts, "responseId": "r_1"}


def reply(*chunks: Json | Exception) -> httpx.Response:
    async def body() -> AsyncIterator[bytes]:
        for item in chunks:
            if isinstance(item, Exception):
                raise item
            raw = f"data: {json.dumps(item, ensure_ascii=False)}\r\n\r\n"
            for byte in raw.encode():  # the worst possible chunks
                yield bytes([byte])

    return httpx.Response(200, content=body())


class Run:
    def __init__(self, *answers: httpx.Response) -> None:
        self.requests: list[httpx.Request] = []
        self.waits: list[float] = []
        self.events: list[StreamEvent] = []
        self.error: ModelError | None = None

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return answers[len(self.requests) - 1]

        async def sleep(seconds: float) -> None:
            self.waits.append(seconds)

        async def go() -> None:
            client = GeminiModelClient(
                SETTINGS,
                load_prompt("assistant_v1"),
                transport=httpx.MockTransport(handler),
                sleep=sleep,
            )
            try:
                async for event in client.stream(QUESTION):
                    self.events.append(event)
            except ModelError as error:
                self.error = error
            finally:
                await client.aclose()

        asyncio.run(go())


@pytest.fixture
def lines(caplog: pytest.LogCaptureFixture) -> Callable[[], list[str]]:
    caplog.set_level(logging.DEBUG)
    return lambda: [m for m in caplog.messages if m.startswith("model_call")]


def test_what_we_send() -> None:
    [request] = Run(reply(chunk("Hi", stop="STOP"))).requests
    assert str(request.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-3.5-flash-lite:streamGenerateContent?alt=sse"
    )
    assert request.headers["x-goog-api-key"] == KEY
    body = json.loads(request.content)
    assert body["contents"] == [{"role": "user", "parts": [{"text": QUESTION}]}]
    assert QUESTION not in json.dumps(body["systemInstruction"])
    assert body["generationConfig"] == {
        "maxOutputTokens": 4096,
        "thinkingConfig": {"thinkingLevel": "LOW"},
    }


def test_a_normal_reply() -> None:
    thinking: Json = {
        "candidates": [{"content": {"parts": [{"text": "hmm", "thought": True}]}}]
    }
    run = Run(
        reply(
            thinking,
            chunk("नमस्ते ", "you"),
            # The last text and the reason to stop may share a chunk, or not.
            chunk(" there", stop="STOP"),
        )
    )
    assert run.error is None
    assert run.events == [
        MessageStart(message_id="unknown"),  # the first chunk here has no id
        TextDelta(text="नमस्ते "),
        TextDelta(text="you"),
        TextDelta(text=" there"),
        MessageEnd(input_tokens=12, output_tokens=5),
    ]


def test_counts_may_come_after_the_reason_to_stop() -> None:
    late: Json = {"usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 9}}
    end = Run(reply(chunk("Hi", stop="STOP"), late)).events[-1]
    assert isinstance(end, MessageEnd) and end.output_tokens == 9


@pytest.mark.parametrize(
    ("gemini", "ours"),
    [
        ("STOP", "end_turn"),
        ("MAX_TOKENS", "max_tokens"),
        ("SAFETY", "refusal"),
        ("RECITATION", "refusal"),
        ("ADDED_NEXT_YEAR", "other"),
    ],
)
def test_why_the_answer_stopped(gemini: str, ours: str) -> None:
    end = Run(reply(chunk("Hi", stop=gemini))).events[-1]
    assert isinstance(end, MessageEnd) and end.stop_reason == ours


def test_a_refused_question_has_no_candidates() -> None:
    refused: Json = {
        "promptFeedback": {"blockReason": "SAFETY"},
        "usageMetadata": {"promptTokenCount": 12},
    }
    start, end = Run(reply(refused)).events
    assert isinstance(start, MessageStart)
    assert isinstance(end, MessageEnd) and end.stop_reason == "refusal"


def test_thinking_is_paid_for_and_cached_input_is_cheaper(
    lines: Callable[[], list[str]],
) -> None:
    usage = {"cachedContentTokenCount": 1000, "thoughtsTokenCount": 100}
    run = Run(reply(chunk("Hi", stop="STOP", promptTokenCount=1012, **usage)))
    [line] = lines()
    assert "model=gemini-3.5-flash-lite prompt=assistant_v1 outcome=end_turn" in line
    assert "input=12 cache_write=0 cache_read=1000 output=105" in line
    # 12 x $1 + 1000 x $0.50 + 105 x $10, per million
    assert "cost_usd=0.00156200" in line
    assert "provider_request=r_1" in line
    end = run.events[-1]
    assert isinstance(end, MessageEnd) and end.input_tokens == 1012


def test_a_stream_that_just_closes_was_cut(lines: Callable[[], list[str]]) -> None:
    run = Run(reply(chunk("Hi")))
    assert run.error is not None and run.error.code == "upstream_error"
    assert run.events[-1] == TextDelta(text="Hi")
    assert "outcome=failed" in lines()[0]
    assert "cost_usd>=" in lines()[0]


@pytest.mark.parametrize(
    ("status", "code"), [(429, "rate_limited"), (503, "upstream_error")]
)
def test_an_error_inside_the_stream(status: int, code: str) -> None:
    error: Json = {"error": {"code": status, "message": "internal detail"}}
    run = Run(reply(chunk("Hi"), error))
    last = run.events[-1]
    assert isinstance(last, StreamError) and last.code == code
    assert "internal detail" not in last.message
    assert len(run.requests) == 1


def too_many(delay: object) -> httpx.Response:
    details: list[object] = ["odd", {"reason": "X"}, {"retryDelay": delay}]
    return httpx.Response(429, json={"error": {"code": 429, "details": details}})


def test_the_wait_in_the_body_is_honoured() -> None:
    run = Run(too_many("2.5s"), reply(chunk("Hi", stop="STOP")))
    assert run.waits == [2.5]
    assert run.error is None


def test_a_long_wait_is_not_sat_through() -> None:
    run = Run(too_many("34s"))
    assert (len(run.requests), run.waits) == (1, [])
    assert run.error is not None
    assert (run.error.code, run.error.retry_after) == ("rate_limited", 34.0)


def test_an_odd_wait_falls_back_to_our_own() -> None:
    run = Run(too_many(None), too_many("soon"), reply(chunk("Hi", stop="STOP")))
    assert len(run.waits) == 2
    assert run.error is None


def test_a_bad_key(caplog: pytest.LogCaptureFixture) -> None:
    error = {
        "code": 400,
        "message": f"bad key, asked {QUESTION}",
        "status": "INVALID_ARGUMENT",
        "details": [{"reason": "API_KEY_INVALID"}],
    }
    run = Run(httpx.Response(400, json={"error": error}))
    assert len(run.requests) == 1
    assert run.error is not None and run.error.code == "internal"
    assert "HTTP 400 INVALID_ARGUMENT API_KEY_INVALID" in caplog.text


def test_no_key_question_or_answer_in_any_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    Run(reply(chunk("PRIVATE ANSWER", stop="STOP")))
    Run(reply(chunk("PRIVATE ANSWER"), httpx.ReadError("dropped")))
    assert "streamGenerateContent" in caplog.text  # httpx logs the address of each call
    assert KEY not in caplog.text
    assert "PRIVATE" not in caplog.text


def test_settings_choose_the_client(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MODEL_PROVIDER": "gemini",
        "GEMINI_API_KEY": KEY,
        "MODEL_NAME": "gemini-3.5-flash-lite",
        "MODEL_PRICE_INPUT": "1",
        "MODEL_PRICE_OUTPUT": "1",
        "MODEL_PRICE_CACHE_READ": "1",
    }.items():
        monkeypatch.setenv(name, value)
    assert isinstance(get_model_client(), GeminiModelClient)
