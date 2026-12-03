"""Append-only change log (catalog_events) feeding GET /v1/changes.

Events are written by triggers, not by the application, so no write path can forget one:
the API, the seed command and a manual psql session all produce the same history. Events
carry no foreign key to extensions on purpose: they must outlive the rows they describe.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-03
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE catalog_events (
        id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        -- The writing transaction's 64-bit id. The feed is ordered by (xact_id, id) and
        -- only shows transactions older than every still-running one, which makes the
        -- cursor gap-free (see repository.list_changes).
        xact_id        xid8 NOT NULL DEFAULT pg_current_xact_id(),
        occurred_at    timestamptz NOT NULL DEFAULT now(),
        kind           text NOT NULL CHECK (kind IN (
                           'extension_created', 'extension_updated', 'extension_deleted',
                           'version_published', 'version_deleted', 'latest_changed')),
        extension_name text NOT NULL,
        version        text,
        data           jsonb NOT NULL DEFAULT '{}'
    );
    CREATE INDEX catalog_events_feed ON catalog_events (xact_id, id);
    CREATE INDEX catalog_events_extension_feed
        ON catalog_events (extension_name, xact_id, id);

    CREATE FUNCTION log_extension_event() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        changed text[];
    BEGIN
        IF TG_OP = 'INSERT' THEN
            INSERT INTO catalog_events (kind, extension_name, data)
            VALUES ('extension_created', NEW.name,
                    jsonb_build_object('category', NEW.category, 'source', NEW.source));
        ELSIF TG_OP = 'UPDATE' THEN
            -- Only user-visible fields count: publishing a version bumps updated_at,
            -- which is not an edit of the extension.
            SELECT array_agg(k ORDER BY k) INTO changed
            FROM jsonb_each(to_jsonb(NEW)) AS n(k, v)
            WHERE k NOT IN ('id', 'created_at', 'updated_at', 'search')
              AND v IS DISTINCT FROM to_jsonb(OLD) -> k;
            IF changed IS NOT NULL THEN
                INSERT INTO catalog_events (kind, extension_name, data)
                VALUES ('extension_updated', NEW.name, jsonb_build_object('fields', changed));
            END IF;
        ELSE
            INSERT INTO catalog_events (kind, extension_name)
            VALUES ('extension_deleted', OLD.name);
        END IF;
        RETURN NULL;
    END $$;

    CREATE TRIGGER extensions_log_event
        AFTER INSERT OR UPDATE OR DELETE ON extensions
        FOR EACH ROW EXECUTE FUNCTION log_extension_event();

    CREATE FUNCTION log_version_event() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        ext_name text;
    BEGIN
        SELECT name INTO ext_name FROM extensions
        WHERE id = COALESCE(NEW.extension_id, OLD.extension_id);
        -- Parent already gone: this delete is the ON DELETE CASCADE of an extension
        -- delete, which has logged its own extension_deleted event.
        IF ext_name IS NULL THEN
            RETURN NULL;
        END IF;
        IF TG_OP = 'INSERT' THEN
            INSERT INTO catalog_events (kind, extension_name, version, data)
            VALUES ('version_published', ext_name, NEW.version,
                    jsonb_build_object('is_latest', NEW.is_latest,
                                       'released_on', NEW.released_on));
        ELSIF TG_OP = 'UPDATE' THEN
            -- Promotion of an existing version (the previous latest was deleted). A new
            -- version published as latest is already covered by version_published.
            IF NEW.is_latest AND NOT OLD.is_latest THEN
                INSERT INTO catalog_events (kind, extension_name, version)
                VALUES ('latest_changed', ext_name, NEW.version);
            END IF;
        ELSE
            INSERT INTO catalog_events (kind, extension_name, version, data)
            VALUES ('version_deleted', ext_name, OLD.version,
                    jsonb_build_object('was_latest', OLD.is_latest));
        END IF;
        RETURN NULL;
    END $$;

    CREATE TRIGGER extension_versions_log_event
        AFTER INSERT OR UPDATE OF is_latest OR DELETE ON extension_versions
        FOR EACH ROW EXECUTE FUNCTION log_version_event();

    -- Backfill: an existing catalogue gets a history that starts with what it has now,
    -- stamped with the rows' own creation times and in publication order.
    INSERT INTO catalog_events (occurred_at, kind, extension_name, version, data)
    SELECT occurred_at, kind, extension_name, version, data
    FROM (
        SELECT e.created_at AS occurred_at, 'extension_created' AS kind, e.name AS extension_name,
               NULL::text AS version,
               jsonb_build_object('category', e.category, 'source', e.source,
                                  'backfilled', true) AS data,
               e.id AS ext_id, 0::bigint AS seq
        FROM extensions e
        UNION ALL
        SELECT v.created_at, 'version_published', e.name, v.version,
               jsonb_build_object('is_latest', v.is_latest, 'released_on', v.released_on,
                                  'backfilled', true),
               e.id, v.id
        FROM extension_versions v JOIN extensions e ON e.id = v.extension_id
    ) history
    ORDER BY ext_id, seq;
    """)


def downgrade() -> None:
    op.execute("""
    DROP TRIGGER extension_versions_log_event ON extension_versions;
    DROP TRIGGER extensions_log_event ON extensions;
    DROP FUNCTION log_version_event();
    DROP FUNCTION log_extension_event();
    DROP TABLE catalog_events;
    """)
