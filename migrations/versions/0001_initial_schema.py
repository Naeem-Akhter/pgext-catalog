"""Initial schema: extensions, versions, PG support, packages, API keys.

Only constraint-backing indexes live here. Query-driven indexes are added in 0002 so the
README's EXPLAIN ANALYZE before/after can be reproduced by migrating 0001 -> 0002.

Revision ID: 0001
Revises:
Create Date: 2026-12-01
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TYPE package_format AS ENUM ('deb', 'rpm');

    CREATE TABLE extensions (
        id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        -- Extension names as PostgreSQL sees them (CREATE EXTENSION <name>): lower-case
        -- identifiers, hyphen allowed (uuid-ossp). Max 63 = NAMEDATALEN - 1.
        name        text NOT NULL UNIQUE
                    CHECK (name ~ '^[a-z0-9][a-z0-9_-]{0,62}$'),
        summary     text NOT NULL CHECK (length(summary) BETWEEN 1 AND 280),
        description text CHECK (length(description) <= 10000),
        category    text NOT NULL CHECK (category ~ '^[a-z][a-z0-9-]{0,39}$'),
        license     text,
        homepage    text CHECK (homepage ~ '^https?://'),
        repository  text CHECK (repository ~ '^https?://'),
        source      text NOT NULL CHECK (source IN ('contrib', 'third_party')),
        created_at  timestamptz NOT NULL DEFAULT now(),
        updated_at  timestamptz NOT NULL DEFAULT now(),
        -- Names are tokenised with 'simple' (no stemming: "pgvector" must stay "pgvector");
        -- prose with 'english'. Weights drive ts_rank: name > summary > description.
        search      tsvector GENERATED ALWAYS AS (
            setweight(to_tsvector('simple'::regconfig, replace(name, '_', ' ')), 'A') ||
            setweight(to_tsvector('english'::regconfig, summary), 'B') ||
            setweight(to_tsvector('english'::regconfig, coalesce(description, '')), 'C')
        ) STORED
    );

    CREATE FUNCTION touch_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        NEW.updated_at := now();
        RETURN NEW;
    END $$;

    CREATE TRIGGER extensions_touch_updated_at
        BEFORE UPDATE ON extensions
        FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

    CREATE TABLE extension_versions (
        id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        extension_id bigint NOT NULL REFERENCES extensions (id) ON DELETE CASCADE,
        version      text NOT NULL CHECK (version ~ '^[0-9A-Za-z][0-9A-Za-z._+-]{0,39}$'),
        released_on  date,
        is_latest    boolean NOT NULL DEFAULT false,
        created_at   timestamptz NOT NULL DEFAULT now(),
        -- Leading extension_id also serves "all versions of X" and the FK cascade.
        UNIQUE (extension_id, version)
    );
    -- At most one "latest" version per extension, enforced by the database, not the app.
    CREATE UNIQUE INDEX extension_versions_one_latest
        ON extension_versions (extension_id) WHERE is_latest;

    CREATE TABLE version_pg_support (
        version_id bigint   NOT NULL REFERENCES extension_versions (id) ON DELETE CASCADE,
        pg_major   smallint NOT NULL CHECK (pg_major BETWEEN 10 AND 99),
        PRIMARY KEY (version_id, pg_major)
    );

    CREATE TABLE packages (
        id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        version_id   bigint NOT NULL,
        pg_major     smallint NOT NULL,
        format       package_format NOT NULL,
        repository   text NOT NULL CHECK (repository ~ '^[a-z0-9][a-z0-9.-]{0,39}$'),
        package_name text NOT NULL CHECK (package_name ~ '^[A-Za-z0-9][A-Za-z0-9._+-]{0,99}$'),
        UNIQUE (version_id, pg_major, format, repository),
        -- A package can only exist for a PG major the version claims to support.
        FOREIGN KEY (version_id, pg_major)
            REFERENCES version_pg_support (version_id, pg_major) ON DELETE CASCADE
    );

    CREATE TABLE api_keys (
        id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        name         text NOT NULL,
        key_prefix   text NOT NULL UNIQUE,
        key_hash     bytea NOT NULL CHECK (length(key_hash) = 32),
        created_at   timestamptz NOT NULL DEFAULT now(),
        last_used_at timestamptz,
        revoked_at   timestamptz
    );
    """)


def downgrade() -> None:
    op.execute("""
    DROP TABLE api_keys, packages, version_pg_support, extension_versions, extensions;
    DROP FUNCTION touch_updated_at();
    DROP TYPE package_format;
    """)
