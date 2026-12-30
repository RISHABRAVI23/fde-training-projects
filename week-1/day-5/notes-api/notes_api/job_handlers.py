"""What each kind of job does. The worker looks the job's kind up in the table built here.

Every handler may run TWICE for one job (delivery is at-least-once, see jobs.py), so each one
checks the current state first and does nothing if the work is no longer needed or already done.
Jobs carry ids, not copies of data: the handler reads the user, note or token at send time, so
an email always reflects what is true NOW (an unshared note is not announced).
"""

import logging
import smtplib
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Protocol

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from notes_api.audit_log import drop_old_audit_partitions, ensure_audit_partitions
from notes_api.db import (
    ExportRow,
    JobRow,
    NoteAiRow,
    NoteRow,
    NoteShareRow,
    NoteTagRow,
    PasswordResetTokenRow,
    TagRow,
    UserRow,
)
from notes_api.exports import (
    MAX_EXPORT_NOTES,
    build_zip,
    export_path,
)
from notes_api.jobs import (
    BUILD_EXPORT,
    CLEANUP_JOBS,
    CLEANUP_TOKENS,
    MAINTAIN_AUDIT_LOG,
    SEND_RESET_EMAIL,
    SEND_SHARE_EMAIL,
    TAG_NOTE,
    Handler,
    Job,
    PermanentJobError,
)
from notes_api.mailer import Mailer
from notes_api.maintenance import (
    AuditRetentionSettings,
    delete_expired_tokens,
    purge_finished_jobs,
)
from notes_api.model_client import ModelError
from notes_api.store import Clock
from notes_api.store_pg import PgExportStore, PgNoteStore
from notes_api.tagging import (
    FIXED_TAGS,
    InvalidModelOutput,
    NoteTags,
    UnusableReply,
    text_hash,
)

log = logging.getLogger("notes_api.job_handlers")

MAX_OWN_TAGS = 50  # every allowed tag is sent, and paid for, with every note


def _deliver(send: Callable[[], None]) -> None:
    """Send, turning "this address will never work" into a failure that is not retried.

    Any other problem (server down, timeout, connection refused) is raised as it is: temporary,
    so the job is retried later.
    """
    try:
        send()
    except smtplib.SMTPRecipientsRefused as exc:
        # not included in the message: it would put the email address into the job's error text
        raise PermanentJobError("the mail server refused the recipient") from exc


def email_handlers(
    session: Session, mailer: Mailer, clock: Clock
) -> Mapping[str, Handler]:
    """The email jobs, working on this database session and sending with this mailer."""

    def send_share_email(job: Job) -> None:
        note = session.get(NoteRow, uuid.UUID(job.payload["note_id"]))
        recipient = session.get(UserRow, uuid.UUID(job.payload["recipient_id"]))
        share = (
            session.get(NoteShareRow, (note.id, recipient.id))
            if note is not None and recipient is not None
            else None
        )
        if note is None or recipient is None or share is None:
            # deleted, or unshared again, since the job was queued: nothing to announce
            log.info("job %s: the share no longer exists, no email sent", job.id)
            return
        if recipient.email is None:
            log.info("job %s: the recipient has no email address", job.id)
            return
        _deliver(
            lambda: mailer.send_share_notice(
                str(recipient.email),
                owner=note.author.username,
                title=note.title,
                role=share.role,
            )
        )

    def send_reset_email(job: Job) -> None:
        token = job.payload.get("token", "")
        if not token:
            # wiped after the link was sent (or judged unusable), but before the job was marked done
            log.info("job %s: the reset link was already sent", job.id)
            return
        reset = session.get(
            PasswordResetTokenRow, uuid.UUID(job.payload["reset_token_id"])
        )
        user = session.get(UserRow, reset.user_id) if reset is not None else None
        if (
            reset is None
            or user is None
            or user.email is None
            or reset.used_at is not None
            or reset.expires_at <= clock()
        ):
            # a dead link in someone's inbox is worse than no email
            log.info("job %s: the reset link is no longer usable, not sent", job.id)
            _forget_token(session, job)
            return
        _deliver(lambda: mailer.send_password_reset(str(user.email), token))
        _forget_token(session, job)

    return {SEND_SHARE_EMAIL: send_share_email, SEND_RESET_EMAIL: send_reset_email}


def export_handlers(
    session: Session, directory: Path, clock: Clock
) -> Mapping[str, Handler]:
    """The export job: build the zip of a user's notes."""

    def build_export(job: Job) -> None:
        export_id = uuid.UUID(job.payload["export_id"])
        export = session.get(ExportRow, export_id)
        owner = session.get(UserRow, export.user_id) if export is not None else None
        if export is None or owner is None:
            log.info("job %s: the export or its owner no longer exists", job.id)
            return
        destination = export_path(directory, export_id)
        if export.finished_at is not None and destination.is_file():
            log.info("job %s: the export was already built", job.id)
            return  # a repeated job (at-least-once delivery): nothing left to do
        notes, total = PgNoteStore(session).list(
            author=owner.username, limit=MAX_EXPORT_NOTES + 1
        )
        if total > MAX_EXPORT_NOTES:
            # trying again cannot help: the notes would still be too many
            raise PermanentJobError(f"more than {MAX_EXPORT_NOTES} notes")
        # Same path and same bytes every time, written all-or-nothing (exports.build_zip), so
        # running this twice for one job leaves exactly one complete file.
        build_zip(notes, destination)
        PgExportStore(session).mark_finished(export_id, at=clock())

    return {BUILD_EXPORT: build_export}


