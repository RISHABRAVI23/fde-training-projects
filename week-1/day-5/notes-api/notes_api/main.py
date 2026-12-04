"""The FastAPI app: middleware, error handlers and routers. Run with:  uvicorn notes_api.main:app --reload"""

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from notes_api.deps import MAX_BODY_BYTES
from notes_api.errors import (
    APIError,
    error_response,
    handle_api_error,
    handle_http_error,
    handle_not_author,
    handle_note_not_found,
    handle_unexpected_error,
    handle_validation_error,
)
from notes_api.routers import notes, users
from notes_api.services import NotAuthorError, NoteNotFoundError

app = FastAPI(title="Notes API", version="1")

app.add_exception_handler(APIError, handle_api_error)
app.add_exception_handler(NoteNotFoundError, handle_note_not_found)
app.add_exception_handler(NotAuthorError, handle_not_author)
app.add_exception_handler(RequestValidationError, handle_validation_error)
app.add_exception_handler(StarletteHTTPException, handle_http_error)
app.add_exception_handler(Exception, handle_unexpected_error)


# ---------- middleware: 413 / 415, checked before routing and before auth ----------


def _is_api_path(path: str) -> bool:
    return path in {"/users", "/notes"} or path.startswith("/notes/")


@app.middleware("http")
async def request_checks(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if request.method in {"POST", "PATCH"} and _is_api_path(request.url.path):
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

app.include_router(users.router)
app.include_router(notes.router)
