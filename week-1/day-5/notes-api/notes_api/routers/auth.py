"""Routes under /auth: register and log in. Both are public (no token needed)."""

from typing import Annotated

from fastapi import APIRouter, Depends

from notes_api.deps import body_of, get_auth_service
from notes_api.errors import APIError
from notes_api.routers.openapi import json_body_docs
from notes_api.schemas import LoginIn, MessageOut, RegisterIn, TokenOut
from notes_api.security import ACCESS_TOKEN_LIFETIME
from notes_api.services import AuthService, InvalidCredentialsError
from notes_api.store import UsernameTakenError

router = APIRouter(prefix="/auth")

Auth = Annotated[AuthService, Depends(get_auth_service)]

# One message whether or not the email was already registered (threat model D7).
REGISTER_MESSAGE = (
    "If this email can be registered, the account is ready. Log in to continue."
)


@router.post(
    "/register",
    status_code=202,
    response_model=MessageOut,
    openapi_extra=json_body_docs(RegisterIn),
)
def register(
    payload: Annotated[RegisterIn, Depends(body_of(RegisterIn))], auth: Auth
) -> MessageOut:
    try:
        auth.register(
            email=payload.email, username=payload.username, password=payload.password
        )
    except UsernameTakenError:
        raise APIError(
            409,
            "username_taken",
            f"The username {payload.username!r} is already taken.",
        ) from None
    return MessageOut(message=REGISTER_MESSAGE)


@router.post(
    "/login",
    response_model=TokenOut,
    openapi_extra=json_body_docs(LoginIn),
)
def login(
    payload: Annotated[LoginIn, Depends(body_of(LoginIn))], auth: Auth
) -> TokenOut:
    try:
        token = auth.login(email=payload.email, password=payload.password)
    except InvalidCredentialsError:
        # Same status, code and message for "no such email" and "wrong password" (row 5).
        raise APIError(
            401, "invalid_credentials", "The email or password is incorrect."
        ) from None
    return TokenOut(
        access_token=token,
        expires_in=int(ACCESS_TOKEN_LIFETIME.total_seconds()),
    )
