"""Hand-curated seed catalogue of real extensions.

Verified 2026-12-02 against the live package indexes:
  * apt.postgresql.org, noble-pgdg (Ubuntu 24.04, amd64)
  * download.postgresql.org yum, rhel-9-x86_64, PG 14-19
  * packagecloud timescale/timescaledb and citusdata/community, repo.percona.com ppg-14..19

What that means for each field:
  * Latest version for a PG major = the newest build in those repos for that major. When the
    deb and rpm builds differ, the newer one is used, so a row can trail the version it hangs
    off (widest gap: h3, deb 4.2.3 vs rpm 4.5.0). The data model has one version per
    (extension, PG major), which is how the API presents compatibility.
  * Package names and the PG majors they exist for are exact. A format restricted to fewer
    majors than the version supports (e.g. rum: deb to PG 18, rpm to PG 17) says so with `pgs`.
  * Older versions are release history from upstream; repos only keep the newest build, so
    their PG-major sets are not repo-verified.

Package rows are generated the way distro repositories actually behave: for each PG major,
only the *newest* version that supports it is shipped (older builds roll out of the repo).

Templates: "{pg}" is replaced by the PG major, e.g. "postgresql-{pg}-cron" -> "postgresql-17-cron".
"""

from dataclasses import dataclass, field

PG_ALL = (14, 15, 16, 17, 18, 19)
PG_TO_18 = (14, 15, 16, 17, 18)
PG_TO_17 = (14, 15, 16, 17)

PGDG_APT = "pgdg-apt"
PGDG_YUM = "pgdg-yum"

# (format, repository, package-name template, PG majors it is built for or None for all)
Pkg = tuple[str, str, str, tuple[int, ...] | None]


@dataclass(frozen=True)
class Seed:
    name: str
    summary: str
    category: str
    # Newest first. (version, supported PG majors)
    versions: tuple[tuple[str, tuple[int, ...]], ...]
    license: str | None = None
    homepage: str | None = None
    repository: str | None = None
    description: str | None = None
    source: str = "third_party"
    packages: tuple[Pkg, ...] = field(default_factory=tuple)


def pgdg(
    deb: str | None = None,
    rpm: str | None = None,
    *,
    deb_pgs: tuple[int, ...] | None = None,
    rpm_pgs: tuple[int, ...] | None = None,
) -> tuple[Pkg, ...]:
    out: list[Pkg] = []
    if deb:
        out.append(("deb", PGDG_APT, deb, deb_pgs))
    if rpm:
        out.append(("rpm", PGDG_YUM, rpm, rpm_pgs))
    return tuple(out)


def gh(path: str) -> str:
    return f"https://github.com/{path}"


def _contrib(
    name: str, summary: str, category: str, doc: str, versions=None, description=None
) -> Seed:
    return Seed(
        name=name,
        summary=summary,
        category=category,
        versions=versions or (("bundled", PG_ALL),),
        license="PostgreSQL",
        homepage=f"https://www.postgresql.org/docs/current/{doc}.html",
        repository="https://git.postgresql.org/gitweb/?p=postgresql.git",
        description=description,
        source="contrib",
        packages=pgdg(deb="postgresql-{pg}", rpm="postgresql{pg}-contrib"),
    )


