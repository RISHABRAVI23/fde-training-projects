"""ClaudeModelClient against a fake transport: no network, no key, no cost."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import aclosing
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from notes_api.assistant import relay
from notes_api.claude_client import ClaudeModelClient
from notes_api.deps import current_user, current_user_no_session, get_model_client
from notes_api.main import app
from notes_api.model_client import ModelError
from notes_api.model_settings import ClaudeSettings, Prices
from notes_api.prompts import load_prompt
from notes_api.store import User
from notes_api.stream_contract import (
    MessageEnd,
    MessageStart,
    StreamError,
    StreamEvent,
    TextDelta,
)

KEY = "sk-test-secret"
QUESTION = "PRIVATE QUESTION"
SETTINGS = ClaudeSettings(
    api_key=KEY,
    model="claude-haiku-5-5",
    prices=Prices(
        input=Decimal(1),
        output=Decimal(10),
        cache_write=Decimal(2),
        cache_read=Decimal("0.5"),
    ),
)

Json = dict[str, object]
Step = Json | Exception | str | float  # an event, a dropped line, raw text, a silence


def start(**usage: int) -> Json:
    usage = {"input_tokens": 12, "output_tokens": 1} | usage
    return {"type": "message_start", "message": {"id": "msg_1", "usage": usage}}


def text(value: str) -> Json:
    delta = {"type": "text_delta", "text": value}
    return {"type": "content_block_delta", "index": 0, "delta": delta}


def ending(reason: str = "end_turn", **usage: int) -> tuple[Json, Json]:
    usage = {"output_tokens": 5} | usage
    delta = {"stop_reason": reason}
    return (
        {"type": "message_delta", "delta": delta, "usage": usage},
        {"type": "message_stop"},
    )


def reply(*steps: Step) -> httpx.Response:
    async def body() -> AsyncIterator[bytes]:
        for step in steps:
            if isinstance(step, Exception):
                raise step
            if isinstance(step, float):
                await asyncio.sleep(step)
                continue
            raw = (
                step
                if isinstance(step, str)
                else f"event: {step['type']}\ndata: "
                f"{json.dumps(step, ensure_ascii=False)}\n\n"
            )
            for byte in raw.encode():  # the worst possible chunks
                yield bytes([byte])

    return httpx.Response(200, content=body(), headers={"request-id": "req_abc"})


def make_client(
    *answers: httpx.Response | Exception,
) -> tuple[ClaudeModelClient, list[httpx.Request], list[float]]:
    requests: list[httpx.Request] = []
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        answer = answers[len(requests) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    client = ClaudeModelClient(
        SETTINGS,
        load_prompt("assistant_v1"),
        transport=httpx.MockTransport(handler),
        sleep=sleep,
    )
    return client, requests, waits


class Run:
    def __init__(self, *answers: httpx.Response | Exception) -> None:
        client, self.requests, self.waits = make_client(*answers)
        self.events: list[StreamEvent] = []
        self.error: ModelError | None = None

        async def go() -> None:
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


# ---------- the request ----------


def test_what_we_send() -> None:
    [request] = Run(reply(start(), *ending())).requests
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == KEY
    assert request.headers["anthropic-version"] == "2026-10-21"
    body = json.loads(request.content)
    assert body["stream"] is True
    assert body["model"] == "claude-haiku-5-5"
    assert body["messages"] == [{"role": "user", "content": QUESTION}]
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert QUESTION not in body["system"][0]["text"]
    assert "temperature" not in body  # current models answer 400 to it


# ---------- the translation ----------


def test_a_normal_reply() -> None:
    thinking = {"type": "thinking_delta", "thinking": "hmm"}
    run = Run(
        reply(
            start(),
            {"type": "ping"},
            {"type": "content_block_start", "index": 0, "content_block": {}},
            {"type": "content_block_delta", "index": 0, "delta": thinking},
            text("नमस्ते "),
            {"type": "something_new", "delta": {"type": "x"}},
            text("there"),
            {"type": "content_block_stop", "index": 0},
            *ending(),
        )
    )
    assert run.error is None
    assert run.events == [
        MessageStart(message_id="msg_1"),
        TextDelta(text="नमस्ते "),
        TextDelta(text="there"),
        MessageEnd(input_tokens=12, output_tokens=5),
    ]


def test_a_unicode_line_separator_does_not_cut_an_event() -> None:
    run = Run(reply(start(), text("one\u2028two\x85three"), *ending()))
    assert run.events[1] == TextDelta(text="one\u2028two\x85three")


@pytest.mark.parametrize(
    ("claude", "ours"),
    [
        ("end_turn", "end_turn"),
        ("stop_sequence", "end_turn"),
        ("max_tokens", "max_tokens"),
        ("model_context_window_exceeded", "max_tokens"),
        ("refusal", "refusal"),
        ("added_next_year", "other"),
    ],
)
def test_why_the_answer_stopped(claude: str, ours: str) -> None:
    end = Run(reply(start(), *ending(claude))).events[-1]
    assert isinstance(end, MessageEnd)
    assert end.stop_reason == ours


def test_an_error_event_is_shown_without_the_providers_text() -> None:
    error = {"type": "overloaded_error", "message": "internal detail"}
    run = Run(reply(start(), text("Hi"), {"type": "error", "error": error}))
    last = run.events[-1]
    assert isinstance(last, StreamError)
    assert (last.code, last.retryable) == ("upstream_error", True)
    assert "internal detail" not in last.message
    assert len(run.requests) == 1


# ---------- retries: the rules of Week 3 ----------


@pytest.mark.parametrize("status", [429, 500, 529])
def test_retried_before_the_first_event(status: int) -> None:
    refused = httpx.Response(status, headers={"Retry-After": "2"})
    run = Run(refused, reply(start(), text("Hi"), *ending()))
    assert len(run.requests) == 2
    assert run.error is None
    if status == 429:
        assert run.waits == [2.0]


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (httpx.ReadError("dropped"), "upstream_error"),
        (httpx.ReadTimeout("silent"), "timeout"),
        ("data: {broken\n\n", "upstream_error"),
        ('data: {"type": "message_start"}\n\n', "upstream_error"),
        ("", "upstream_error"),  # simply stops, no ending
    ],
)
def test_never_retried_mid_stream(failure: Exception | str, code: str) -> None:
    run = Run(reply(start(), text("Hi"), failure), reply(start(), *ending()))
    assert len(run.requests) == 1
    assert run.events[-1] == TextDelta(text="Hi")
    assert run.error is not None and run.error.code == code


def test_a_bad_key_is_not_retried_and_its_reason_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    error = {"type": "authentication_error", "message": f"bad key, asked {QUESTION}"}
    run = Run(httpx.Response(401, json={"type": "error", "error": error}))
    assert len(run.requests) == 1
    assert run.error is not None and run.error.code == "internal"
    assert "HTTP 401 authentication_error" in caplog.text
    assert QUESTION not in caplog.text


# ---------- the record of each call ----------


def test_every_call_records_what_it_cost(lines: Callable[[], list[str]]) -> None:
    run = Run(
        reply(
            start(cache_creation_input_tokens=100, cache_read_input_tokens=1000),
            text("Hi"),
            *ending(),
        )
    )
    [line] = lines()
    assert "model=claude-haiku-5-5 prompt=assistant_v1 outcome=end_turn" in line
    assert "input=12 cache_write=100 cache_read=1000 output=5" in line
    # 12 x $1 + 100 x $2 + 1000 x $0.50 + 5 x $10, per million
    assert "cost_usd=0.00076200" in line
    assert "provider_request=req_abc" in line
    end = run.events[-1]
    assert isinstance(end, MessageEnd) and end.input_tokens == 1112


def test_a_retried_call_is_two_records(lines: Callable[[], list[str]]) -> None:
    Run(httpx.Response(529), reply(start(), *ending()))
    failed, worked = lines()
    assert "outcome=failed tokens=unknown cost_usd=unknown" in failed
    assert "outcome=end_turn" in worked


def test_a_broken_call_records_the_least_it_can_have_cost(
    lines: Callable[[], list[str]],
) -> None:
    Run(reply(start(), text("Hi"), httpx.ReadError("dropped")))
    [line] = lines()
    assert "outcome=failed" in line
    assert "output>=1 cost_usd>=" in line


def test_stopping_early_is_recorded_as_cancelled(
    lines: Callable[[], list[str]],
) -> None:
    client, _, _ = make_client(reply(start(), text("Hi"), 60.0))

    async def go() -> None:
        async with aclosing(client.stream(QUESTION)) as events:
            await anext(events)
            await anext(events)
        assert len(lines()) == 1  # closed at once, not when the loop ends
        await client.aclose()

    asyncio.run(go())
    assert "outcome=cancelled" in lines()[0]


def test_a_reported_error_is_not_recorded_as_cancelled(
    lines: Callable[[], list[str]],
) -> None:
    """The relay stops reading at the ending, which looks like a caller that left early."""
    error = {"type": "overloaded_error", "message": "x"}
    client, _, _ = make_client(
        reply(start(), text("Hi"), {"type": "error", "error": error}, 60.0)
    )

    async def go() -> None:
        async for _chunk in relay(client, QUESTION, uuid.uuid4()):
            pass
        await client.aclose()

    asyncio.run(go())
    [line] = lines()
    assert "outcome=upstream_error" in line


@pytest.mark.parametrize(
    "make_answer",
    [
        lambda: reply(start(), text("PRIVATE ANSWER"), *ending()),
        lambda: reply(start(), text("PRIVATE ANSWER"), "data: {PRIVATE\n\n"),
        lambda: httpx.LocalProtocolError(f"Illegal header value {KEY}"),
    ],
)
def test_no_key_question_or_answer_in_any_log(
    make_answer: Callable[[], httpx.Response | Exception],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    Run(make_answer(), make_answer(), make_answer())
    assert caplog.text
    assert KEY not in caplog.text
    assert "PRIVATE" not in caplog.text


# ---------- through the real route ----------


@pytest.fixture
def signed_in() -> Iterator[None]:
    user = User(uuid.uuid4(), "rishab", datetime(2026, 12, 30, tzinfo=UTC))
    app.dependency_overrides[current_user] = lambda: user
    app.dependency_overrides[current_user_no_session] = lambda: user
    yield
    app.dependency_overrides.clear()


@pytest.mark.usefixtures("signed_in")
def test_the_chat_route_streams_from_claude() -> None:
    client, _, _ = make_client(reply(start(), text("Hi"), *ending("max_tokens")))
    app.dependency_overrides[get_model_client] = lambda: client
    response = TestClient(app).post("/assistant/chat", json={"message": "hello"})
    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.split("\n")
        if line.startswith("data: ")
    ]
    assert [e["type"] for e in events] == ["message_start", "text_delta", "message_end"]
    assert events[-1]["stop_reason"] == "max_tokens"


def test_settings_choose_the_client(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MODEL_PROVIDER": "claude",
        "ANTHROPIC_API_KEY": KEY,
        "MODEL_NAME": "claude-haiku-5-5",
        "MODEL_PRICE_INPUT": "1",
        "MODEL_PRICE_OUTPUT": "1",
        "MODEL_PRICE_CACHE_WRITE": "1",
        "MODEL_PRICE_CACHE_READ": "1",
    }.items():
        monkeypatch.setenv(name, value)
    assert isinstance(get_model_client(), ClaudeModelClient)
