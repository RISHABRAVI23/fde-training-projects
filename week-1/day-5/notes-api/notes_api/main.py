"""The FastAPI app: middleware, error handlers and routers. Run with:  uvicorn notes_api.main:app --reload

JWT_SECRET (at least 32 characters), DATABASE_URL, REDIS_URL and EXPORT_DIR must be set, or the app
refuses to start.
"""

import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import OperationalError
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from notes_api import request_id
from notes_api.db import database_url
from notes_api.deps import MAX_BODY_BYTES, close_model_client
from notes_api.errors import (
    APIError,
    error_response,
    handle_api_error,
    handle_database_unavailable,
    handle_export_gone,
    handle_export_not_found,
    handle_export_not_ready,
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
from notes_api.exports import export_dir
from notes_api.google import load_google_settings
from notes_api.model_settings import load_model_settings, load_tagging_settings
from notes_api.redis_client import redis_url
from notes_api.retry import RetriesExhaustedError
from notes_api.routers import assistant, auth, exports, health, notes
from notes_api.security import load_jwt_secret
from notes_api.services import (
    CannotShareWithOwnerError,
    ExportGoneError,
    ExportNotFoundError,
    ExportNotReadyError,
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
    export_dir()  # also creates the folder, so a bad path fails now, not on someone's download
    load_google_settings()  # optional, but half a configuration is an error
    load_model_settings()  # the same
    load_tagging_settings()
    yield
    await close_model_client()


# The app's own INFO-level logs: admin actions, and (dev only) the "sent" emails.
APP_LOGS = (
    "notes_api.audit",
    "notes_api.mail",
    "notes_api.access",
    "notes_api.assistant",
    "notes_api.model",
    "notes_api.usage",
)

access_log = logging.getLogger("notes_api.access")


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
            handler.setFormatter(logging.Formatter(request_id.LOG_FORMAT))
            log.addHandler(handler)


request_id.install_log_field()
configure_app_logs()

app = FastAPI(title="Notes API", version="1", lifespan=lifespan)

app.add_exception_handler(APIError, handle_api_error)
app.add_exception_handler(NoteNotFoundError, handle_note_not_found)
app.add_exception_handler(VersionConflictError, handle_version_conflict)
app.add_exception_handler(RetriesExhaustedError, handle_retries_exhausted)
app.add_exception_handler(OperationalError, handle_database_unavailable)
app.add_exception_handler(ThrottleUnavailableError, handle_throttle_unavailable)
app.add_exception_handler(ExportNotFoundError, handle_export_not_found)
app.add_exception_handler(ExportNotReadyError, handle_export_not_ready)
app.add_exception_handler(ExportGoneError, handle_export_gone)
app.add_exception_handler(NotAllowedError, handle_not_allowed)
app.add_exception_handler(UserNotFoundError, handle_user_not_found)
app.add_exception_handler(CannotShareWithOwnerError, handle_share_with_owner)
app.add_exception_handler(RequestValidationError, handle_validation_error)
app.add_exception_handler(StarletteHTTPException, handle_http_error)
app.add_exception_handler(Exception, handle_unexpected_error)


# ---------- middleware: request id (outermost), then 413 / 415 ----------


class RequestIdMiddleware:
    """Read X-Request-ID (or make one), keep it for this request's log lines and jobs, and send it
    back in the response. Written as plain ASGI so it also wraps responses made by other middleware
    (the 413 and 415 below)."""

    def __init__(self, inner: ASGIApp) -> None:
        self._inner = inner

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._inner(scope, receive, send)
            return
        rid = request_id.accept_or_new(Headers(scope=scope).get(request_id.HEADER))
        # Not reset afterwards on purpose: every request runs in its own task with its own copy of
        # the context, and the 500 handler (which runs after this middleware has unwound) needs it.
        request_id.set_current(rid)

        started = time.perf_counter()
        status = 500  # what the client gets if the app raises before answering

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                if request_id.HEADER not in headers:
                    headers[request_id.HEADER] = rid
            await send(message)

        try:
            await self._inner(scope, receive, send_with_id)
        finally:
            _log_request(scope, status, time.perf_counter() - started)


def _log_request(scope: Scope, status: int, seconds: float) -> None:
    """Our own access line, because uvicorn's has no request id.

    Path only, never the query string (Google's callback carries a code there), and re-encoded so a
    %0A in the URL cannot start a fake log line. Health checks are skipped: they arrive every few
    seconds and would bury everything else.
    """
    path = scope["path"]
    if path.startswith("/health/"):
        return
    access_log.info(
        "%s %s %d %.0fms", scope["method"], quote(path), status, seconds * 1000
    )


# ---------- middleware: 413 / 415, checked before routing and before auth ----------


def _is_api_path(path: str) -> bool:
    return path == "/notes" or path.startswith(("/notes/", "/auth/", "/assistant/"))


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


# Added AFTER request_checks on purpose: the last middleware added is the outermost, so the id is
# set before request_checks runs and is on its 413 / 415 responses too.
app.add_middleware(RequestIdMiddleware)

# ---------- routes ----------

app.include_router(auth.router)
app.include_router(notes.router)
app.include_router(exports.router)
app.include_router(assistant.router)
app.include_router(health.router)
