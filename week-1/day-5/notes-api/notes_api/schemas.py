"""Pydantic models: what may come IN (validated) and what goes OUT (the response shapes).

Every field rule here comes from CONTRACT.md sections 1 and 6.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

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


def _email_shape(value: str) -> str:
    # Deliberately simple: the only real proof an address works is a link the user clicks.
    local, at, domain = value.partition("@")
    if not at or not local or not domain or "@" in domain:
        raise ValueError("must contain exactly one @ with text on both sides")
    if any(ch.isspace() for ch in value):
        raise ValueError("must not contain spaces")
    return value


Email = Annotated[
    str,
    BeforeValidator(_lowercase),
    Field(max_length=254),
    AfterValidator(_email_shape),
]
# Length-based policy (NIST): no composition rules. The max stops huge inputs burning Argon2 time.
NewPassword = Annotated[str, Field(min_length=8, max_length=128)]
# Login checks only the max: a too-short password should just fail like any wrong one (401).
LoginPassword = Annotated[str, Field(min_length=1, max_length=128)]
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


class RegisterIn(_StrictInput):
    email: Email
    username: Username
    password: NewPassword


class LoginIn(_StrictInput):
    email: Email
    password: LoginPassword


class PasswordResetRequestIn(_StrictInput):
    email: Email


class PasswordResetConfirmIn(_StrictInput):
    # real tokens are 43 characters; the cap only stops huge inputs
    token: Annotated[str, Field(min_length=1, max_length=128)]
    new_password: NewPassword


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


class ShareIn(_StrictInput):
    role: Literal["viewer", "editor"]


# ---------- output ----------


class MessageOut(BaseModel):
    message: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds


class NoteOut(BaseModel):
    id: uuid.UUID
    author: str
    title: str
    body: str
    tags: list[str]
    created_at: Timestamp
    updated_at: Timestamp


class NoteAiOut(BaseModel):
    """Written by a model: it may be wrong. PLAIN TEXT, not HTML."""

    tags: list[str]
    summary: str
    language: str


class NoteDetail(NoteOut):
    """One note. `ai` is null for anyone but the owner, and until a model has read this text."""

    ai: NoteAiOut | None


class NoteListItem(NoteOut):
    """A note in a list. With ?q= it also has `snippet`: an excerpt with the matched words wrapped
    in « ». PLAIN TEXT, not HTML: show it as text (or escape it first, then style the « »).
    Without ?q= the key is left out entirely (the list route drops None fields)."""

    snippet: str | None = None


class NoteList(BaseModel):
    items: list[NoteListItem]
    offset: int
    limit: int
    total: int


class ShareOut(BaseModel):
    username: str
    role: Literal["viewer", "editor"]


class ShareList(BaseModel):
    items: list[ShareOut]


class ExportOut(BaseModel):
    """An export request. `download_url` appears only when status is "done"."""

    id: uuid.UUID
    status: Literal["queued", "running", "done", "failed"]
    created_at: Timestamp
    finished_at: Timestamp | None
    download_url: str | None


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: Annotated[
        str, Field(min_length=1, max_length=2000), AfterValidator(_not_blank)
    ]
