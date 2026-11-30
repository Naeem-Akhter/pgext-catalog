-- Synthetic catalogue for query tuning: ~60 real rows are too few for the planner to ever
-- prefer an index, so plans on seed data say nothing about production behaviour.
-- 200k extensions, 1-4 versions each, 1-5 PG majors per version, deb+rpm per major.
-- Deterministic (setseed) so before/after numbers are comparable.

SELECT setseed(0.42);

CREATE TEMP TABLE words(w text, weight int);
INSERT INTO words VALUES
  ('index', 30), ('query', 30), ('statistics', 20), ('monitoring', 20), ('table', 40),
  ('partition', 10), ('replication', 10), ('logical', 10), ('foreign', 8), ('wrapper', 8),
  ('json', 15), ('type', 40), ('function', 40), ('time', 15), ('series', 8), ('audit', 5),
  ('security', 8), ('geospatial', 4), ('graph', 4), ('cache', 10), ('bloat', 4),
  ('scheduler', 3), ('cron', 2), ('vector', 2), ('similarity', 3), ('search', 10),
  ('text', 20), ('compression', 6), ('encryption', 3), ('hash', 10), ('tree', 10);

CREATE TEMP TABLE pool AS
  SELECT w FROM words, generate_series(1, weight);

WITH cats AS (
  SELECT array['observability','search','geospatial','data-types','security','foreign-data',
               'replication','maintenance','time-series','scheduling','vector','testing',
               'compatibility','analytics','indexing','performance','partitioning'] AS c
)
INSERT INTO extensions (name, summary, description, category, license, source)
SELECT
  'ext_' || lpad(g::text, 6, '0'),
  initcap((SELECT string_agg(w, ' ') FROM (SELECT w FROM pool WHERE g > 0 ORDER BY random() LIMIT 6) s)),
  (SELECT string_agg(w, ' ') FROM (SELECT w FROM pool WHERE g > 0 ORDER BY random() LIMIT 25) s),
  -- 'graph' is deliberately rare (0.1%): selective filters are where plans diverge.
  CASE WHEN g % 1000 = 0 THEN 'graph' ELSE c[1 + (g % array_length(c, 1))] END,
  (array['PostgreSQL','MIT','Apache-2.0','BSD-3-Clause','GPL-2.0'])[1 + g % 5],
  'third_party'
FROM generate_series(1, 200000) g, cats;

-- 1-4 versions per extension, last one is latest.
INSERT INTO extension_versions (extension_id, version, is_latest)
SELECT e.id, '1.' || v, v = n
FROM extensions e
-- ("e.id > 0" correlates the subquery so random() is re-evaluated per row)
CROSS JOIN LATERAL (SELECT 1 + floor(random() * 4)::int AS n WHERE e.id > 0) k
CROSS JOIN LATERAL generate_series(1, k.n) v
WHERE e.name LIKE 'ext\_%';

-- Each version supports a contiguous run of majors; newer versions skew newer.
INSERT INTO version_pg_support (version_id, pg_major)
SELECT ev.id, pg
FROM extension_versions ev
JOIN extensions e ON e.id = ev.extension_id AND e.name LIKE 'ext\_%'
CROSS JOIN LATERAL (SELECT 10 + floor(random() * 5)::int AS lo WHERE ev.id > 0) r
CROSS JOIN LATERAL generate_series(greatest(r.lo, 10), least(r.lo + 4, 18)) pg
WHERE random() < 0.9 OR pg = 18;

-- Packages for latest versions only (like real repos); rpm for ~70% of extensions.
INSERT INTO packages (version_id, pg_major, format, repository, package_name)
SELECT s.version_id, s.pg_major, f.fmt::package_format,
       CASE f.fmt WHEN 'deb' THEN 'pgdg-apt' ELSE 'pgdg-yum' END,
       CASE f.fmt WHEN 'deb' THEN 'postgresql-' || s.pg_major || '-' || replace(e.name, '_', '-')
                  ELSE e.name || '_' || s.pg_major END
FROM version_pg_support s
JOIN extension_versions ev ON ev.id = s.version_id AND ev.is_latest
JOIN extensions e ON e.id = ev.extension_id AND e.name LIKE 'ext\_%'
CROSS JOIN (VALUES ('deb'), ('rpm')) f(fmt)
WHERE f.fmt = 'deb' OR e.id % 10 < 7;

-- A brand-new PG major: on release day only ~0.5% of extensions support it yet, and that
-- is exactly when everyone starts asking for ?pg=19.
INSERT INTO version_pg_support (version_id, pg_major)
SELECT id, 19 FROM extension_versions WHERE is_latest AND id % 200 = 0;
INSERT INTO packages (version_id, pg_major, format, repository, package_name)
SELECT s.version_id, 19, 'deb', 'pgdg-apt', 'postgresql-19-' || replace(e.name, '_', '-')
FROM version_pg_support s
JOIN extension_versions ev ON ev.id = s.version_id
JOIN extensions e ON e.id = ev.extension_id
WHERE s.pg_major = 19;

VACUUM ANALYZE;

SELECT 'extensions' t, count(*) FROM extensions
UNION ALL SELECT 'extension_versions', count(*) FROM extension_versions
UNION ALL SELECT 'version_pg_support', count(*) FROM version_pg_support
UNION ALL SELECT 'packages', count(*) FROM packages;
