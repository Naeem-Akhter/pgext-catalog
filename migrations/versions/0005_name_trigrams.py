"""Trigram index on extension names, for "did you mean" suggestions on empty searches.

GIN rather than GiST: GiST could return names already ordered by similarity, but signatures
of short names barely prune, so it reads most of the index for every query. GIN fetches the
names sharing enough trigrams and sorts those few (measured in README "Query tuning").

pg_trgm is a trusted extension, so the database owner can create it without superuser.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-13
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    # CONCURRENTLY: don't block writes on a live database (see 0002).
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS extensions_name_trgm "
            "ON extensions USING gin (name gin_trgm_ops)"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS extensions_name_trgm")
    # pg_trgm stays installed: it may have been there before us, and it is harmless.
