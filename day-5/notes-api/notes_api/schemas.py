"""Pydantic models: what may come IN (validated) and what goes OUT (the response shapes).

Every field rule here comes from CONTRACT.md sections 1 and 6.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    model_validator,
)

# ---------- reusable field rules ----------


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank or whitespace-only")
    return value


def _lowercase(value: object) -> object:
    # runs BEFORE type checking, so it must accept anything; non-strings are left for the type check to reject
    return value.lower() if isinstance(value, str) else value


def _normalise_tags(tags: list[str]) -> list[str]:
    lowered = [t.lower() for t in tags]
    # dict keys keep first-seen order and drop repeats
    return list(dict.fromkeys(lowered))


Title = Annotated[str, Field(min_length=1, max_length=75), AfterValidator(_not_blank)]
Body = Annotated[str, Field(max_length=300)]
Tag = Annotated[str, Field(min_length=1, max_length=30), AfterValidator(_not_blank)]
Tags = Annotated[list[Tag], Field(max_length=10), AfterValidator(_normalise_tags)]
Username = Annotated[
    str,
    BeforeValidator(_lowercase),
    Field(pattern=r"^[a-z0-9_]{3,20}$"),
]
# The contract's timestamp format: "2026-11-28T10:15:00Z".
# Convert to UTC FIRST: Postgres returns timestamps in the database session's time zone,
# and writing "10:15+05:30" as "10:15:00Z" would be 5.5 hours wrong.
Timestamp = Annotated[
    datetime,
    PlainSerializer(
        lambda dt: dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), return_type=str
    ),
]


class _StrictInput(BaseModel):
    # extra="forbid": unknown fields -> 422.  strict=True: no type coercion, e.g. 123 is NOT turned into "123".
    model_config = ConfigDict(extra="forbid", strict=True)


# ---------- input ----------


class UserCreate(_StrictInput):
    username: Username


class NoteCreate(_StrictInput):
    title: Title
    body: Body = ""
    tags: Tags = []


class NoteUpdate(_StrictInput):
    # Every field optional. None means "not sent". Sending an explicit null is rejected (see the validator below).
    title: Title | None = None
    body: Body | None = None
    tags: Tags | None = None

    @model_validator(mode="after")
    def _no_explicit_nulls(self) -> "NoteUpdate":
        for name in self.model_fields_set:  # the fields the client actually sent
            if getattr(self, name) is None:
                raise ValueError(f"{name} may not be null")
        return self


# ---------- output ----------


class UserOut(BaseModel):
    id: uuid.UUID
    username: str
    created_at: Timestamp


class NoteOut(BaseModel):
    id: uuid.UUID
    author: str
    title: str
    body: str
    tags: list[str]
    created_at: Timestamp
    updated_at: Timestamp


class NoteList(BaseModel):
    items: list[NoteOut]
    offset: int
    limit: int
    total: int
