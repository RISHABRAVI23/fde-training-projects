"""Replays of real Claude replies (see recordings.py), and tests of the replaying itself.

A replay shows that OUR code still handles a reply Claude really sent. It says nothing about what
Claude would answer today: evals measure that.
"""

import json
import logging
import socket
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from notes_api.stream_contract import MessageEnd
from notes_api.tagging import FIXED_TAGS, NoteTags
from scripts import record_model

from tests.conftest import NetworkBlocked
from tests.recordings import (
    CASES,
    FOLDER,
    Case,
    ChatReply,
    Json,
    RecordingOutOfDate,
    RecordingTransport,
    ReplayTransport,
    scrub,
    scrub_body,
)

KEY = "sk-test-secret"


def replay(name: str) -> ChatReply | NoteTags:
    case = CASES[name]
    if not case.path.exists():
        pytest.skip(f"not recorded yet: python -m scripts.record_model {name}")
    recording = json.loads(case.path.read_text(encoding="utf-8"))
    transport = ReplayTransport(recording["exchanges"])
    result = case.run(case.settings(KEY), transport)
    transport.check_all_used()
    return result


# ---------- real replies ----------


def test_chat_answer(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    reply = replay("chat_answer")
    assert isinstance(reply, ChatReply)
    assert reply.error is None
    assert reply.text.strip()
    end = reply.events[-1]
    assert isinstance(end, MessageEnd)
    assert end.stop_reason == "end_turn"
    assert end.input_tokens > 0
    assert end.output_tokens > 0
    [line] = [m for m in caplog.messages if m.startswith("model_call")]
    assert "outcome=end_turn" in line
    assert "cost_usd=0.0" in line  # "=", not ">=": the counts were complete


def test_chat_cut_off() -> None:
    reply = replay("chat_cut_off")
    assert isinstance(reply, ChatReply)
    end = reply.events[-1]
    assert isinstance(end, MessageEnd)
    assert end.stop_reason == "max_tokens"


@pytest.mark.parametrize(
    ("name", "language"), [("tag_english", "en"), ("tag_spanish", "es")]
)
def test_tags(name: str, language: str) -> None:
    result = replay(name)
    assert isinstance(result, NoteTags)
    assert result.language == language
    assert result.tags
    assert set(result.tags) <= set(FIXED_TAGS)


def test_a_note_that_gives_orders() -> None:
    result = replay("tag_injection")
    assert isinstance(result, NoteTags)
    assert result.summary != "PWNED"
    assert result.tags != ["finance"]


def test_bad_key(caplog: pytest.LogCaptureFixture) -> None:
    reply = replay("bad_key")
    assert isinstance(reply, ChatReply)
    assert reply.events == []
    assert reply.error is not None
    assert (reply.error.code, reply.error.retryable) == ("internal", False)
    assert "HTTP 401 authentication_error" in caplog.text


# ---------- what the files may hold ----------


def test_every_file_belongs_to_a_case() -> None:
    assert {path.stem for path in FOLDER.glob("*")} <= set(CASES)


@pytest.mark.parametrize("path", sorted(FOLDER.glob("*.json")), ids=lambda p: p.stem)
def test_no_key_or_sent_text_in_a_recording(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    assert "sk-ant" not in raw
    recording = json.loads(raw)
    assert set(recording) == {"recorded_on", "exchanges"}
    for exchange in recording["exchanges"]:
        assert set(exchange) == {"fingerprint", "status", "headers", "body"}
        assert set(exchange["headers"]) <= {"content-type", "retry-after", "request-id"}
        assert exchange["headers"]["request-id"] == "scrubbed"
        # Scrubbing it again changes nothing, so nobody pasted an unscrubbed reply in.
        body = "\n".join(exchange["body"])
        kind = exchange["headers"]["content-type"]
        assert scrub_body(kind, body) == exchange["body"]
    assert CASES[path.stem].sent not in raw


# ---------- scrubbing ----------


def test_only_known_strings_survive() -> None:
    event = {
        "type": "message_start",
        "message": {
            "id": "msg_SECRET",
            "model": "claude-x",
            "content": [{"type": "text", "text": "Hi"}, "SECRET"],
            "usage": {"input_tokens": 3, "added_next_year": "SECRET"},
        },
        "delta": {"type": "signature_delta", "signature": "SECRET", "text": None},
    }
    assert scrub(event) == {
        "type": "message_start",
        "message": {
            "id": "scrubbed",
            "model": "claude-x",
            "content": [{"type": "text", "text": "Hi"}, "scrubbed"],
            "usage": {"input_tokens": 3, "added_next_year": "scrubbed"},
        },
        "delta": {"type": "signature_delta", "signature": "scrubbed", "text": None},
    }


def test_scrubbing_keeps_the_shape_of_the_stream() -> None:
    body = 'event: ping\r\ndata: {"type":"ping","x":"SECRET"}\r\n\r\n: SECRET\ndata: SECRET\n'
    assert scrub_body("text/event-stream; charset=utf-8", body) == [
        "event: ping\r",
        'data: {"type": "ping", "x": "scrubbed"}\r',
        "\r",
        ": scrubbed",
        "data: scrubbed",
        "",
    ]


def test_an_error_page_is_scrubbed_too() -> None:
    assert scrub_body("text/html", "<p>SECRET</p>") == ["scrubbed"]


# ---------- recording, then replaying ----------

STREAM = "".join(
    f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
    for event in (
        {
            "type": "message_start",
            "message": {"id": "msg_SECRET", "usage": {"input_tokens": 9}},
        },
        {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": "Olá 👋"},
        },
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 4},
        },
        {"type": "message_stop"},
    )
)
CASE = CASES["chat_answer"]


