import json

import pytest
from pydantic import ValidationError
from stream_contract import (
    SCHEMA_PATH,
    MessageEnd,
    MessageStart,
    StreamError,
    TextDelta,
    ToolCall,
    schema_text,
    stream_event_adapter,
)


@pytest.mark.parametrize(
    "event",
    [
        MessageStart(message_id="m1"),
        TextDelta(text=" नमस्ते"),
        ToolCall(name="search_notes", arguments='{"query": "backup"}'),
        StreamError(
            code="rate_limited", message="Busy", retryable=True, retry_after_seconds=2
        ),
        MessageEnd(input_tokens=12, output_tokens=30),
        MessageEnd(input_tokens=12, output_tokens=30, stop_reason="max_tokens"),
    ],
)
def test_event_survives_the_trip_as_json(event):
    received = stream_event_adapter.validate_json(event.model_dump_json())
    assert received == event
    assert type(received) is type(event)


def test_malformed_tool_arguments_can_still_be_carried():
    event = stream_event_adapter.validate_python(
        {"type": "tool_call", "name": "search_notes", "arguments": '{"query": '}
    )
    assert event.arguments == '{"query": '


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "surprise"},  # unknown event
        {"text": "hi"},  # no type
        {"type": "text_delta"},  # missing field
        {"type": "tool_call", "name": "x", "arguments": {"a": 1}},  # not text
        {"type": "message_end", "input_tokens": -1, "output_tokens": 0},
        {
            "type": "message_end",
            "input_tokens": 1,
            "output_tokens": 0,
            "stop_reason": "tired",
        },
        {"type": "error", "code": "oops", "message": "x", "retryable": False},
    ],
)
def test_bad_events_are_rejected(bad):
    with pytest.raises(ValidationError):
        stream_event_adapter.validate_python(bad)


def test_unknown_extra_field_is_ignored():
    event = stream_event_adapter.validate_python(
        {"type": "text_delta", "text": "hi", "added_later": 1}
    )
    assert event == TextDelta(text="hi")


def test_exported_schema_is_up_to_date():
    assert SCHEMA_PATH.read_text(encoding="utf-8") == schema_text()


def test_schema_requires_every_field():
    for model in json.loads(schema_text())["$defs"].values():
        assert set(model["required"]) == set(model["properties"])
