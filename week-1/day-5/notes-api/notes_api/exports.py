"""Building an export: all of a user's notes as a zip of Markdown files. No web code, no SQL.

The two properties that make "a worker crash halfway still gives exactly one export" true:

1. The zip is written to a temporary name and renamed into place at the end (os.replace is atomic
   on one filesystem). Whatever is at the final path is therefore always a COMPLETE zip, never a
   half-written one, even if the process dies mid-write.
2. The path depends only on the export's id, and the zip's bytes depend only on the notes. A
   second run of the same job overwrites the file with identical content instead of adding a
   second file.
"""

import contextlib
import os
import re
import time
import uuid
import zipfile
from collections.abc import Iterable
from pathlib import Path

from notes_api.jobs import DEFAULT_LEASE
from notes_api.store import Note

MAX_EXPORT_NOTES = (
    10_000  # one zip is built in one go; past this, say so instead of struggling
)
_FALLBACK_NAME = "note"


class ExportTooLargeError(Exception):
    """The user has more notes than one export can hold."""


def export_dir() -> Path:
    """EXPORT_DIR from the environment: where finished zips are kept (and created if missing).

    No default, like DATABASE_URL. The API (which serves downloads) and the worker (which builds
    them) are separate processes and must point at the SAME folder; two different built-in
    defaults would fail silently.
    """
    raw = os.environ.get("EXPORT_DIR")
    if not raw:
        raise RuntimeError("EXPORT_DIR is not set. Set it in the environment.")
    directory = Path(raw)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def export_job_key(export_id: uuid.UUID) -> str:
    """The idempotency key of an export's job. The export's status is read back through it."""
    return f"export:{export_id}"


def export_path(directory: Path, export_id: uuid.UUID) -> Path:
    """Where an export's zip lives. Built from the id alone: no user-written text in a path."""
    return directory / f"{export_id}.zip"


def slug(title: str) -> str:
    """A safe file-name stem from a title: lowercase letters, digits and hyphens only."""
    stem = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-")
    return stem or _FALLBACK_NAME


def filename_for(note: Note) -> str:
    # the id suffix keeps two notes with the same title apart
    return f"{slug(note.title)}-{note.id.hex[:8]}.md"


def markdown_for(note: Note) -> str:
    tags = ", ".join(note.tags) if note.tags else "(none)"
    return (
        f"# {note.title}\n\n"
        f"Tags: {tags}\n"
        f"Created: {note.created_at.isoformat()}\n"
        f"Updated: {note.updated_at.isoformat()}\n\n"
        f"{note.body}\n"
    )


def _remove_abandoned_parts(destination: Path) -> None:
    """Delete half-written files for this export left by a worker that was killed.

    A SIGKILL runs no cleanup code, so the retry has to do it. Only files older than the job lease
    go: a younger one may belong to a slow worker that is still alive.
    """
    too_old = time.time() - DEFAULT_LEASE.total_seconds()
    for part in destination.parent.glob(f"{destination.name}.*.part"):
        # missing_ok / FileNotFoundError: another worker may remove or rename it under us
        with contextlib.suppress(FileNotFoundError):
            if part.stat().st_mtime < too_old:
                part.unlink(missing_ok=True)


def build_zip(notes: Iterable[Note], destination: Path) -> None:
    """Write the zip to `destination`, replacing any earlier file there, all or nothing."""
    _remove_abandoned_parts(destination)
    ordered = sorted(notes, key=lambda note: (note.created_at, note.id))
    part = destination.with_name(f"{destination.name}.{uuid.uuid4().hex}.part")
    try:
        with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for note in ordered:
                entry = zipfile.ZipInfo(
                    filename_for(note),
                    # the note's own time, not "now": the same notes give the same bytes
                    date_time=note.updated_at.timetuple()[:6],
                )
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, markdown_for(note))
        os.replace(part, destination)
    except BaseException:
        part.unlink(missing_ok=True)  # never leave a half-written file behind
        raise
