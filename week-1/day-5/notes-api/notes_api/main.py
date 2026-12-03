"""The FastAPI app: middleware, error handlers and routes. Run with:  uvicorn notes_api.main:app --reload"""

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from notes_api.deps import (
    MAX_BODY_BYTES,
    authed_body_of,
    body_of,
    current_user,
    get_note_store,
    get_user_store,
)
from notes_api.errors import (
    APIError,
    error_response,
    handle_api_error,
    handle_http_error,
    handle_unexpected_error,
    handle_validation_error,
)
from notes_api.schemas import (
    NoteCreate,
    NoteList,
    NoteOut,
    NoteUpdate,
    UserCreate,
    UserOut,
)
from notes_api.store import Note, NoteRepo, User, UsernameTakenError, UserRepo

app = FastAPI(title="Notes API", version="1")

app.add_exception_handler(APIError, handle_api_error)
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


def _json_body_docs(model: type[BaseModel]) -> dict[str, Any]:
    """Bodies are read by a dependency, so tell the /docs page about them explicitly."""
    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": model.model_json_schema()}},
        }
    }


# ---------- users ----------

Users = Annotated[UserRepo, Depends(get_user_store)]


@app.post(
    "/users",
    status_code=201,
    response_model=UserOut,
    openapi_extra=_json_body_docs(UserCreate),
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


# ---------- notes ----------

Notes = Annotated[NoteRepo, Depends(get_note_store)]
CurrentUser = Annotated[User, Depends(current_user)]


def _out(note: Note) -> NoteOut:
    return NoteOut(
        id=note.id,
        author=note.author,
        title=note.title,
        body=note.body,
        tags=list(note.tags),
        created_at=note.created_at,
        updated_at=note.updated_at,
    )


def _find(notes: NoteRepo, note_id: uuid.UUID) -> Note:
    note = notes.get(note_id)
    if note is None:
        raise APIError(404, "note_not_found", f"Note {note_id} does not exist.")
    return note


def _check_author(note: Note, user: User) -> None:
    if note.author != user.username:
        raise APIError(403, "not_author", "Only the author can edit this note.")


@app.post(
    "/notes",
    status_code=201,
    response_model=NoteOut,
    openapi_extra=_json_body_docs(NoteCreate),
)
def create_note(
    user: CurrentUser,
    payload: Annotated[NoteCreate, Depends(authed_body_of(NoteCreate))],
    notes: Notes,
    response: Response,
) -> NoteOut:
    note = notes.create(
        author=user.username, title=payload.title, body=payload.body, tags=payload.tags
    )
    response.headers["Location"] = f"/notes/{note.id}"
    return _out(note)


@app.get("/notes", response_model=NoteList)
def list_notes(
    notes: Notes,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    q: str | None = None,
    tag: Annotated[list[str] | None, Query()] = None,  # repeatable: ?tag=a&tag=b
    author: str | None = None,
) -> NoteList:
    page, total = notes.list(
        q=q, tags=tag or [], author=author, offset=offset, limit=limit
    )
    return NoteList(
        items=[_out(n) for n in page], offset=offset, limit=limit, total=total
    )


@app.get("/notes/{note_id}", response_model=NoteOut)
def get_note(note_id: uuid.UUID, notes: Notes) -> NoteOut:
    return _out(_find(notes, note_id))


@app.patch(
    "/notes/{note_id}",
    response_model=NoteOut,
    openapi_extra=_json_body_docs(NoteUpdate),
)
def update_note(
    note_id: uuid.UUID,
    user: CurrentUser,
    payload: Annotated[NoteUpdate, Depends(authed_body_of(NoteUpdate))],
    notes: Notes,
) -> NoteOut:
    _check_author(_find(notes, note_id), user)  # 404 first, then 403
    sent = payload.model_fields_set  # only the fields the client actually sent
    try:
        updated = notes.update(
            note_id,
            title=payload.title if "title" in sent else None,
            body=payload.body if "body" in sent else None,
            tags=payload.tags if "tags" in sent else None,
        )
    except KeyError:
        # deleted by another request between _find() and the locked update: still a 404, not a 500
        raise APIError(
            404, "note_not_found", f"Note {note_id} does not exist."
        ) from None
    return _out(updated)


@app.delete("/notes/{note_id}", status_code=204)
def delete_note(note_id: uuid.UUID, user: CurrentUser, notes: Notes) -> Response:
    _check_author(_find(notes, note_id), user)
    notes.delete(note_id)
    return Response(status_code=204)
