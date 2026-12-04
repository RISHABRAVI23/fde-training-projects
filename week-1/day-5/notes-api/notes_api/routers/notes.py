"""Routes under /notes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from notes_api.deps import authed_body_of, current_user, get_note_service
from notes_api.routers.openapi import json_body_docs
from notes_api.schemas import NoteCreate, NoteList, NoteOut, NoteUpdate
from notes_api.services import NoteService
from notes_api.store import Note, User

router = APIRouter()

Notes = Annotated[NoteService, Depends(get_note_service)]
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
    return _out(note)


@router.get("/notes", response_model=NoteList)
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


@router.get("/notes/{note_id}", response_model=NoteOut)
def get_note(note_id: uuid.UUID, notes: Notes) -> NoteOut:
    return _out(notes.get(note_id))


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
) -> NoteOut:
    sent = payload.model_fields_set  # only the fields the client actually sent
    updated = notes.update(
        note_id,
        user,
        title=payload.title if "title" in sent else None,
        body=payload.body if "body" in sent else None,
        tags=payload.tags if "tags" in sent else None,
    )
    return _out(updated)


@router.delete("/notes/{note_id}", status_code=204)
def delete_note(note_id: uuid.UUID, user: CurrentUser, notes: Notes) -> Response:
    notes.delete(note_id, user)
    return Response(status_code=204)