THIRD_PARTY: list[Seed] = [
    Seed(
        "postgis",
        "Spatial and geographic objects, indexes and functions for PostgreSQL.",
        "geospatial",
        (("3.7.0", PG_ALL), ("3.6.4", PG_TO_18), ("3.5.7", PG_TO_18), ("3.4.6", PG_TO_17)),
        license="GPL-2.0-or-later",
        homepage="https://postgis.net",
        repository=gh("postgis/postgis"),
        description="Adds geometry, geography and raster types with GiST/SP-GiST/BRIN "
        "index support, plus hundreds of spatial functions following the OGC Simple "
        "Features specification.",
        packages=pgdg(deb="postgresql-{pg}-postgis-3", rpm="postgis37_{pg}"),
    ),
    Seed(
        "pgrouting",
        "Geospatial routing and graph network analysis on top of PostGIS.",
        "geospatial",
        (("4.0.3", PG_ALL), ("3.8.0", PG_TO_18)),
        license="GPL-2.0-or-later",
        homepage="https://pgrouting.org",
        repository=gh("pgRouting/pgrouting"),
        packages=pgdg(deb="postgresql-{pg}-pgrouting", rpm="pgrouting_{pg}"),
    ),
    Seed(
        "h3",
        "Bindings for Uber's H3 hexagonal hierarchical geospatial indexing system.",
        "geospatial",
        (("4.5.0", PG_ALL), ("4.2.3", PG_ALL)),
        license="Apache-2.0",
        repository=gh("zachasme/h3-pg"),
        packages=pgdg(deb="postgresql-{pg}-h3", rpm="h3-pg_{pg}"),
    ),
    Seed(
        "vector",
        "pgvector: vector similarity search with HNSW and IVFFlat indexes.",
        "vector",
        (("0.8.7", PG_ALL), ("0.8.1", PG_TO_18), ("0.8.0", PG_TO_17)),
        license="PostgreSQL",
        repository=gh("pgvector/pgvector"),
        description="Stores embeddings as vector, halfvec, bit and sparsevec types and "
        "supports exact and approximate nearest-neighbour search with L2, inner product, "
        "cosine, L1, Hamming and Jaccard distances. Packaged as 'pgvector'; the extension "
        "name used in CREATE EXTENSION is 'vector'.",
        packages=pgdg(deb="postgresql-{pg}-pgvector", rpm="pgvector_{pg}"),
    ),
    Seed(
        "timescaledb",
        "Time-series database: hypertables, continuous aggregates and columnar compression.",
        "time-series",
        (("2.32.2", (16, 17, 18)), ("2.28.5", (15,)), ("2.19.3", (14,))),
        license="Apache-2.0 (community features: Timescale License)",
        homepage="https://www.timescale.com",
        repository=gh("timescale/timescaledb"),
        packages=(
            ("deb", "timescale-apt", "timescaledb-2-postgresql-{pg}", None),
            ("rpm", "timescale-yum", "timescaledb-2-postgresql-{pg}", None),
        ),
    ),
    Seed(
        "citus",
        "Distributed PostgreSQL: shard tables and parallelise queries across nodes.",
        "analytics",
        (("14.3.0", (16, 17, 18)), ("13.4.0", (15, 16, 17)), ("12.1.14", (14, 15, 16))),
        license="AGPL-3.0",
        homepage="https://www.citusdata.com",
        repository=gh("citusdata/citus"),
        description="The deb package name carries the Citus minor version "
        "(postgresql-18-citus-14.3), so upgrading Citus means installing a new package.",
        packages=(
            ("deb", "citus-apt", "postgresql-{pg}-citus-14.3", (16, 17, 18)),
            ("deb", "citus-apt", "postgresql-{pg}-citus-13.4", (15,)),
            ("deb", "citus-apt", "postgresql-{pg}-citus-12.1", (14,)),
            ("rpm", PGDG_YUM, "citus_{pg}", (16, 17, 18)),
        ),
    ),
    Seed(
        "hll",
        "HyperLogLog data type for approximate distinct counting.",
        "analytics",
        (("2.21", PG_ALL),),
        license="Apache-2.0",
        repository=gh("citusdata/postgresql-hll"),
        packages=pgdg(deb="postgresql-{pg}-hll", rpm="hll_{pg}"),
    ),
    Seed(
        "topn",
        "Top-N approximate counting data type and aggregates.",
        "analytics",
        (("2.7.1", PG_ALL),),
        license="AGPL-3.0",
        repository=gh("citusdata/postgresql-topn"),
        packages=(
            ("deb", "citus-apt", "postgresql-{pg}-topn", None),
            ("rpm", PGDG_YUM, "topn_{pg}", None),
        ),
    ),
    Seed(
        "pg_ivm",
        "Incremental View Maintenance: materialized views updated on base-table change.",
        "analytics",
        (("1.17", PG_ALL), ("1.10", PG_TO_17)),
        license="PostgreSQL",
        repository=gh("sraoss/pg_ivm"),
        packages=pgdg(deb="postgresql-{pg}-pg-ivm", rpm="pg_ivm_{pg}"),
    ),
    Seed(
        "age",
        "Apache AGE: graph database functionality with openCypher queries.",
        "graph",
        (("1.8.0", (15, 18)), ("1.7.0", (17, 18)), ("1.6.0", (14, 15, 16))),
        license="Apache-2.0",
        homepage="https://age.apache.org",
        repository=gh("apache/age"),
        packages=pgdg(deb="postgresql-{pg}-age", rpm="age_{pg}", rpm_pgs=(17, 18)),
    ),
    Seed(
        "pg_cron",
        "Cron-based job scheduler that runs SQL inside the database.",
        "scheduling",
        (("1.6.8", PG_ALL), ("1.6.7", PG_TO_18), ("1.6.4", PG_TO_17)),
        license="PostgreSQL",
        repository=gh("citusdata/pg_cron"),
        packages=pgdg(deb="postgresql-{pg}-cron", rpm="pg_cron_{pg}"),
    ),
    Seed(
        "pg_partman",
        "Automated time- and serial-based partition management.",
        "partitioning",
        (("5.5.1", PG_ALL), ("5.3.1", PG_TO_18), ("5.2.4", PG_TO_17), ("4.7.4", (14, 15, 16))),
        license="PostgreSQL",
        repository=gh("pgpartman/pg_partman"),
        packages=pgdg(deb="postgresql-{pg}-partman", rpm="pg_partman_{pg}"),
    ),
    Seed(
        "pg_repack",
        "Remove table and index bloat online, with minimal locking.",
        "maintenance",
        (("1.5.3", PG_ALL), ("1.5.2", PG_TO_18)),
        license="BSD-3-Clause",
        homepage="https://reorg.github.io/pg_repack/",
        repository=gh("reorg/pg_repack"),
        packages=pgdg(deb="postgresql-{pg}-repack", rpm="pg_repack_{pg}"),
    ),
    Seed(
        "pg_squeeze",
        "Remove unused space from tables using logical decoding, without exclusive locks.",
        "maintenance",
        (("1.9.6", PG_ALL), ("1.8.0", PG_TO_18)),
        repository=gh("cybertec-postgresql/pg_squeeze"),
        packages=pgdg(deb="postgresql-{pg}-squeeze", rpm="pg_squeeze_{pg}"),
    ),
    Seed(
        "pgfincore",
        "Inspect and manipulate the OS page cache for relation files.",
        "maintenance",
        (("1.4.0", PG_ALL), ("1.3.1", PG_TO_18)),
        license="BSD-3-Clause",
        repository=gh("klando/pgfincore"),
        packages=pgdg(
            deb="postgresql-{pg}-pgfincore", rpm="pgfincore_{pg}", rpm_pgs=(14, 15, 16, 17, 19)
        ),
    ),
    Seed(
        "pgaudit",
        "Detailed session and object audit logging via the standard logging facility.",
        "security",
        (
            ("19.0", (19,)),
            ("18.1", (18,)),
            ("17.2", (17,)),
            ("16.2", (16,)),
            ("1.7.2", (15,)),
            ("1.6.4", (14,)),
        ),
        license="PostgreSQL",
        homepage="https://www.pgaudit.org",
        repository=gh("pgaudit/pgaudit"),
        description="pgaudit releases track PostgreSQL majors one-to-one: each PG major "
        "needs its own pgaudit branch.",
        packages=(
            ("deb", PGDG_APT, "postgresql-{pg}-pgaudit", None),
            ("rpm", PGDG_YUM, "pgaudit_{pg}", (16, 17, 18, 19)),
            ("rpm", PGDG_YUM, "pgaudit17_{pg}", (15,)),
            ("rpm", PGDG_YUM, "pgaudit16_{pg}", (14,)),
        ),
    ),
    Seed(
        "set_user",
        "Privilege escalation with enhanced logging and control (su/sudo for PostgreSQL).",
        "security",
        (("4.3.0", PG_ALL), ("4.1.0", PG_TO_18)),
        license="PostgreSQL",
        repository=gh("pgaudit/set_user"),
        packages=pgdg(deb="postgresql-{pg}-set-user", rpm="set_user_{pg}"),
    ),
    Seed(
        "pg_auth_mon",
        "Monitor connection attempts per user: successes, failures and timestamps.",
        "security",
        (("5.0", PG_ALL), ("3.0", PG_TO_17)),
        repository=gh("RafiaSabih/pg_auth_mon"),
        packages=pgdg(rpm="pg_auth_mon_{pg}"),
    ),
    Seed(
        "pg_hint_plan",
        "Tweak planner decisions with hints in SQL comments.",
        "performance",
        (
            ("1.9.0", (19,)),
            ("1.8.1", (18,)),
            ("1.7.2", (17,)),
            ("1.6.3", (16,)),
            ("1.5.4", (15,)),
            ("1.4.5", (14,)),
        ),
        license="BSD-3-Clause",
        repository=gh("ossc-db/pg_hint_plan"),
        packages=pgdg(deb="postgresql-{pg}-pg-hint-plan", rpm="pg_hint_plan_{pg}"),
    ),
    Seed(
        "hypopg",
        "Hypothetical indexes: see whether the planner would use an index before building it.",
        "performance",
        (("1.4.5", PG_ALL), ("1.4.2", PG_TO_18)),
        license="PostgreSQL",
        repository=gh("HypoPG/hypopg"),
        packages=pgdg(deb="postgresql-{pg}-hypopg", rpm="hypopg_{pg}"),
    ),
    Seed(
        "pg_stat_monitor",
        "Query performance monitoring with time buckets, histograms and plan capture.",
        "observability",
        (("2.4.1", PG_ALL), ("2.2.0", PG_TO_18)),
        license="BSD-3-Clause",
        homepage="https://docs.percona.com/pg-stat-monitor/",
        repository=gh("percona/pg_stat_monitor"),
        description="A pg_stat_statements alternative from Percona that aggregates "
        "statistics into configurable time buckets and records client IP, application "
        "name, query plans and response-time histograms.",
        packages=(
            ("deb", "percona-apt", "percona-pg-stat-monitor{pg}", None),
            ("rpm", PGDG_YUM, "pg_stat_monitor_{pg}", None),
        ),
    ),
    Seed(
        "pg_qualstats",
        "Collect statistics on predicates (quals) found in WHERE and JOIN clauses.",
        "observability",
        (("2.1.4", PG_ALL), ("2.1.2", PG_TO_18)),
        license="PostgreSQL",
        homepage="https://powa.readthedocs.io",
        repository=gh("powa-team/pg_qualstats"),
        packages=pgdg(deb="postgresql-{pg}-pg-qualstats", rpm="pg_qualstats_{pg}"),
    ),
    Seed(
        "pg_stat_kcache",
        "Per-query OS-level statistics: real reads/writes and CPU time via getrusage.",
        "observability",
        (("2.3.2", PG_ALL), ("2.3.0", PG_TO_18)),
        license="PostgreSQL",
        homepage="https://powa.readthedocs.io",
        repository=gh("powa-team/pg_stat_kcache"),
        packages=pgdg(deb="postgresql-{pg}-pg-stat-kcache", rpm="pg_stat_kcache_{pg}"),
    ),
    Seed(
        "pg_wait_sampling",
        "Sampling-based statistics of wait events, history and profile.",
        "observability",
        (("1.1.11", PG_ALL), ("1.1.7", PG_TO_18)),
        license="PostgreSQL",
        repository=gh("postgrespro/pg_wait_sampling"),
        packages=pgdg(deb="postgresql-{pg}-pg-wait-sampling", rpm="pg_wait_sampling_{pg}"),
    ),
    Seed(
        "pg_show_plans",
        "Show query plans of all currently running SQL statements.",
        "observability",
        (("2.1.8", PG_ALL), ("2.1.2", PG_TO_17)),
        license="PostgreSQL",
        repository=gh("cybertec-postgresql/pg_show_plans"),
        packages=pgdg(deb="postgresql-{pg}-show-plans", rpm="pg_show_plans_{pg}"),
    ),
    Seed(
        "pglogical",
        "Logical streaming replication using a publish/subscribe model.",
        "replication",
        (("2.4.8", PG_ALL), ("2.4.5", PG_TO_17)),
        license="PostgreSQL",
        repository=gh("2ndQuadrant/pglogical"),
        packages=pgdg(deb="postgresql-{pg}-pglogical", rpm="pglogical_{pg}"),
    ),
    Seed(
        "wal2json",
        "Logical decoding output plugin that emits changes as JSON.",
        "replication",
        (("2.7", PG_ALL), ("2.6", PG_TO_18)),
        license="BSD-3-Clause",
        repository=gh("eulerto/wal2json"),
        packages=pgdg(deb="postgresql-{pg}-wal2json", rpm="wal2json_{pg}"),
    ),
    Seed(
        "pg_failover_slots",
        "Keep logical replication slots usable on physical standbys after failover.",
        "replication",
        (("1.2.1", PG_TO_18), ("1.1.0", PG_TO_17)),
        license="PostgreSQL",
        repository=gh("EnterpriseDB/pg_failover_slots"),
        packages=pgdg(deb="postgresql-{pg}-pg-failover-slots", rpm="pg_failover_slots_{pg}"),
    ),
    Seed(
        "mysql_fdw",
        "Foreign data wrapper for MySQL and MariaDB.",
        "foreign-data",
        (("2.10.0", PG_ALL), ("2.9.3", PG_TO_18)),
        repository=gh("EnterpriseDB/mysql_fdw"),
        packages=pgdg(deb="postgresql-{pg}-mysql-fdw", rpm="mysql_fdw_{pg}"),
    ),
    Seed(
        "oracle_fdw",
        "Foreign data wrapper for Oracle databases.",
        "foreign-data",
        (("2.9.0", PG_ALL), ("2.8.0", PG_TO_18)),
        license="PostgreSQL",
        repository=gh("laurenz/oracle_fdw"),
        packages=pgdg(deb="postgresql-{pg}-oracle-fdw"),
    ),
    Seed(
        "tds_fdw",
        "Foreign data wrapper for Microsoft SQL Server and Sybase (TDS protocol).",
        "foreign-data",
        (("2.0.5", PG_ALL), ("2.0.4", PG_TO_18)),
        repository=gh("tds-fdw/tds_fdw"),
        packages=pgdg(deb="postgresql-{pg}-tds-fdw", rpm="tds_fdw_{pg}", rpm_pgs=PG_TO_18),
    ),
    Seed(
        "orafce",
        "Oracle compatibility functions and packages (DBMS_OUTPUT, UTL_FILE, ...).",
        "compatibility",
        (("4.17.3", PG_ALL), ("4.14.4", PG_TO_18)),
        repository=gh("orafce/orafce"),
        packages=pgdg(deb="postgresql-{pg}-orafce", rpm="orafce_{pg}"),
    ),
    Seed(
        "pgtap",
        "Unit testing framework for PostgreSQL written in PL/pgSQL and PL/SQL.",
        "testing",
        (("1.3.4", PG_ALL), ("1.3.3", PG_TO_18)),
        license="PostgreSQL",
        homepage="https://pgtap.org",
        repository=gh("theory/pgtap"),
        packages=pgdg(deb="postgresql-{pg}-pgtap", rpm="pgtap_{pg}"),
    ),
    Seed(
        "plpgsql_check",
        "Static analyser, linter and profiler for PL/pgSQL functions.",
        "development",
        (("2.11.1", PG_ALL), ("2.8.2", PG_TO_18)),
        repository=gh("okbob/plpgsql_check"),
        packages=pgdg(deb="postgresql-{pg}-plpgsql-check", rpm="plpgsql_check_{pg}"),
    ),
    Seed(
        "periods",
        "SQL:2016 PERIODs and system-versioned (temporal) tables.",
        "data-types",
        (("1.2.3", PG_TO_18),),
        license="PostgreSQL",
        repository=gh("xocolatl/periods"),
        packages=pgdg(deb="postgresql-{pg}-periods", rpm="periods_{pg}", rpm_pgs=PG_TO_17),
    ),
    Seed(
        "ip4r",
        "IPv4/IPv6 address and range types with GiST index support.",
        "data-types",
        (("2.4.3", PG_ALL), ("2.4.2", PG_TO_18)),
        repository=gh("RhodiumToad/ip4r"),
        packages=pgdg(deb="postgresql-{pg}-ip4r", rpm="ip4r_{pg}"),
    ),
    Seed(
        "prefix",
        "Prefix-range data type for fast longest-prefix matching (e.g. telephony).",
        "data-types",
        (("1.2.11", PG_ALL), ("1.2.10", PG_TO_18)),
        repository=gh("dimitri/prefix"),
        packages=pgdg(deb="postgresql-{pg}-prefix", rpm="prefix_{pg}"),
    ),
    Seed(
        "semver",
        "Semantic version data type with comparison operators and indexing.",
        "data-types",
        (("0.43.0", PG_ALL), ("0.40.0", PG_TO_18)),
        license="PostgreSQL",
        repository=gh("theory/pg-semver"),
        packages=pgdg(deb="postgresql-{pg}-semver", rpm="semver_{pg}"),
    ),
    Seed(
        "rum",
        "RUM index access method: GIN-like index with positional info for faster ranking.",
        "search",
        (("1.3.15", PG_TO_18), ("1.3.14", PG_TO_18)),
        license="PostgreSQL",
        repository=gh("postgrespro/rum"),
        packages=pgdg(deb="postgresql-{pg}-rum", rpm="rum_{pg}", rpm_pgs=PG_TO_17),
    ),
]