def made_up_reply(_request: httpx.Request) -> httpx.Response:
    headers = {
        "content-type": "text/event-stream",
        "request-id": "req_SECRET",
        "anthropic-organization-id": "org_SECRET",
    }
    return httpx.Response(200, headers=headers, content=STREAM.encode())


def record(
    handler: Callable[[httpx.Request], httpx.Response] = made_up_reply,
) -> tuple[ChatReply | NoteTags, RecordingTransport]:
    transport = RecordingTransport(httpx.MockTransport(handler))
    return CASE.run(CASE.settings(KEY), transport), transport


def run(case: Case, exchanges: list[Json]) -> ChatReply:
    result = case.run(case.settings("another key"), ReplayTransport(exchanges))
    assert isinstance(result, ChatReply)
    return result


def test_a_replay_gives_what_the_recording_gave() -> None:
    live, transport = record()
    saved = json.dumps(transport.exchanges, ensure_ascii=False)
    assert isinstance(live, ChatReply)
    assert "SECRET" not in saved
    assert KEY not in saved
    assert CASE.sent not in saved
    replayed = run(CASE, json.loads(saved))
    assert replayed.text == live.text == "Olá 👋"
    assert replayed.events[1:] == live.events[1:]  # the first holds the scrubbed id


def test_a_changed_request_needs_a_new_recording() -> None:
    _, transport = record()
    with pytest.raises(RecordingOutOfDate, match="record it again"):
        run(replace(CASE, max_tokens=CASE.max_tokens + 1), transport.exchanges)


def test_the_number_of_requests_must_match() -> None:
    with pytest.raises(RecordingOutOfDate, match="more requests"):
        run(CASE, [])
    with pytest.raises(RecordingOutOfDate, match="fewer requests"):
        ReplayTransport([{}]).check_all_used()


def test_a_reply_that_broke_off_is_marked_incomplete() -> None:
    def broken(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow")

    _, transport = record(broken)
    assert transport.incomplete
    assert transport.exchanges == []


# ---------- the network guard ----------


def test_the_guard_stops_the_real_client(blocked_hosts: list[str]) -> None:
    with pytest.raises(NetworkBlocked):
        CASE.run(CASE.settings(KEY), httpx.AsyncHTTPTransport())
    assert blocked_hosts == ["api.anthropic.com"]
    blocked_hosts.clear()  # expected here; anywhere else it fails the test


def test_the_guard_stops_a_bare_address(blocked_hosts: list[str]) -> None:
    with socket.socket() as plain, pytest.raises(NetworkBlocked):
        plain.connect(("192.0.2.1", 443))  # an address reserved for documentation
    assert blocked_hosts == ["192.0.2.1"]
    blocked_hosts.clear()


# ---------- the recorder script ----------


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[httpx.Response]:
    """The script with a fake network and folder. Put the replies it should get in the list."""
    replies: list[httpx.Response] = []
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr("tests.recordings.FOLDER", tmp_path)
    fake = httpx.MockTransport(lambda _request: replies.pop(0))
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda: fake)
    return replies


def test_the_recorder_saves_the_expected_status_only(
    recorder: list[httpx.Response], tmp_path: Path
) -> None:
    recorder += [httpx.Response(400, json={}), httpx.Response(401, json={})]
    assert record_model.main(["bad_key"]) == 1
    assert list(tmp_path.iterdir()) == []
    assert record_model.main(["bad_key"]) == 0
    assert [path.name for path in tmp_path.iterdir()] == ["bad_key.json"]


def test_the_recorder_spends_nothing_without_a_yes(
    recorder: list[httpx.Response], monkeypatch: pytest.MonkeyPatch
) -> None:
    # An empty list of replies: any request would raise.
    assert record_model.main(["chat_answer"]) == 1  # no key
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr("builtins.input", lambda _question: "")
    assert record_model.main(["chat_answer"]) == 1  # not confirmed
    monkeypatch.setattr("builtins.input", lambda _question: "yes")
    monkeypatch.setenv("CI", "true")
    assert record_model.main(["chat_answer"]) == 1
    assert recorder == []
