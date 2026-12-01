import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from notes_api.schemas import NoteCreate, NoteOut, NoteUpdate, UserCreate
from pydantic import ValidationError

# ---------- NoteCreate ----------


def test_minimal_note_gets_defaults() -> None:
    note = NoteCreate.model_validate({"title": "t"})
    assert (note.body, note.tags) == ("", [])


@pytest.mark.parametrize(
    "data",
    [
        {},  # missing title
        {"title": ""},  # too short
        {"title": "x" * 76},  # too long
        {"title": "   "},  # whitespace-only
        {"title": 123},  # wrong type: NOT coerced to "123"
        {"title": "t", "body": "x" * 301},  # body too long
        {"title": "t", "tags": "work"},  # tags must be a list
        {"title": "t", "tags": [f"t{i}" for i in range(11)]},  # more than 10 tags
        {"title": "t", "tags": [""]},  # empty tag
        {"title": "t", "tags": ["  "]},  # whitespace-only tag
        {"title": "t", "tags": ["x" * 31]},  # tag too long
        {"title": "t", "tags": [1]},  # tag of the wrong type
        {"title": "t", "author": "someone"},  # unknown field (can't set the author!)
        {"title": "t", "id": str(uuid.uuid4())},  # unknown field
    ],
)
def test_note_create_rejects(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        NoteCreate.model_validate(data)


def test_boundary_lengths_are_accepted() -> None:
    NoteCreate.model_validate(
        {"title": "x" * 75, "body": "y" * 300, "tags": [f"{i}" * 30 for i in range(10)]}
    )


def test_tags_lowercased_and_deduplicated_keeping_first_position() -> None:
    note = NoteCreate.model_validate(
        {"title": "t", "tags": ["Shopping", "home", "shopping"]}
    )
    assert note.tags == ["shopping", "home"]


def test_malformed_json_is_a_validation_error() -> None:
    with pytest.raises(ValidationError):
        NoteCreate.model_validate_json('{"title": ')


# ---------- NoteUpdate ----------


def test_update_empty_body_is_valid_and_sets_nothing() -> None:
    update = NoteUpdate.model_validate({})
    assert update.model_fields_set == set()


def test_update_partial() -> None:
    update = NoteUpdate.model_validate({"tags": []})
    assert update.model_fields_set == {"tags"}
    assert update.tags == []


@pytest.mark.parametrize(
    "data",
    [
        {"title": None},
        {"title": "  "},
        {"body": "x" * 301},
        {"colour": "red"},
        {"tags": None},
    ],
)
def test_update_rejects(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        NoteUpdate.model_validate(data)


# ---------- UserCreate ----------


@pytest.mark.parametrize(
    ("given", "stored"),
    [("rishab", "rishab"), ("Rishab_99", "rishab_99"), ("abc", "abc")],
)
def test_username_valid_and_lowercased(given: str, stored: str) -> None:
    assert UserCreate.model_validate({"username": given}).username == stored


@pytest.mark.parametrize(
    "username", ["ab", "x" * 21, "has space", "dash-name", "émile", 42, ""]
)
def test_username_invalid(username: object) -> None:
    with pytest.raises(ValidationError):
        UserCreate.model_validate({"username": username})


# ---------- output ----------


def test_timestamps_serialised_in_contract_format() -> None:
    when = datetime(2026, 11, 28, 10, 15, 0, tzinfo=UTC)
    out = NoteOut(
        id=uuid.uuid4(),
        author="rishab",
        title="t",
        body="",
        tags=[],
        created_at=when,
        updated_at=when,
    )
    dumped = out.model_dump(mode="json")
    assert dumped["created_at"] == "2026-11-28T10:15:00Z"
    assert "user_id" not in dumped


def test_timestamps_in_other_time_zones_are_converted_to_utc() -> None:
    """Postgres may hand back IST times; the 'Z' must still be true."""
    ist = timezone(timedelta(hours=5, minutes=30))
    when = datetime(2026, 11, 28, 15, 45, 0, tzinfo=ist)  # = 10:15 UTC
    out = NoteOut(
        id=uuid.uuid4(),
        author="rishab",
        title="t",
        body="",
        tags=[],
        created_at=when,
        updated_at=when,
    )
    assert out.model_dump(mode="json")["created_at"] == "2026-11-28T10:15:00Z"
