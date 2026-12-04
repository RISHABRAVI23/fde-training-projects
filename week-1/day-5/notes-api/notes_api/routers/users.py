"""Routes under /users."""

from typing import Annotated

from fastapi import APIRouter, Depends

from notes_api.deps import body_of, get_user_store
from notes_api.errors import APIError
from notes_api.routers.openapi import json_body_docs
from notes_api.schemas import UserCreate, UserOut
from notes_api.store import UsernameTakenError, UserRepo

router = APIRouter()

Users = Annotated[UserRepo, Depends(get_user_store)]


@router.post(
    "/users",
    status_code=201,
    response_model=UserOut,
    openapi_extra=json_body_docs(UserCreate),
)
def create_user(
    payload: Annotated[UserCreate, Depends(body_of(UserCreate))], users: Users
) -> UserOut:
    try:
        user = users.create(payload.username)
    except UsernameTakenError:
        raise APIError(
            409,
            "username_taken",
            f"The username {payload.username!r} is already taken.",
        ) from None
    return UserOut(id=user.id, username=user.username, created_at=user.created_at)
