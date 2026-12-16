"""Routes under /auth: register, log in, refresh, log out, log out everywhere, reset password,
and sign in with Google.

The refresh token travels ONLY in an HttpOnly cookie, never in a response body
(why: docs/decisions/0001-token-storage.md).
"""

import hmac
import math
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Request, Response
from fastapi.responses import RedirectResponse

from notes_api.deps import (
    body_of,
    current_user,
    get_app_base_url,
    get_auth_service,
    get_google_client,
    require_google_settings,
)
from notes_api.errors import APIError, error_response
from notes_api.google import GoogleClient, GoogleLoginError, GoogleSettings, start_login
from notes_api.routers.openapi import json_body_docs
from notes_api.schemas import (
    LoginIn,
    MessageOut,
    PasswordResetConfirmIn,
    PasswordResetRequestIn,
    RegisterIn,
    TokenOut,
)
from notes_api.security import ACCESS_TOKEN_LIFETIME, REFRESH_TOKEN_LIFETIME
from notes_api.services import (
    AccountExistsError,
    AuthService,
    InvalidCredentialsError,
    InvalidRefreshTokenError,
    InvalidResetTokenError,
    IssuedTokens,
)
from notes_api.store import User, UsernameTakenError
from notes_api.throttle import TooManyAttemptsError

router = APIRouter(prefix="/auth")

Auth = Annotated[AuthService, Depends(get_auth_service)]
RefreshCookie = Annotated[str | None, Cookie(alias="refresh_token")]

REFRESH_COOKIE = "refresh_token"
COOKIE_PATH = "/auth"  # sent only to the auth routes, never with ordinary API calls

# One message whether or not an account has this email (row 5).
RESET_REQUEST_MESSAGE = (
    "If an account has this email, a reset link has been sent to it."
)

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


def _client_ip(request: Request) -> str:
    """The address of the TCP connection. X-Forwarded-For is ignored on purpose: any client can
    send it, so trusting it would let an attacker pick a fresh "IP" for every guess.
    Behind a proxy, uvicorn itself rewrites request.client from X-Forwarded-For, but ONLY when the
    connection comes from an address in FORWARDED_ALLOW_IPS (compose.yaml sets it to Caddy's address).
    So this function stays simple and the trust decision lives in one place: that setting."""
    return request.client.host if request.client else "unknown"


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
    request: Request,
    response: Response,
) -> TokenOut | Response:
    try:
        tokens = auth.login(
            email=payload.email, password=payload.password, ip=_client_ip(request)
        )
    except TooManyAttemptsError as e:
        seconds = math.ceil(e.retry_after.total_seconds())  # whole seconds, rounded UP
        return error_response(
            429,
            "too_many_attempts",
            "Too many failed logins. Try again later.",
            headers={"Retry-After": str(seconds)},
        )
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


# ---------- password reset ----------


@router.post(
    "/password-reset/request",
    status_code=202,
    response_model=MessageOut,
    openapi_extra=json_body_docs(PasswordResetRequestIn),
)
def request_password_reset(
    payload: Annotated[
        PasswordResetRequestIn, Depends(body_of(PasswordResetRequestIn))
    ],
    auth: Auth,
) -> MessageOut:
    auth.request_password_reset(payload.email)
    return MessageOut(message=RESET_REQUEST_MESSAGE)  # the same, whatever happened


@router.post(
    "/password-reset/confirm",
    status_code=204,
    openapi_extra=json_body_docs(PasswordResetConfirmIn),
)
def confirm_password_reset(
    payload: Annotated[
        PasswordResetConfirmIn, Depends(body_of(PasswordResetConfirmIn))
    ],
    auth: Auth,
) -> Response:
    try:
        auth.reset_password(payload.token, payload.new_password)
    except InvalidResetTokenError:
        raise APIError(
            400,
            "invalid_reset_token",
            "This reset link is invalid, used or expired. Request a new one.",
        ) from None
    done = Response(status_code=204)
    _clear_refresh_cookie(done)  # this device's session was revoked too
    return done


