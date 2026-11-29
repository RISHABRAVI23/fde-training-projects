"""Dependencies: the stores, the caller's identity (401) and the validated JSON body (422).

Why the body is read by a dependency instead of a normal FastAPI body parameter:
FastAPI parses JSON *before* running dependencies, so "no X-User-Id + broken JSON" would give 422.
The contract says 401 must win. Reading the body in a dependency that depends on current_user
means validation can only happen after authentication succeeded.
"""

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, TypeVar

from fastapi import Depends, Header, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError

from notes_api.errors import APIError
from notes_api.store import NoteStore, User, UserStore

MAX_BODY_BYTES = 4096

Model = TypeVar("Model", bound=BaseModel)

# ---------- stores (tests replace these with app.dependency_overrides) ----------

_users = UserStore()
_notes = NoteStore()


def get_user_store() -> UserStore:
    return _users


def get_note_store() -> NoteStore:
    return _notes


# ---------- identity ----------


def current_user(
    users: Annotated[UserStore, Depends(get_user_store)],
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
