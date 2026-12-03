"""Shared rate-limit state, so every replica enforces one limit per client.

UNLOGGED: buckets are disposable (losing them only means everyone briefly gets a full
bucket), so they skip the WAL, which every request would otherwise write to. The table is
emptied after a crash and is not replicated; both are fine for this data.

fillfactor 70 leaves free space on each page so the per-request UPDATE of `tat` (not an
indexed column) can be a HOT update: no index write, and the dead tuple is pruned in place.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-03
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE UNLOGGED TABLE rate_limit_buckets (
        key text PRIMARY KEY,
        -- GCRA "theoretical arrival time": when the bucket would be full again.
        tat timestamptz NOT NULL
    ) WITH (fillfactor = 70);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE rate_limit_buckets")
