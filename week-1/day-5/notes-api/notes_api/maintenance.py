"""Housekeeping that deletes old rows. Run by the worker as scheduled jobs (see schedule.py).

Everything here is safe to run twice, and only ever touches rows that are no longer useful.
Each function takes `now` as an argument so tests can choose the date.
"""

import os
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, text
from sqlalchemy.orm import Session

from notes_api.audit_log import DEFAULT_RETENTION_MONTHS, MIN_RETENTION_MONTHS
from notes_api.db import JobRow, PasswordResetTokenRow, RefreshTokenRow
from notes_api.jobs import DEAD, DONE

# Expired tokens cannot be used any more, so they only take up space. A short grace period
# keeps the very recent ones around for anyone investigating a login problem.
TOKEN_GRACE = timedelta(days=7)

# Finished jobs are kept for a month: a job's idempotency key is what stops "share the same note
# again" from emailing twice, so deleting jobs sooner would make that protection run out sooner.
DONE_JOB_KEEP = timedelta(days=30)

# A reset link lives 30 minutes, so after a day the raw token left in a job that ended 'dead' is
# useless. Wipe it anyway: the database should not keep secrets it has no use for.
DEAD_TOKEN_SCRUB_AFTER = timedelta(days=1)


def delete_expired_tokens(session: Session, now: datetime) -> dict[str, int]:
    """Delete refresh and password-reset tokens that expired more than TOKEN_GRACE ago.

    Rotated refresh tokens point at their successor (replaced_by, ON DELETE SET NULL), so
    deleting some of a chain never breaks the rest of it. Commits.
    """
    cutoff = now - TOKEN_GRACE
    refresh = session.execute(
        delete(RefreshTokenRow).where(RefreshTokenRow.expires_at < cutoff)
    )
    reset = session.execute(
        delete(PasswordResetTokenRow).where(PasswordResetTokenRow.expires_at < cutoff)
    )
    session.commit()
    return {
        "refresh_tokens": int(refresh.rowcount),  # type: ignore[attr-defined]
        "password_reset_tokens": int(reset.rowcount),  # type: ignore[attr-defined]
    }


def purge_finished_jobs(session: Session, now: datetime) -> dict[str, int]:
    """Delete old 'done' jobs, and wipe the raw token from old 'dead' ones. Commits.

    Dead jobs are KEPT (only scrubbed): an export that failed is shown as failed because its dead
    job exists, and an operator may want to read why. Queued and running jobs are never touched.
    """
    deleted = session.execute(
        delete(JobRow).where(
            JobRow.status == DONE, JobRow.finished_at < now - DONE_JOB_KEEP
        )
    )
    scrubbed = session.execute(
        text(
            "UPDATE jobs SET payload = jsonb_set(payload, '{token}', '\"\"'::jsonb)"
            " WHERE status = :dead AND finished_at < :cutoff"
            " AND coalesce(payload ->> 'token', '') <> ''"
        ),
        {"dead": DEAD, "cutoff": now - DEAD_TOKEN_SCRUB_AFTER},
    )
    session.commit()
    return {
        "done_jobs_deleted": int(deleted.rowcount),  # type: ignore[attr-defined]
        "dead_job_tokens_wiped": int(scrubbed.rowcount),  # type: ignore[attr-defined]
    }


@dataclass(frozen=True)
class AuditRetentionSettings:
    keep_months: int
    execute: bool  # False = only log what would be dropped


def audit_retention_from_env() -> AuditRetentionSettings:
    """AUDIT_RETENTION_MONTHS (default 12) and AUDIT_RETENTION_EXECUTE (default off).

    Deleting audit history is permanent, so it stays a dry run until someone sets
    AUDIT_RETENTION_EXECUTE=1 on purpose.
    """
    raw = os.environ.get("AUDIT_RETENTION_MONTHS", str(DEFAULT_RETENTION_MONTHS))
    try:
        months = int(raw)
    except ValueError:
        raise RuntimeError(
            f"AUDIT_RETENTION_MONTHS must be a whole number, got {raw!r}"
        ) from None
    if months < MIN_RETENTION_MONTHS:
        raise RuntimeError(
            f"AUDIT_RETENTION_MONTHS must be at least {MIN_RETENTION_MONTHS}, got {months}"
        )
    return AuditRetentionSettings(
        keep_months=months,
        execute=os.environ.get("AUDIT_RETENTION_EXECUTE") == "1",
    )
