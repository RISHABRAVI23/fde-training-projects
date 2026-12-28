"""The relay and POST /assistant/chat, with a fake model. No database needed."""

import asyncio
import json
import logging
import socket
import threading
import time
import uuid
from collections.abc import AsyncGenerator, Callable, Iterator
from datetime import UTC, datetime

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from notes_api.assistant import HEARTBEAT, relay
from notes_api.deps import current_user, current_user_no_session, get_model_client
from notes_api.main import app
from notes_api.model_client import ModelError
from notes_api.store import User
from notes_api.stream_contract import (
    MessageEnd,
    MessageStart,
    StreamError,
    StreamEvent,
    TextDelta,
)

USER = User(uuid.uuid4(), "rishab", datetime(2026, 12, 28, tzinfo=UTC))
START = MessageStart(message_id="m1")
END = MessageEnd(input_tokens=3, output_tokens=2)

Step = StreamEvent | Exception | float  # an event, a failure, or a silence in seconds


class FakeModel:
    def __init__(self, *steps: Step) -> None:
        self._steps = steps
        self.closed = threading.Event()

    async def stream(self, message: str) -> AsyncGenerator[StreamEvent]:
        try:
            for step in self._steps:
                if isinstance(step, Exception):
                    raise step
                if isinstance(step, (int, float)):
                    await asyncio.sleep(step)
                else:
                    yield step
        finally:
            self.closed.set()


def collect(model: FakeModel, heartbeat: float = 5) -> list[str]:
    async def go() -> list[str]:
        return [
            c async for c in relay(model, "q", USER.id, heartbeat_seconds=heartbeat)
        ]

    return asyncio.run(go())


def data(chunk: str) -> dict[str, object]:
    result: dict[str, object] = json.loads(chunk.split("data: ", 1)[1])
    return result


@pytest.fixture
def usage(caplog: pytest.LogCaptureFixture) -> Callable[[], list[str]]:
    caplog.set_level(logging.INFO, logger="notes_api.usage")
    return lambda: [r.message for r in caplog.records if r.name == "notes_api.usage"]


# ---------- the relay ----------


def test_events_pass_through_and_usage_is_logged(
    usage: Callable[[], list[str]],
) -> None:
    chunks = collect(FakeModel(START, TextDelta(text="hi"), END))
    assert [data(c)["type"] for c in chunks] == [
        "message_start",
        "text_delta",
        "message_end",
    ]
    assert len(usage()) == 1
    assert "outcome=completed input_tokens=3 output_tokens=2" in usage()[0]


def test_heartbeats_fill_a_silence() -> None:
    chunks = collect(FakeModel(START, 0.3, END), heartbeat=0.05)
    assert chunks.count(HEARTBEAT) >= 2
    assert data(chunks[-1])["type"] == "message_end"


def test_a_model_failure_becomes_an_error_event(
    usage: Callable[[], list[str]],
) -> None:
    failure = ModelError("rate_limited", "Busy.", retryable=True, retry_after=600)
    assert data(collect(FakeModel(failure))[-1]) == {
        "type": "error",
        "code": "rate_limited",
        "message": "Busy.",
        "retryable": True,
        "retry_after_seconds": 600,
    }
    assert "outcome=failed" in usage()[0]


def test_an_unexpected_failure_does_not_leak_its_text() -> None:
    chunks = collect(FakeModel(START, RuntimeError("secret detail")))
    assert data(chunks[-1])["code"] == "internal"
    assert "secret detail" not in "".join(chunks)


@pytest.mark.parametrize(
    ("ending", "outcome"),
    [
        (END, "completed"),
        (
            StreamError(code="upstream_error", message="x", retryable=True),
            "failed",
        ),
    ],
)
def test_a_finished_reply_is_not_logged_as_cancelled(
    ending: StreamEvent, outcome: str, usage: Callable[[], list[str]]
) -> None:
    """A real connection is still closing when the last event is sent; 60 s stands for that."""
    collect(FakeModel(START, ending, 60.0))
    assert len(usage()) == 1
    assert f"outcome={outcome}" in usage()[0]


@pytest.mark.parametrize("queue_is_full", [False, True])
def test_stopping_early_closes_the_model_call(
    queue_is_full: bool, usage: Callable[[], list[str]]
) -> None:
    steps: list[Step] = [START, *[TextDelta(text="a")] * (100 if queue_is_full else 1)]
    model = FakeModel(*steps, 60.0)

    async def go() -> None:
        chunks = relay(model, "q", USER.id)
        await anext(chunks)
        await asyncio.sleep(0.02)  # let the pump run until it has to wait
        await chunks.aclose()  # type: ignore[attr-defined]
        await asyncio.sleep(0.02)
        assert model.closed.is_set()  # before the event loop ends and tidies up

    asyncio.run(go())
    assert "outcome=cancelled input_tokens=unknown output_tokens~" in usage()[0]


# ---------- the route ----------


@pytest.fixture
def use_model() -> Iterator[Callable[[FakeModel], None]]:
    app.dependency_overrides[current_user] = lambda: USER
    app.dependency_overrides[current_user_no_session] = lambda: USER

    def use(model: FakeModel) -> None:
        app.dependency_overrides[get_model_client] = lambda: model

    yield use
    app.dependency_overrides.clear()


def test_the_route_streams_events(use_model: Callable[[FakeModel], None]) -> None:
    use_model(FakeModel(START, END))
    response = TestClient(app).post("/assistant/chat", json={"message": "hi"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    assert response.text.count("data: ") == 2


@pytest.mark.parametrize("body", [{}, {"message": " "}, {"message": "x" * 2001}])
def test_bad_messages_are_422(
    use_model: Callable[[FakeModel], None], body: dict[str, str]
) -> None:
    use_model(FakeModel(END))
    assert TestClient(app).post("/assistant/chat", json=body).status_code == 422


def test_without_a_model_url_it_is_503(
    use_model: Callable[[FakeModel], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MODEL_URL", raising=False)
    response = TestClient(app).post("/assistant/chat", json={"message": "hi"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "assistant_unavailable"


def test_a_real_browser_hanging_up_closes_the_model_call(
    use_model: Callable[[FakeModel], None],
) -> None:
    """Over a real socket and through the real middleware: TestClient cannot hang up."""
    model = FakeModel(START, 60.0)
    use_model(model)
    server = uvicorn.Server(
        uvicorn.Config(app, port=0, lifespan="off", log_level="warning")
    )
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        listener: socket.socket = server.servers[0].sockets[0]
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/assistant/chat"
        with httpx.stream("POST", url, json={"message": "hi"}, timeout=5) as response:
            assert "message_start" in next(response.iter_text())
            assert not model.closed.is_set()
        assert model.closed.wait(timeout=5), "the model call was left running"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
