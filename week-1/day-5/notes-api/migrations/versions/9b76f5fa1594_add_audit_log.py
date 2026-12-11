"""add audit log

The audit log (Week 2 Day 3): one row per real change to a note (who, what kind, which fields,
when), range-partitioned by month on created_at.

- PARTITION BY RANGE (created_at): one child table per month. A query that bounds created_at only
  reads the matching months, and old months can later be dropped whole (instant, no dead tuples).
- Primary key (id, created_at): a primary key on a partitioned table must include the partition key.
- Index (note_id, created_at) on the parent: Postgres creates it on every partition, now and later.
- No foreign keys: the log must outlive deleted notes and users.
- A DEFAULT partition catches rows whose month has no partition yet, so a missed partition job can
  never make a note edit fail (see notes_api.audit_log for the catch).
- This month and the next 3 get partitions here. After that, `python -m notes_api.audit_log`
  creates more. The month arithmetic is written out here again (not imported from the app) on
  purpose: a migration must keep doing what it did on the day it was written.

Revision ID: 9b76f5fa1594
Revises: a587685f6155
Create Date: 2026-12-09 23:07:39.131970

"""

from collections.abc import Sequence
from datetime import UTC, date, datetime

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9b76f5fa1594"
down_revision: str | Sequence[str] | None = "a587685f6155"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONTHS_AHEAD = 3


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE TABLE audit_log (
            id uuid NOT NULL,
            created_at timestamptz NOT NULL,
            actor_id uuid,
            note_id uuid NOT NULL,
            action text NOT NULL,
            fields text[] NOT NULL DEFAULT '{}',
            CONSTRAINT audit_log_pkey PRIMARY KEY (id, created_at),
            CONSTRAINT audit_log_action_values
                CHECK (action IN ('create', 'update', 'delete'))
        ) PARTITION BY RANGE (created_at)
        """
    )
    op.execute(
        "CREATE INDEX audit_log_note_id_created_at_idx ON audit_log (note_id, created_at)"
    )
    op.execute("CREATE TABLE audit_log_default PARTITION OF audit_log DEFAULT")

    today = datetime.now(UTC).date()
    year, month = today.year, today.month
    for _ in range(MONTHS_AHEAD + 1):
        start = date(year, month, 1)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        end = date(year, month, 1)
        op.execute(
            f"CREATE TABLE audit_log_{start.year}_{start.month:02d} PARTITION OF audit_log "
            f"FOR VALUES FROM ('{start}') TO ('{end}')"
        )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE audit_log")  # also drops every partition
