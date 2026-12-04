"""Dependencies: the database session, the stores, the caller's identity (401) and the validated JSON body (422).

Why the body is read by a dependency instead of a normal FastAPI body parameter:
FastAPI parses JSON *before* running dependencies, so "no X-User-Id + broken JSON" would give 422.
The contract says 401 must win. Reading the body in a dependency that depends on current_user
means validation can only happen after authentication succeeded.
"""

import uuid
from collections.abc import Awaitable, Callable, Iterator
from functools import cache
from typing import Annotated, TypeVar

from fastapi import Depends, Header, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from notes_api.db import make_engine, make_session_factory
from notes_api.errors import APIError
from notes_api.services import NoteService
from notes_api.store import NoteRepo, User, UserRepo
from notes_api.store_pg import PgNoteStore, PgUserStore

MAX_BODY_BYTES = 4096

Model = TypeVar("Model", bound=BaseModel)

# ---------- database session and stores (tests replace these with app.dependency_overrides) ----------


@cache  # create the engine (and its connection pool) once, on first use, not at import time
def get_session_factory() -> sessionmaker:  # type: ignore[type-arg]
    return make_session_factory(make_engine())


def get_session() -> Iterator[Session]:
    """One session per request. FastAPI caches it, so every store in a request shares it.

    The stores commit their own writes; closing the session returns the connection to the pool
    (and rolls back anything left uncommitted, e.g. after an error).
    """
    with get_session_factory()() as session:
        yield session


def get_user_store(session: Annotated[Session, Depends(get_session)]) -> UserRepo:
    return PgUserStore(session)


def get_note_store(session: Annotated[Session, Depends(get_session)]) -> NoteRepo:
    return PgNoteStore(session)


def get_note_service(
    notes: Annotated[NoteRepo, Depends(get_note_store)],
) -> NoteService:
    return NoteService(notes)


# ---------- identity ----------


def current_user(
    users: Annotated[UserRepo, Depends(get_user_store)],
    # FastAPI turns the name x_user_id into the header name "x-user-id" (headers ignore case)
    x_user_id: Annotated[str | None, Header()] = None,
) -> User:
    if x_user_id is None:
        raise APIError(401, "unauthenticated", "The X-User-Id header is required.")
    try:
        user_id = uuid.UUID(x_user_id)
    except ValueError:
        raise APIError(
            401, "unauthenticated", "X-User-Id is not a valid user id."
        ) from None
    user = users.get(user_id)
    if user is None:
        raise APIError(401, "unauthenticated", "Unknown user.")
    return user


# ---------- the request body ----------


async def _read_and_validate(request: Request, model: type[Model]) -> Model:
    raw = await request.body()
    # second line of defence: the middleware checks the Content-Length header first
    if len(raw) > MAX_BODY_BYTES:
        raise APIError(
            413, "payload_too_large", f"Request body is over {MAX_BODY_BYTES} bytes."
        )
    try:
        return model.model_validate_json(raw)
    except ValidationError as e:
        # Re-raise in FastAPI's format so the same 422 handler formats it. "body" prefix = where the error is.
        errors = [
            {**err, "loc": ("body", *err["loc"])} for err in e.errors(include_url=False)
        ]
        raise RequestValidationError(errors) from None


def body_of(model: type[Model]) -> Callable[[Request], Awaitable[Model]]:
    """A dependency that returns the validated body. No identity needed (POST /users)."""

    async def dependency(request: Request) -> Model:
        return await _read_and_validate(request, model)

    return dependency


def authed_body_of(model: type[Model]) -> Callable[..., Awaitable[Model]]:
    """Like body_of, but only after current_user succeeded (so 401 comes before 422)."""

    async def dependency(
        request: Request, _user: Annotated[User, Depends(current_user)]
    ) -> Model:
        return await _read_and_validate(request, model)

    return dependency