CONTRIB: list[Seed] = [
    _contrib(
        "pg_stat_statements",
        "Track planning and execution statistics of all SQL statements.",
        "observability",
        "pgstatstatements",
        versions=(
            ("1.13", (19,)),
            ("1.12", (18,)),
            ("1.11", (17,)),
            ("1.10", (15, 16)),
            ("1.9", (14,)),
        ),
        description="Must be loaded via shared_preload_libraries. Normalises queries, "
        "replacing constants with placeholders, and aggregates calls, time, rows and "
        "buffer usage per (user, database, query).",
    ),
    _contrib(
        "pg_buffercache",
        "Inspect the shared buffer cache in real time.",
        "observability",
        "pgbuffercache",
    ),
    _contrib(
        "pgstattuple",
        "Tuple-level statistics: dead tuples, free space, bloat.",
        "observability",
        "pgstattuple",
    ),
    _contrib(
        "pageinspect",
        "Inspect the contents of database pages at a low level.",
        "observability",
        "pageinspect",
    ),
    _contrib(
        "pg_prewarm",
        "Load relation data into the buffer cache, and auto-prewarm after restart.",
        "performance",
        "pgprewarm",
    ),
    _contrib(
        "amcheck",
        "Verify the logical consistency of B-tree indexes and heap relations.",
        "maintenance",
        "amcheck",
    ),
    _contrib(
        "pgcrypto",
        "Cryptographic functions: hashing, HMAC, PGP and password hashing.",
        "security",
        "pgcrypto",
    ),
    _contrib(
        "uuid-ossp",
        "Generate universally unique identifiers (UUIDs) using several standard algorithms.",
        "data-types",
        "uuid-ossp",
    ),
    _contrib("hstore", "Key/value pairs stored in a single column value.", "data-types", "hstore"),
    _contrib("citext", "Case-insensitive character string type.", "data-types", "citext"),
    _contrib(
        "ltree",
        "Hierarchical tree-like label paths with fast ancestor/descendant search.",
        "data-types",
        "ltree",
    ),
    _contrib("cube", "Multidimensional cube data type.", "data-types", "cube"),
    _contrib(
        "intarray",
        "Functions, operators and index support for 1-D integer arrays.",
        "data-types",
        "intarray",
    ),
    _contrib(
        "pg_trgm",
        "Trigram matching for fast similarity search and LIKE/ILIKE indexing.",
        "search",
        "pgtrgm",
    ),
    _contrib(
        "fuzzystrmatch",
        "Similarity and distance between strings: Soundex, Metaphone, Levenshtein.",
        "search",
        "fuzzystrmatch",
    ),
    _contrib(
        "unaccent",
        "Text search dictionary that removes accents (diacritics).",
        "search",
        "unaccent",
    ),
    _contrib(
        "btree_gist",
        "GiST operator classes with B-tree behaviour, e.g. for exclusion constraints.",
        "indexing",
        "btree-gist",
    ),
    _contrib(
        "btree_gin",
        "GIN operator classes with B-tree behaviour for scalar types.",
        "indexing",
        "btree-gin",
    ),
    _contrib("bloom", "Bloom filter index access method.", "indexing", "bloom"),
    _contrib(
        "earthdistance",
        "Great-circle distances on the surface of the Earth.",
        "geospatial",
        "earthdistance",
    ),
    _contrib(
        "postgres_fdw",
        "Foreign data wrapper for remote PostgreSQL servers.",
        "foreign-data",
        "postgres-fdw",
    ),
    _contrib(
        "file_fdw",
        "Foreign data wrapper for reading server-side flat files.",
        "foreign-data",
        "file-fdw",
    ),
    _contrib(
        "dblink",
        "Connect to other PostgreSQL databases from within a session.",
        "foreign-data",
        "dblink",
    ),
    _contrib(
        "tablefunc",
        "Functions returning tables, including crosstab (pivot).",
        "analytics",
        "tablefunc",
    ),
]

SEEDS: list[Seed] = THIRD_PARTY + CONTRIB


def packages_for(seed: Seed) -> dict[str, list[tuple[int, str, str, str]]]:
    """Map version -> [(pg_major, format, repository, package_name)].

    For each PG major only the newest version supporting it gets packages."""
    out: dict[str, list[tuple[int, str, str, str]]] = {v: [] for v, _ in seed.versions}
    claimed: set[int] = set()
    for version, pgs in seed.versions:  # newest first
        for pg in pgs:
            if pg in claimed:
                continue
            claimed.add(pg)
            for fmt, repo, template, built_for in seed.packages:
                if built_for is None or pg in built_for:
                    out[version].append((pg, fmt, repo, template.format(pg=pg)))
    return out