# ---------- sign in with Google (threat model row 11) ----------

GOOGLE_FLOW_COOKIE = "google_login"
GOOGLE_FLOW_PATH = "/auth/google"  # sent back only to these two routes
GOOGLE_FLOW_SECONDS = 600  # time allowed to finish signing in at Google


def _clear_google_flow_cookie(response: Response) -> None:
    response.delete_cookie(
        GOOGLE_FLOW_COOKIE,
        path=GOOGLE_FLOW_PATH,
        httponly=True,
        secure=True,
        samesite="lax",
    )


def _read_google_flow_cookie(value: str | None) -> tuple[str, str, str] | None:
    """(state, code_verifier, nonce). The values are URL-safe base64, which has no dots."""
    parts = (value or "").split(".")
    if len(parts) != 3 or not all(parts):
        return None
    return parts[0], parts[1], parts[2]


@router.get("/google/start", status_code=302, response_class=RedirectResponse)
def google_start(
    settings: Annotated[GoogleSettings, Depends(require_google_settings)],
) -> Response:
    """Send the browser to Google's sign-in page.

    What the callback will need (state, PKCE verifier, nonce) is kept in a short-lived
    HttpOnly cookie in THIS browser: a callback that arrives in a different browser (an
    attacker's link) finds no matching state and is refused (login CSRF).
    """
    start = start_login(settings)
    response = RedirectResponse(start.url, status_code=302)
    response.set_cookie(
        GOOGLE_FLOW_COOKIE,
        f"{start.state}.{start.code_verifier}.{start.nonce}",
        max_age=GOOGLE_FLOW_SECONDS,
        path=GOOGLE_FLOW_PATH,
        httponly=True,
        secure=True,
        # Lax, not Strict: the callback is a top-level navigation coming FROM google.com,
        # and a Strict cookie would not be sent with it.
        samesite="lax",
    )
    return response


@router.get("/google/callback", status_code=302, response_class=RedirectResponse)
def google_callback(
    auth: Auth,
    google: Annotated[GoogleClient, Depends(get_google_client)],
    base_url: Annotated[str, Depends(get_app_base_url)],
    code: str | None = None,
    state: str | None = None,
    flow: Annotated[str | None, Cookie(alias=GOOGLE_FLOW_COOKIE)] = None,
) -> Response:
    """Google sends the browser back here with a one-time code.

    Success: the refresh cookie is set and the browser goes to the app (a FIXED address,
    never one taken from the request). The app then calls POST /auth/refresh for an access
    token, so no token ever appears in a URL. Every outcome clears the flow cookie: one use.
    """
    response = _finish_google_login(auth, google, base_url, code, state, flow)
    _clear_google_flow_cookie(response)
    return response


def _finish_google_login(
    auth: AuthService,
    google: GoogleClient,
    base_url: str,
    code: str | None,
    state: str | None,
    flow: str | None,
) -> Response:
    saved = _read_google_flow_cookie(flow)
    # bytes, because compare_digest refuses non-ASCII str (and state comes from the URL)
    if (
        saved is None
        or state is None
        or not hmac.compare_digest(state.encode(), saved[0].encode())
    ):
        return error_response(
            400,
            "invalid_oauth_state",
            "This sign-in attempt is invalid or has expired. Start again.",
        )
    _, code_verifier, nonce = saved
    if code is None:  # e.g. the person pressed Cancel at Google (?error=access_denied)
        return error_response(
            400, "google_login_failed", "Signing in with Google did not complete."
        )
    try:
        identity = google.finish_login(
            code=code, code_verifier=code_verifier, nonce=nonce
        )
        tokens = auth.login_with_google(subject=identity.subject, email=identity.email)
    except GoogleLoginError:
        return error_response(
            400, "google_login_failed", "Signing in with Google did not complete."
        )
    except AccountExistsError:
        return error_response(
            409,
            "account_exists",
            "An account with this email already exists. Log in with your password.",
        )
    done = RedirectResponse(base_url, status_code=302)
    _set_refresh_cookie(done, tokens.refresh_token)
    return done
