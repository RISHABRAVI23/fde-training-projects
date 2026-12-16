"""One error shape for every failure: {"error": {"code", "message", "details"}} (CONTRACT.md section 3)."""

import logging
from collections.abc import Mapping
from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from notes_api import request_id
from notes_api.retry import RetriesExhaustedError
from notes_api.services import (
    ExportGoneError,
    ExportNotFoundError,
    ExportNotReadyError,
    NoteNotFoundError,
    UserNotFoundError,
)
from notes_api.store import VersionConflictError
from notes_api.throttle import ThrottleUnavailableError

log = logging.getLogger("notes_api.errors")


class APIError(Exception):
    """Raise this anywhere in the app to send a contract-shaped error response."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers = headers


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, str]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "details": details or []}}
    return JSONResponse(status_code=status_code, content=body, headers=headers)


def _field_name(loc: tuple[Any, ...]) -> str:
    """("body", "tags", 2) -> "tags.2";  ("query", "limit") -> "limit";  ("body",) -> "body"."""
    parts = (
        loc[1:]
        if len(loc) > 1 and loc[0] in {"body", "query", "path", "header"}
        else loc
    )
    return ".".join(str(p) for p in parts)


def _problem(error: Mapping[str, Any]) -> str:
    return "required" if error["type"] == "missing" else str(error["msg"])


# ---------- handlers (registered on the app in main.py) ----------


async def handle_api_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, APIError)
    return error_response(exc.status_code, exc.code, exc.message, headers=exc.headers)


async def handle_note_not_found(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, NoteNotFoundError)
    return error_response(404, "note_not_found", f"Note {exc.note_id} does not exist.")


async def handle_export_not_found(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ExportNotFoundError)
    return error_response(
        404, "export_not_found", f"Export {exc.export_id} does not exist."
    )


async def handle_export_not_ready(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ExportNotReadyError)
    if exc.status == "failed":
        return error_response(
            409,
            "export_failed",
            "This export could not be built. Request a new one with POST /exports.",
        )
    return error_response(
        409,
        "export_not_ready",
        f"This export is still {exc.status}. Check GET /exports/<id> and try again shortly.",
        headers={"Retry-After": "5"},
    )


async def handle_export_gone(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ExportGoneError)
    return error_response(
        410,
        "export_gone",
        "This export's file is no longer available. Request a new one.",
    )


async def handle_version_conflict(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, VersionConflictError)
    # Only reached after the permission check, so sending the current ETag leaks nothing.
    return error_response(
        412,
        "precondition_failed",
        "The note changed since you read it. GET it again, re-apply your edit, "
        "and send the new ETag in If-Match.",
        headers={"ETag": f'"{exc.current}"'},
    )


async def handle_retries_exhausted(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RetriesExhaustedError)
    # Not the client's fault and nothing was saved: asking again in a moment is the right move.
    return error_response(
        503,
        "temporarily_unavailable",
        "The server is busy with other changes to this data. Nothing was saved; try again.",
        headers={"Retry-After": "1"},
    )


async def handle_database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    """The database is down, unreachable or refusing work: 503 (try later), not 500 (a bug).

    A handled exception is not re-raised, so it is logged here or it would vanish.
    """
    log.error("database unavailable", exc_info=exc)
    return error_response(
        503,
        "temporarily_unavailable",
        "This is unavailable for a moment. Try again shortly.",
        headers={"Retry-After": "5"},
    )


async def handle_throttle_unavailable(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ThrottleUnavailableError)
    return error_response(
        503,
        "temporarily_unavailable",
        "This is unavailable for a moment. Try again shortly.",
        headers={"Retry-After": "5"},
    )


async def handle_not_allowed(request: Request, exc: Exception) -> JSONResponse:
    return error_response(
        403, "forbidden", "You don't have permission to do this to this note."
    )


async def handle_user_not_found(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, UserNotFoundError)
    return error_response(
        404, "user_not_found", f"User {exc.username!r} does not exist."
    )


async def handle_share_with_owner(request: Request, exc: Exception) -> JSONResponse:
    return error_response(
        422,
        "cannot_share_with_owner",
        "The note's owner already has full access.",
    )


async def handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = list(exc.errors())
    in_body = all(e["loc"] and e["loc"][0] == "body" for e in errors)
    details = [
        {"field": _field_name(tuple(e["loc"])), "problem": _problem(e)} for e in errors
    ]
    message = "Request body is invalid." if in_body else "Request is invalid."
    return error_response(422, "validation_error", message, details)


async def handle_http_error(request: Request, exc: Exception) -> JSONResponse:
    """Starlette's own errors: unknown path (404) and wrong method (405)."""
    assert isinstance(exc, StarletteHTTPException)
    if exc.status_code == 404:
        code, message = "not_found", f"No route for {request.url.path}"
    elif exc.status_code == 405:
        code, message = (
            "method_not_allowed",
            f"{request.method} is not allowed on {request.url.path}",
        )
    else:
        code, message = "http_error", str(exc.detail)
    # keep headers such as "Allow: GET, POST" that Starlette adds to a 405
    return error_response(exc.status_code, code, message, headers=exc.headers)


async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """Any bug -> 500 with no internal details. Starlette still re-raises the exception
    after this response is sent, so the full traceback reaches the server log: nothing is hidden."""
    # This response is built outside the request-id middleware, so it adds the header itself.
    return error_response(
        500,
        "internal_error",
        "Internal server error.",
        headers={request_id.HEADER: request_id.current()},
    )
