"""The stream contract: every event the backend may send to the chat UI.

One reply is always, in this order:
    message_start, then any number of text_delta / tool_call,
    then exactly one of message_end (it worked) or error (it did not).

Run this file to export the JSON Schema that the TypeScript side mirrors:
    python stream_contract.py
"""

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

SCHEMA_PATH = Path(__file__).with_name("stream_contract.schema.json")


class ContractModel(BaseModel):
    # We always send every field, so the exported schema lists them all as required.
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class MessageStart(ContractModel):
    type: Literal["message_start"] = "message_start"
    message_id: str


class TextDelta(ContractModel):
    type: Literal["text_delta"] = "text_delta"
    text: str


class ToolCall(ContractModel):
    type: Literal["tool_call"] = "tool_call"
    name: str
    # Raw JSON text exactly as the model wrote it, so it may be malformed.
    # Whoever runs the tool must parse and validate it first.
    arguments: str


class StreamError(ContractModel):
    type: Literal["error"] = "error"
    code: Literal["rate_limited", "timeout", "upstream_error", "internal"]
    message: str  # safe to show to the user: no exception text
    retryable: bool  # may the user usefully press "Try again"?
    retry_after_seconds: float | None = Field(default=None, ge=0)


class MessageEnd(ContractModel):
    type: Literal["message_end"] = "message_end"
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    # The stream worked, but the ANSWER may still be cut short (max_tokens) or declined (refusal).
    stop_reason: Literal["end_turn", "max_tokens", "refusal", "other"] = "end_turn"


StreamEvent = Annotated[
    MessageStart | TextDelta | ToolCall | StreamError | MessageEnd,
    Field(discriminator="type"),
]

stream_event_adapter: TypeAdapter[StreamEvent] = TypeAdapter(StreamEvent)


def schema_text() -> str:
    # "serialization" describes what we send, not what we accept.
    schema = stream_event_adapter.json_schema(mode="serialization")
    return json.dumps(schema, indent=2) + "\n"


if __name__ == "__main__":
    SCHEMA_PATH.write_text(schema_text(), encoding="utf-8", newline="\n")
    print(f"Wrote {SCHEMA_PATH.name}")
