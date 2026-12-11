"""add notes full text search

Full-text search (Week 2 Day 3), replacing the substring (ILIKE) search.

- search_vec is a STORED GENERATED column: Postgres recomputes it whenever title or body change,
  so it can never go stale and no code has to remember to update it. A title match weighs more
  (A) than a body match (B).
- GIN index: it maps every word to the notes that contain it, which is what `@@` searches use.
- The language ('english') must match notes_api.db.SEARCH_CONFIG and the search queries.

Safety notes (this table is small; a big live one would need more care):
- ADD COLUMN ... GENERATED ... STORED rewrites the whole table while holding an ACCESS EXCLUSIVE
  lock: nothing can read or write notes meanwhile. There is no way around that for a generated
  column. On a big table you would add a plain tsvector column, fill it in batches and keep it
  current with a trigger instead. lock_timeout makes this migration give up after 5 s instead of
  queueing behind a long transaction and blocking every other query behind IT.
- The index is built CONCURRENTLY (writes continue while it builds). That cannot run inside a
  transaction, hence autocommit_block. If it is interrupted it leaves an INVALID index: drop
  it (DROP INDEX notes_search_vec_idx) and run the migration again.

Revision ID: a587685f6155
Revises: 728a07e2b772
Create Date: 2026-12-09 18:47:36.506300

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a587685f6155"
down_revision: str | Sequence[str] | None = "728a07e2b772"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        """
        ALTER TABLE notes ADD COLUMN search_vec tsvector
        GENERATED ALWAYS AS (
            setweight(to_tsvector('english', title), 'A') ||
            setweight(to_tsvector('english', body), 'B')
        ) STORED
        """
    )
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS notes_search_vec_idx "
            "ON notes USING gin (search_vec)"
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS notes_search_vec_idx")
    op.execute("ALTER TABLE notes DROP COLUMN search_vec")
