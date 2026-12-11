"""The FastAPI app: middleware, error handlers and routers. Run with:  uvicorn notes_api.main:app --reload

JWT_SECRET (at least 32 characters), DATABASE_URL and REDIS_URL must be set, or the app
refuses to start.
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from notes_api.db import database_url
from notes_api.deps import MAX_BODY_BYTES
from notes_api.errors import (
    APIError,
    error_response,
    handle_api_error,
    handle_http_error,
    handle_not_allowed,
    handle_note_not_found,
    handle_retries_exhausted,
    handle_share_with_owner,
    handle_throttle_unavailable,
    handle_unexpected_error,
    handle_user_not_found,
    handle_validation_error,
    handle_version_conflict,
)
from notes_api.google import load_google_settings
from notes_api.redis_client import redis_url
from notes_api.retry import RetriesExhaustedError
from notes_api.routers import auth, notes
from notes_api.security import load_jwt_secret
from notes_api.services import (
    CannotShareWithOwnerError,
    NotAllowedError,
    NoteNotFoundError,
    UserNotFoundError,
)
from notes_api.store import VersionConflictError
from notes_api.throttle import ThrottleUnavailableError


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # Fail at STARTUP, loudly, rather than on the first login (or worse, with a default secret).
    load_jwt_secret()
    database_url()
    redis_url()
    load_google_settings()  # optional, but half a configuration is an error
    yield


# The app's own INFO-level logs: admin actions, and (dev only) the "sent" emails.
APP_LOGS = ("notes_api.audit", "notes_api.mail")


def configure_app_logs() -> None:
    """Make the app's INFO lines actually appear.

    Python's default level is WARNING and uvicorn only configures its own loggers, so
    without this, audit.info(...) and the dev reset links would be silently dropped.
    """
    for name in APP_LOGS:
        log = logging.getLogger(name)
        log.setLevel(logging.INFO)
        # importing twice (tests, --reload) must not double every line
        if not log.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
            )
            log.addHandler(handler)


configure_app_logs()

app = FastAPI(title="Notes API", version="1", lifespan=lifespan)

app.add_exception_handler(APIError, handle_api_error)
app.add_exception_handler(NoteNotFoundError, handle_note_not_found)
app.add_exception_handler(VersionConflictError, handle_version_conflict)
app.add_exception_handler(RetriesExhaustedError, handle_retries_exhausted)
app.add_exception_handler(ThrottleUnavailableError, handle_throttle_unavailable)
app.add_exception_handler(NotAllowedError, handle_not_allowed)
app.add_exception_handler(UserNotFoundError, handle_user_not_found)
app.add_exception_handler(CannotShareWithOwnerError, handle_share_with_owner)
app.add_exception_handler(RequestValidationError, handle_validation_error)
app.add_exception_handler(StarletteHTTPException, handle_http_error)
app.add_exception_handler(Exception, handle_unexpected_error)


# ---------- middleware: 413 / 415, checked before routing and before auth ----------


def _is_api_path(path: str) -> bool:
    return path == "/notes" or path.startswith(("/notes/", "/auth/"))


@app.middleware("http")
async def request_checks(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if request.method in {"POST", "PUT", "PATCH"} and _is_api_path(request.url.path):
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            return error_response(
                413,
                "payload_too_large",
                f"Request body is over {MAX_BODY_BYTES} bytes.",
            )
        media_type = (
            request.headers.get("content-type", "").split(";")[0].strip().lower()
        )
        if media_type != "application/json":
            return error_response(
                415, "unsupported_media_type", "Content-Type must be application/json."
            )
    return await call_next(request)


# ---------- routes ----------

app.include_router(auth.router)
app.include_router(notes.router)
