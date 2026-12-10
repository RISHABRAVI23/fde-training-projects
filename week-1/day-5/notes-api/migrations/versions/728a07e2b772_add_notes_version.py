"""add notes version

Optimistic concurrency (Week 2 Day 3): every edit must say which version of the note it read
(the If-Match header). The server bumps `version` on each real change, and an edit based on an
older version is refused with 412.

- NOT NULL DEFAULT 1: existing notes start at version 1. A constant default does not rewrite
  the table on PostgreSQL 11+, so this is a quick, short-lock change even on a big table.
- CHECK version >= 1: the ETag is always a positive integer.

Revision ID: 728a07e2b772
Revises: a90c2128d6e7
Create Date: 2026-12-09 18:27:00.811706

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "728a07e2b772"
down_revision: str | Sequence[str] | None = "a90c2128d6e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "notes",
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
    )
    op.create_check_constraint(op.f("notes_version_positive"), "notes", "version >= 1")


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("notes_version_positive"), "notes", type_="check")
    op.drop_column("notes", "version")
