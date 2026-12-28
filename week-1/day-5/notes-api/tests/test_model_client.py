"""StubModelClient against a fake transport: no network, no waiting."""

import asyncio
from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from notes_api.model_client import ModelError, StubModelClient
from notes_api.stream_contract import MessageEnd, MessageStart, StreamEvent, TextDelta

START = MessageStart(message_id="m1")
HI = TextDelta(text="नमस्ते")
END = MessageEnd(input_tokens=1, output_tokens=1)

Step = StreamEvent | Exception | str  # an event, a failure of the line, or raw text


def reply(*steps: Step) -> httpx.Response:
    async def body() -> AsyncIterator[bytes]:
        for step in steps:
            if isinstance(step, Exception):
                raise step
            text = (
                step
                if isinstance(step, str)
                else f"event: {step.type}\ndata: {step.model_dump_json()}\n\n"
            )
            for byte in text.encode():  # the worst possible chunks
                yield bytes([byte])

    return httpx.Response(200, content=body())


class Run:
    """Plays the given answers one per call, and remembers what the client did."""

    def __init__(self, *answers: httpx.Response | Exception) -> None:
        self.answers = list(answers)
        self.calls = 0
        self.waits: list[float] = []
        self.events: list[StreamEvent] = []
        self.error: ModelError | None = None

        def handler(_request: httpx.Request) -> httpx.Response:
            answer = self.answers[self.calls]
            self.calls += 1
            if isinstance(answer, Exception):
                raise answer
            return answer

        async def sleep(seconds: float) -> None:
            self.waits.append(seconds)

        async def go() -> None:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler), base_url="http://model"
            ) as http:
                try:
                    async for event in StubModelClient(http, sleep=sleep).stream("q"):
                        self.events.append(event)
                except ModelError as error:
                    self.error = error

        asyncio.run(go())


def limited(retry_after: str) -> httpx.Response:
    return httpx.Response(429, headers={"Retry-After": retry_after})


def test_a_normal_reply() -> None:
    run = Run(reply(START, ": heartbeat\n\n", HI, END))
    assert run.events == [START, HI, END]
    assert (run.calls, run.waits, run.error) == (1, [], None)


def test_429_is_retried_after_the_time_it_asked_for() -> None:
    run = Run(limited("2"), reply(START, HI, END))
    assert run.waits == [2.0]
    assert run.events == [START, HI, END]


def test_429_every_time_gives_up_after_three_calls() -> None:
    run = Run(limited("1"), limited("1"), limited("1"))
    assert (run.calls, run.waits) == (3, [1.0, 1.0])
    assert run.error is not None
    assert (run.error.code, run.error.retry_after) == ("rate_limited", 1.0)


def test_a_long_retry_after_is_passed_on_instead_of_waited_for() -> None:
    run = Run(limited("600"))
    assert (run.calls, run.waits) == (1, [])
    assert run.error is not None and run.error.retry_after == 600.0


@pytest.mark.parametrize(
    "make_failure",
    [
        lambda: httpx.Response(500),
        lambda: httpx.Response(503),
        lambda: httpx.ConnectError("refused"),
        lambda: httpx.ConnectTimeout("slow"),
        lambda: limited("tomorrow"),
    ],
)
def test_passing_failures_are_retried(
    make_failure: Callable[[], httpx.Response | Exception],
) -> None:
    run = Run(make_failure(), reply(START, HI, END))
    assert run.events == [START, HI, END]
    assert len(run.waits) == 1 and 0 <= run.waits[0] <= 0.5


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_our_own_mistakes_are_never_retried(status: int) -> None:
    run = Run(httpx.Response(status))
    assert run.calls == 1
    assert run.error is not None
    assert (run.error.code, run.error.retryable) == ("internal", False)


@pytest.mark.parametrize(
    ("ending", "code"),
    [
        (httpx.ReadError("line dropped"), "upstream_error"),
        (httpx.ReadTimeout("silent"), "timeout"),
        ("event: x\ndata: {broken\n\n", "upstream_error"),
        ('data: {"type": "surprise"}\n\n', "upstream_error"),
        ("", "upstream_error"),  # simply stops, no ending
    ],
)
def test_nothing_is_retried_once_text_has_arrived(
    ending: Exception | str, code: str
) -> None:
    run = Run(reply(START, HI, ending), reply(START, HI, END))
    assert run.calls == 1
    assert run.events == [START, HI]
    assert run.error is not None and run.error.code == code
