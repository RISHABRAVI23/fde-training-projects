"""add accounts to users

Written by hand to match notes_api/db.py (Week 2 Day 2, phase 1):
- email and password_hash are NULLABLE because users created before accounts existed
  have neither. A CHECK keeps them together: both set (a real account) or both empty.
- email is unique and must be stored lowercase, so "A@x.com" and "a@x.com" can't both register.
- role defaults to 'user' for new and existing rows; only 'user' and 'admin' are allowed.

Revision ID: 8ef1e15604ec
Revises: afeec91cbcd3
Create Date: 2026-12-08 17:26:43.647116

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8ef1e15604ec"
down_revision: str | Sequence[str] | None = "afeec91cbcd3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("users", sa.Column("email", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("password_hash", sa.Text(), nullable=True))
    op.add_column(
        "users",
        sa.Column("role", sa.Text(), server_default="user", nullable=False),
    )
    op.create_unique_constraint(op.f("users_email_key"), "users", ["email"])
    op.create_check_constraint(
        op.f("users_email_lowercase"), "users", "email = lower(email)"
    )
    op.create_check_constraint(
        op.f("users_account_complete"),
        "users",
        "(email IS NULL) = (password_hash IS NULL)",
    )
    op.create_check_constraint(
        op.f("users_role_values"), "users", "role IN ('user', 'admin')"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("users_role_values"), "users", type_="check")
    op.drop_constraint(op.f("users_account_complete"), "users", type_="check")
    op.drop_constraint(op.f("users_email_lowercase"), "users", type_="check")
    op.drop_constraint(op.f("users_email_key"), "users", type_="unique")
    op.drop_column("users", "role")
    op.drop_column("users", "password_hash")
    op.drop_column("users", "email")
