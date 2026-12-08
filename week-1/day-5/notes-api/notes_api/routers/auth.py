"""Routes under /auth: register, log in, refresh, log out, log out everywhere.

The refresh token travels ONLY in an HttpOnly cookie, never in a response body
(why: docs/decisions/0001-token-storage.md).
"""

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Response

from notes_api.deps import body_of, current_user, get_auth_service
from notes_api.errors import APIError, error_response
from notes_api.routers.openapi import json_body_docs
from notes_api.schemas import LoginIn, MessageOut, RegisterIn, TokenOut
from notes_api.security import ACCESS_TOKEN_LIFETIME, REFRESH_TOKEN_LIFETIME
from notes_api.services import (
    AuthService,
    InvalidCredentialsError,
    InvalidRefreshTokenError,
    IssuedTokens,
)
from notes_api.store import User, UsernameTakenError

router = APIRouter(prefix="/auth")

Auth = Annotated[AuthService, Depends(get_auth_service)]
RefreshCookie = Annotated[str | None, Cookie(alias="refresh_token")]

REFRESH_COOKIE = "refresh_token"
COOKIE_PATH = "/auth"  # sent only to the auth routes, never with ordinary API calls

# One message whether or not the email was already registered (threat model D7).
REGISTER_MESSAGE = (
    "If this email can be registered, the account is ready. Log in to continue."
)


def _set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        token,
        max_age=int(REFRESH_TOKEN_LIFETIME.total_seconds()),
        path=COOKIE_PATH,
        httponly=True,  # page scripts can't read it (XSS)
        secure=True,  # HTTPS only (browsers allow it on localhost)
        samesite="strict",  # not sent on requests started by other sites (CSRF)
    )


def _clear_refresh_cookie(response: Response) -> None:
    # must match the path (and flags) it was set with, or the browser keeps the old one
    response.delete_cookie(
        REFRESH_COOKIE, path=COOKIE_PATH, httponly=True, secure=True, samesite="strict"
    )


def _token_out(response: Response, tokens: IssuedTokens) -> TokenOut:
    _set_refresh_cookie(response, tokens.refresh_token)
    return TokenOut(
        access_token=tokens.access_token,
        expires_in=int(ACCESS_TOKEN_LIFETIME.total_seconds()),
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
    payload: Annotated[LoginIn, Depends(body_of(LoginIn))],
    auth: Auth,
    response: Response,
) -> TokenOut:
    try:
        tokens = auth.login(email=payload.email, password=payload.password)
    except InvalidCredentialsError:
        # Same status, code and message for "no such email" and "wrong password" (row 5).
        raise APIError(
            401, "invalid_credentials", "The email or password is incorrect."
        ) from None
    return _token_out(response, tokens)


@router.post("/refresh", response_model=TokenOut)
def refresh(
    auth: Auth, response: Response, refresh_token: RefreshCookie = None
) -> TokenOut | Response:
    try:
        if refresh_token is None:
            raise InvalidRefreshTokenError
        tokens = auth.refresh(refresh_token)
    except InvalidRefreshTokenError:
        # Built here (not raised) so the cookie can be cleared on the error response itself.
        failed = error_response(
            401, "invalid_refresh_token", "Log in again to continue."
        )
        _clear_refresh_cookie(failed)
        return failed
    return _token_out(response, tokens)


@router.post("/logout", status_code=204)
def logout(auth: Auth, refresh_token: RefreshCookie = None) -> Response:
    auth.logout(refresh_token)
    done = Response(status_code=204)
    _clear_refresh_cookie(done)
    return done


@router.post("/logout-all", status_code=204)
def logout_all(auth: Auth, user: Annotated[User, Depends(current_user)]) -> Response:
    auth.logout_everywhere(user)
    done = Response(status_code=204)
    _clear_refresh_cookie(done)
    return done
