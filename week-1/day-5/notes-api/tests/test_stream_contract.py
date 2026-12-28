"""notes_api/stream_contract.py is a copy. The original's exported schema decides if it still matches."""

import json
from pathlib import Path

from notes_api.stream_contract import stream_event_adapter

EXPORTED = (
    Path(__file__).resolve().parents[4]
    / "week-3"
    / "day-2"
    / "stream_contract.schema.json"
)


def test_the_copy_matches_the_original() -> None:
    original = json.loads(EXPORTED.read_text(encoding="utf-8"))
    assert stream_event_adapter.json_schema(mode="serialization") == original
