"""Routes under /notes."""

import re
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response

from notes_api.deps import authed_body_of, current_user, get_note_service
from notes_api.errors import APIError
from notes_api.routers.openapi import json_body_docs
from notes_api.schemas import (
    NoteAiOut,
    NoteCreate,
    NoteDetail,
    NoteList,
    NoteListItem,
    NoteOut,
    NoteUpdate,
    ShareIn,
    ShareList,
    ShareOut,
)
from notes_api.services import NoteService
from notes_api.store import Note, User

router = APIRouter()

Notes = Annotated[NoteService, Depends(get_note_service)]
CurrentUser = Annotated[User, Depends(current_user)]


# A strong ETag holding the note's version: a quoted positive integer, e.g. "3".
# Weak ETags (W/"3") and "*" are deliberately not accepted.
_IF_MATCH = re.compile(r'"([1-9][0-9]*)"')


def _etag(note: Note) -> str:
    return f'"{note.version}"'


def _expected_version(if_match: str | None) -> int:
    """The version the client says it read, from the If-Match header.

    Missing -> 428 (the client must say which version it edits). Present but not a quoted
    positive integer -> 400. This looks only at the header, never at the note, so it tells an
    outsider nothing about whether a note exists.
    """
    if if_match is None:
        raise APIError(
            428,
            "precondition_required",
            'Send the version you are editing in the If-Match header, e.g. If-Match: "3" '
            "(the ETag from GET /notes/{id}).",
        )
    match = _IF_MATCH.fullmatch(if_match)
    if match is None:
        raise APIError(
            400,
            "invalid_if_match",
            'If-Match must be a quoted version number such as "3".',
        )
    return int(match.group(1))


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


@router.post(
    "/notes",
    status_code=201,
    response_model=NoteOut,
    openapi_extra=json_body_docs(NoteCreate),
)
def create_note(
    user: CurrentUser,
    payload: Annotated[NoteCreate, Depends(authed_body_of(NoteCreate))],
    notes: Notes,
    response: Response,
) -> NoteOut:
    note = notes.create(user, title=payload.title, body=payload.body, tags=payload.tags)
    response.headers["Location"] = f"/notes/{note.id}"
    response.headers["ETag"] = _etag(note)
    return _out(note)


@router.get("/notes", response_model=NoteList, response_model_exclude_none=True)
def list_notes(
    user: CurrentUser,
    notes: Notes,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    q: str | None = None,
    tag: Annotated[list[str] | None, Query()] = None,  # repeatable: ?tag=a&tag=b
    author: str | None = None,
) -> NoteList:
    page, total = notes.list(
        user, q=q, tags=tag or [], author=author, offset=offset, limit=limit
    )
    return NoteList(
        items=[NoteListItem(**_out(n).model_dump(), snippet=n.snippet) for n in page],
        offset=offset,
        limit=limit,
        total=total,
    )


@router.get("/notes/{note_id}", response_model=NoteDetail)
def get_note(
    note_id: uuid.UUID, user: CurrentUser, notes: Notes, response: Response
) -> NoteDetail:
    note = notes.get(note_id, user)
    found = notes.suggestions(note, user)
    ai = None
    if found is not None:
        ai = NoteAiOut(
            tags=list(found.tags), summary=found.summary, language=found.language
        )
    response.headers["ETag"] = _etag(
        note
    )  # the note's version: `ai` does not change it
    return NoteDetail(**_out(note).model_dump(), ai=ai)


@router.patch(
    "/notes/{note_id}",
    response_model=NoteOut,
    openapi_extra=json_body_docs(NoteUpdate),
)
def update_note(
    note_id: uuid.UUID,
    user: CurrentUser,
    payload: Annotated[NoteUpdate, Depends(authed_body_of(NoteUpdate))],
    notes: Notes,
    response: Response,
    if_match: Annotated[str | None, Header()] = None,
) -> NoteOut:
    expected_version = _expected_version(if_match)
    sent = payload.model_fields_set  # only the fields the client actually sent
    updated = notes.update(
        note_id,
        user,
        expected_version=expected_version,
        title=payload.title if "title" in sent else None,
        body=payload.body if "body" in sent else None,
        tags=payload.tags if "tags" in sent else None,
    )
    response.headers["ETag"] = _etag(updated)
    return _out(updated)


@router.delete("/notes/{note_id}", status_code=204)
def delete_note(note_id: uuid.UUID, user: CurrentUser, notes: Notes) -> Response:
    notes.delete(note_id, user)
    return Response(status_code=204)


# ---------- sharing (owner only) ----------


@router.get("/notes/{note_id}/shares", response_model=ShareList)
def list_shares(note_id: uuid.UUID, user: CurrentUser, notes: Notes) -> ShareList:
    shares = notes.shares(note_id, user)
    return ShareList(items=[ShareOut(username=s.username, role=s.role) for s in shares])


@router.put(
    "/notes/{note_id}/shares/{username}",
    status_code=204,
    openapi_extra=json_body_docs(ShareIn),
)
def put_share(
    note_id: uuid.UUID,
    username: str,
    user: CurrentUser,
    payload: Annotated[ShareIn, Depends(authed_body_of(ShareIn))],
    notes: Notes,
) -> Response:
    notes.share(note_id, user, username=username, role=payload.role)
    return Response(status_code=204)


@router.delete("/notes/{note_id}/shares/{username}", status_code=204)
def delete_share(
    note_id: uuid.UUID, username: str, user: CurrentUser, notes: Notes
) -> Response:
    notes.unshare(note_id, user, username=username)
    return Response(status_code=204)