class Tagger(Protocol):
    """What tagging.ModelTagger does. Tests pass a fake one."""

    @property
    def model(self) -> str: ...
    @property
    def prompt_version(self) -> str: ...
    def tag(self, title: str, body: str, allowed: Sequence[str]) -> NoteTags: ...


def tagging_handlers(
    session: Session, tagger: Tagger | None, clock: Clock
) -> Mapping[str, Handler]:
    """Ask a model for a note's tags, summary and language. tagger=None: tagging is switched off."""

    def tag_note(job: Job) -> None:
        if tagger is None:
            log.info("job %s: tagging is off, nothing was sent to a model", job.id)
            return
        note_id = uuid.UUID(job.payload["note_id"])
        note = session.get(NoteRow, note_id)
        if note is None:
            log.info("job %s: the note no longer exists", job.id)
            return
        title, body = note.title, note.body
        wanted = text_hash(title, body)
        known = session.get(NoteAiRow, note_id)
        if known is not None and known.text_hash == wanted:
            # a repeated job, or several quick edits: an earlier job already read this text
            log.info("job %s: this text was already tagged", job.id)
            return
        allowed = _allowed_tags(session, note.author_id)
        session.rollback()  # nothing to save: do not hold a transaction open while we wait

        try:
            result = tagger.tag(title, body, allowed)
        except (InvalidModelOutput, UnusableReply) as exc:
            raise PermanentJobError(f"no usable answer: {exc}") from exc
        except ModelError as exc:
            if exc.retryable:
                raise
            raise PermanentJobError(f"the model refused the call: {exc.code}") from exc

        # Lock the note, so it cannot change between this check and the commit.
        now_stored = session.execute(
            select(NoteRow.title, NoteRow.body)
            .where(NoteRow.id == note_id)
            .with_for_update()
        ).one_or_none()
        if now_stored is None or text_hash(*now_stored) != wanted:
            session.rollback()
            # an edit has queued its own job, so nothing is lost
            log.info("job %s: the note changed meanwhile, answer dropped", job.id)
            return
        values = {
            "text_hash": wanted,
            "tags": result.tags,
            "summary": result.summary,
            "language": result.language,
            "model": tagger.model,
            "prompt_version": tagger.prompt_version,
            "created_at": clock(),
        }
        session.execute(
            insert(NoteAiRow)
            .values(note_id=note_id, **values)
            .on_conflict_do_update(index_elements=["note_id"], set_=values)
        )
        session.commit()

    return {TAG_NOTE: tag_note}


def _allowed_tags(session: Session, author_id: uuid.UUID) -> list[str]:
    """The fixed tags, then the author's own most used ones. Never another user's."""
    own = session.scalars(
        select(TagRow.name)
        .join(NoteTagRow, NoteTagRow.tag_id == TagRow.id)
        .join(NoteRow, NoteRow.id == NoteTagRow.note_id)
        .where(NoteRow.author_id == author_id)
        .group_by(TagRow.name)
        .order_by(func.count().desc(), TagRow.name)
        .limit(MAX_OWN_TAGS)
    )
    return list(dict.fromkeys([*FIXED_TAGS, *own]))


def maintenance_handlers(
    session: Session, clock: Clock, audit: AuditRetentionSettings
) -> Mapping[str, Handler]:
    """The scheduled housekeeping jobs. Each is safe to run twice."""

    def cleanup_tokens(job: Job) -> None:
        counts = delete_expired_tokens(session, clock())
        log.info("job %s: deleted expired tokens: %s", job.id, counts)

    def cleanup_jobs(job: Job) -> None:
        counts = purge_finished_jobs(session, clock())
        log.info("job %s: cleaned up old jobs: %s", job.id, counts)

    def maintain_audit_log(job: Job) -> None:
        today = clock().date()
        connection = session.connection()
        # first make sure next months' partitions exist (the Day 3 job nothing ran by itself) ...
        created = ensure_audit_partitions(connection, today=today)
        # ... then apply the retention rule. Dry run unless explicitly switched on.
        dropped = drop_old_audit_partitions(
            connection,
            keep_months=audit.keep_months,
            today=today,
            execute=audit.execute,
        )
        session.commit()
        log.info(
            "job %s: audit log partitions created=%s, %s=%s",
            job.id,
            created,
            "dropped" if audit.execute else "would drop (dry run)",
            dropped,
        )

    return {
        CLEANUP_TOKENS: cleanup_tokens,
        CLEANUP_JOBS: cleanup_jobs,
        MAINTAIN_AUDIT_LOG: maintain_audit_log,
    }


def _forget_token(session: Session, job: Job) -> None:
    """Wipe the raw reset token from the job row: the database should keep only its hash.

    Committed at once. If the worker dies before the job is marked done, the retry finds the
    empty token and does nothing, instead of sending the same link a second time.
    """
    session.execute(
        update(JobRow)
        .where(JobRow.id == job.id)
        .values(payload={**job.payload, "token": ""})
    )
    session.commit()
