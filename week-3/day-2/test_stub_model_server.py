import json
import logging
import threading
import time
from collections.abc import Iterator

import httpx
import pytest
import uvicorn
from stream_contract import stream_event_adapter
from stub_model_server import (
    HOSTILE_REPLY,
    NORMAL_REPLY,
    TAGGING_REPLY,
    Delays,
    create_app,
)

FAST = Delays(token=0, slow_token=0.02, slow_start=0.3, stall=30, retry_after=1)


@pytest.fixture(scope="module")
def client() -> Iterator[httpx.Client]:
    """The stub on a real port: only a real connection can be hung up on."""
    server = uvicorn.Server(uvicorn.Config(create_app(FAST), port=0, log_level="info"))
    thread = threading.Thread(target=server.run)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5) as c:
        yield c
    server.should_exit = True
    thread.join(timeout=10)


def events(client: httpx.Client, message: str) -> list:
    response = client.post("/v1/chat", json={"message": message})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return [
        stream_event_adapter.validate_json(line.removeprefix("data: "))
        for line in response.text.split("\n")
        if line.startswith("data: ")
    ]


def text_of(found: list) -> str:
    return "".join(e.text for e in found if e.type == "text_delta")


def test_a_tagging_prompt_gets_json(client):
    found = events(client, "<note>{}</note>")
    assert text_of(found) == TAGGING_REPLY
    assert json.loads(TAGGING_REPLY)["tags"] == ["work"]


def test_normal_reply(client):
    found = events(client, "hello there")
    assert found[0].type == "message_start"
    assert found[-1].type == "message_end"
    assert found[-1].input_tokens == 2
    assert text_of(found) == NORMAL_REPLY


def test_error_midway_keeps_the_first_half_then_reports_it(client):
    found = events(client, "!error_midway")
    assert found[-1].type == "error"
    assert 0 < len(text_of(found)) < len(NORMAL_REPLY)


def test_cut_off_has_no_ending(client):
    assert events(client, "!cut_off")[-1].type == "text_delta"


def test_bad_tool_arguments_are_not_json(client):
    call = next(e for e in events(client, "!bad_tool") if e.type == "tool_call")
    with pytest.raises(ValueError):
        json.loads(call.arguments)


def test_hostile_reply(client):
    assert text_of(events(client, "!hostile")) == HOSTILE_REPLY


def test_rate_limit_every_time(client):
    for _ in range(2):
        response = client.post(
            "/v1/chat", json={"message": "!rate_limit"}, headers={"X-Request-ID": "a"}
        )
        assert response.status_code == 429
        assert response.headers["retry-after"] == "1"


def test_rate_limit_once_lets_the_retry_through(client):
    def ask(request_id: str) -> int:
        return client.post(
            "/v1/chat",
            json={"message": "!rate_limit_once"},
            headers={"X-Request-ID": request_id},
        ).status_code

    assert [ask("r1"), ask("r1"), ask("r2")] == [429, 200, 429]


def test_error_500_and_unknown_fault(client):
    assert client.post("/v1/chat", json={"message": "!error_500"}).status_code == 500
    assert client.post("/v1/chat", json={"message": "!typo"}).status_code == 400


def test_slow_start_delays_the_text(client):
    started = time.monotonic()
    events(client, "!slow_start")
    assert time.monotonic() - started >= FAST.slow_start


def test_stall_times_out_and_the_stub_notices_the_hang_up(client, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    logging.getLogger("uvicorn.error").addHandler(caplog.handler)
    try:
        with pytest.raises(httpx.ReadTimeout):
            client.post(
                "/v1/chat",
                json={"message": "!stall"},
                headers={"X-Request-ID": "stalled"},
                timeout=httpx.Timeout(5, read=0.5),
            )
        deadline = time.monotonic() + 5
        while "[stalled] stream CANCELLED" not in caplog.text:
            assert time.monotonic() < deadline, "the stub never noticed the hang-up"
            time.sleep(0.05)
    finally:
        logging.getLogger("uvicorn.error").removeHandler(caplog.handler)
