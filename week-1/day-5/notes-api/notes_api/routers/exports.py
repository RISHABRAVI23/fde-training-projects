"""Routes under /exports: ask for an export of all my notes, check on it, download it."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from fastapi.responses import FileResponse

from notes_api.deps import current_user, get_export_service
from notes_api.schemas import ExportOut
from notes_api.services import ExportService
from notes_api.store import Export, User

router = APIRouter()

Exports = Annotated[ExportService, Depends(get_export_service)]
CurrentUser = Annotated[User, Depends(current_user)]


def _out(export: Export) -> ExportOut:
    return ExportOut(
        id=export.id,
        status=export.status,  # type: ignore[arg-type]  # the store only produces the four values
        created_at=export.created_at,
        finished_at=export.finished_at,
        download_url=f"/exports/{export.id}/download"
        if export.status == "done"
        else None,
    )


@router.post("/exports", status_code=202, response_model=ExportOut)
def request_export(
    user: CurrentUser, exports: Exports, response: Response
) -> ExportOut:
    """Start building a zip of the caller's own notes. Nothing is built before this answers:
    follow the Location header to see when it is done. If an export of yours is already queued
    or running, that one is returned instead of a second."""
    export = exports.request(user)
    response.headers["Location"] = f"/exports/{export.id}"
    return _out(export)


@router.get("/exports/{export_id}", response_model=ExportOut)
def get_export(export_id: uuid.UUID, user: CurrentUser, exports: Exports) -> ExportOut:
    return _out(exports.get(export_id, user))


@router.get("/exports/{export_id}/download", response_class=FileResponse)
def download_export(
    export_id: uuid.UUID, user: CurrentUser, exports: Exports
) -> FileResponse:
    path = exports.download_path(export_id, user)
    return FileResponse(path, media_type="application/zip", filename="notes-export.zip")
