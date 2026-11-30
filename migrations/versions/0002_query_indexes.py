"""Indexes driven by the read endpoints' query plans (see README "Query tuning").

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-01

Uses CREATE INDEX CONCURRENTLY so it can run against a live database without blocking
writes; that cannot run inside a transaction, hence autocommit_block().
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

INDEXES = {
    # Full-text search: GET /v1/extensions?q=...
    "extensions_search_gin": "ON extensions USING gin (search)",
    # Category facet + keyset pagination by name in one index: WHERE category = $1 AND name > $2
    "extensions_category_name": "ON extensions (category, name)",
    # ?pg=17 : find versions supporting a PG major without scanning the whole table.
    # (The PK is (version_id, pg_major) which only helps the other direction.)
    "version_pg_support_pg_major": "ON version_pg_support (pg_major, version_id)",
    # ?format=deb&pg=17 : semi-join from extension to packages via latest version.
    "packages_format_pg_major": "ON packages (format, pg_major, version_id)",
}


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, definition in INDEXES.items():
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} {definition}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
