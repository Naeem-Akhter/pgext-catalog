# pgext-catalog

[![CI](https://github.com/Naeem-Akhter/pgext-catalog/actions/workflows/ci.yml/badge.svg)](https://github.com/Naeem-Akhter/pgext-catalog/actions/workflows/ci.yml)

**Live:** [pgext-catalog.onrender.com/docs](https://pgext-catalog.onrender.com/docs)
(free tier: the first request after ~15 idle minutes takes about a minute to wake it).

A public REST API cataloguing **PostgreSQL extensions**: what they do, their versions, which
PostgreSQL majors each version supports, and the `deb`/`rpm` packages that ship them. It
works like a small app store backend: browse, search, filter by "runs on my PG", see a
compatibility matrix, and publish new versions through an authenticated write API.

FastAPI · PostgreSQL 18 · SQLAlchemy 2 + psycopg 3 · Alembic · Prometheus · pytest · Docker

```text
GET  /v1/extensions?q=vector&pg=18&format=deb     search + filters, cursor-paginated
GET  /v1/extensions/{name}                        detail: versions, PG support, packages (ETag)
GET  /v1/extensions/{name}/versions               newest first
GET  /v1/extensions/{name}/compatibility          version x PG-major matrix + recommendation
GET  /v1/compatibility?pg=17&pg=18                catalogue-wide matrix
GET  /v1/categories                               facet counts
GET  /v1/changes?extension=pg_cron&cursor=...     change feed, incl. deletions; resumable
POST/PATCH/DELETE /v1/extensions[/{name}]         API key required
POST/DELETE /v1/extensions/{name}/versions[/{v}]  API key required
GET  /healthz  /readyz  /metrics  /docs
```

## Quick start

```bash
docker compose up -d --build --wait      # Postgres on :5433, API on :8000, migrated + seeded
open http://127.0.0.1:8000/docs          # interactive OpenAPI docs
```

```bash
curl -s 'http://127.0.0.1:8000/v1/extensions?q=partition&limit=2' | jq
curl -s  http://127.0.0.1:8000/v1/extensions/pgaudit/compatibility | jq .recommended
# {"14": "1.6.3", "15": "1.7.1", "16": "16.1", "17": "17.1", "18": "18.0"}
```

Writes need an API key. Keys are created with the admin CLI and shown once:

```bash
KEY=$(docker compose exec -T api pgext-catalog create-key "my laptop")
curl -s -X POST http://127.0.0.1:8000/v1/extensions/pg_cron/versions \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"version": "1.6.8", "pg_majors": [16, 17, 18],
       "packages": [{"pg_major": 18, "format": "deb", "repository": "pgdg-apt",
                     "package_name": "postgresql-18-cron"}]}'
```

Tests (unit and integration, against a real throwaway Postgres):

```bash
docker compose --profile test run --rm --build tests
```

## Data model

```mermaid
erDiagram
    extensions ||--o{ extension_versions : has
    extension_versions ||--|{ version_pg_support : "runs on"
    version_pg_support ||--o{ packages : "shipped as"
    extensions {
        bigint id PK
        text name UK "CHECK: valid extension identifier"
        text summary
        text category
        tsvector search "GENERATED, weighted A/B/C"
    }
    extension_versions {
        bigint id PK
        bigint extension_id FK
        text version "UNIQUE (extension_id, version)"
        bool is_latest "partial UNIQUE: one latest per extension"
    }
    version_pg_support {
        bigint version_id PK
        smallint pg_major PK
    }
    packages {
        bigint version_id FK
        smallint pg_major FK
        enum format "deb | rpm"
        text repository
        text package_name
    }
```

The database enforces the invariants, not the application code:

* **One latest version per extension**: a partial unique index,
  `UNIQUE (extension_id) WHERE is_latest`. A buggy code path or a race between two publishes
  fails loudly instead of leaving two "latest" rows.
* **No package for a PG major the version doesn't support**: `packages(version_id, pg_major)`
  is a *composite* foreign key to `version_pg_support`, not just a FK to the version. The
  query planner benefits too (see tuning below).
* **Search vector cannot drift**: `search` is a `GENERATED ALWAYS ... STORED` column, so no
  trigger or app code has to remember to update it.
* `CHECK` constraints mirror the Pydantic validation, so the API returns precise 422s and the
  database stays clean even for writes that bypass the API.
* **The change log can't miss a write**: `catalog_events` is filled by `AFTER` triggers on
  `extensions` and `extension_versions`, so the API, the seed command and a manual `psql`
  session all leave the same history. It has no foreign key to `extensions` on purpose:
  events must outlive the rows they describe.
* **Version ordering**: extension version strings aren't comparable (pgaudit goes
  `1.7.1 → 16.1`; `bundled` for contrib), so "newest" means *publication order*, like a store
  revision number, plus an explicit `is_latest` flag.

## API design decisions

**Errors: one shape, everywhere.** Every non-2xx response is an
[RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem document
(`application/problem+json`), including 404s for unknown routes, 405s, validation errors and
unhandled exceptions. Clients write one error handler. Validation errors list each field:

```json
{"type": "/problems/validation-error", "title": "Unprocessable Entity", "status": 422,
 "detail": "Request validation failed.", "instance": "/v1/extensions",
 "request_id": "7f04c56e...", "errors": [{"location": "query.limit",
 "message": "Input should be greater than or equal to 1", "code": "greater_than_equal"}]}
```

500s never leak stack traces or SQL. The `request_id` (also in the `X-Request-ID` header
and the JSON access log) links the response to the logged traceback.

**Keyset pagination, not OFFSET.** `OFFSET n` makes Postgres produce and discard `n` rows,
so deep pages get slower in proportion to depth, and rows inserted between requests shift
pages (you get duplicates or gaps). The cursor holds the sort key of the last row, and the
next page is `WHERE name > $last ORDER BY name LIMIT n+1`, which an index answers directly.
Search pages by `(rank DESC, name)`. Cursors are opaque base64 and bound to the
query's filters, so reusing one on a different query returns 400 instead of a confusing page.
Fetching `limit + 1` rows tells us whether a next page exists without a `COUNT(*)`. The next
link is also in a `Link: <...>; rel="next"` header. A test inserts a row mid-pagination and
asserts no duplicates.

**Change feed: a cursor that never skips.** `GET /v1/changes` is the append-only history of
the catalogue: `extension_created/updated/deleted`, `version_published/deleted` and
`latest_changed`. It is the endpoint a mirror, a cache or a "what's new" page polls. A client
pages through it, keeps the last `next_cursor`, and polls with that cursor later to get only
newer events. Unlike the list endpoints, the last page still returns a cursor, because here
it is a resume position, not a "there is more" marker (`has_more` says that).

The obvious implementation, `WHERE id > $last`, loses events. Identity values are handed
out at insert time, not at commit time. If transaction A takes id 10 and commits after B
took id 11, a client that read 11 in between resumes after 11 and never sees 10. Each event
therefore stores its transaction id (`xid8`, `pg_current_xact_id()`), the feed is ordered by
`(xact_id, id)`, and it only shows transactions older than every one still running:

```sql
WHERE xact_id < pg_snapshot_xmin(pg_current_snapshot())
  AND (xact_id, id) > ($cursor_xact, $cursor_id)   -- one range scan on (xact_id, id)
ORDER BY xact_id, id
```

Anything not yet committed has `xact_id` at or above that horizon, and so does every
transaction that starts later, so nothing can ever appear behind a cursor. The price is
latency: an event waits until older open transactions finish. Writes here take
milliseconds, and the app's connections set `idle_in_transaction_session_timeout` so an
abandoned one can't hold the feed back for long. A test
reproduces the race with two real connections and checks that B is withheld until A commits.

Other choices: events are *thin* (the extension name, the version, and a small `data`
object such as the changed field names), so clients fetch the current state instead of
trusting a stale copy in the event. Triggers skip `updated_at`-only bumps and PATCHes that
change nothing. Deleting an extension logs one `extension_deleted`, not one deletion per
cascaded version. Migration 0003 backfills an existing catalogue with `extension_created`
and `version_published` events marked `"backfilled": true`.

**The OpenAPI document is a tested contract.** Clients generate code from
[`openapi.json`](openapi.json), so it has to describe what the API actually sends. FastAPI's
generated document didn't: it listed 422 bodies in a shape the API never returns, typed
every error as `application/json` instead of `application/problem+json`, marked auth as
required on public reads, and left out the `RateLimit-*`, `ETag` and `Link` headers.
`openapi.py` fixes these in one place, and three checks keep the document honest:

1. **Drift:** the committed `openapi.json` must equal what the code generates, so every
   contract change shows up in review as a diff of that file.
2. **Conformance:** [Schemathesis](https://schemathesis.readthedocs.io) generates valid and
   invalid requests from the document for every operation and checks each response:
   status code and content type documented, body matches the schema, `Allow` correct on
   405, and no 5xx.
3. **Compatibility:** CI runs [oasdiff](https://github.com/oasdiff/oasdiff) against the
   previous commit's `openapi.json` and fails on changes that would break existing clients
   (a removed path or field, a narrowed type, a new required parameter). Additive changes
   pass. An intentional break has to be listed in `openapi-breaking-ok.txt`, so the decision
   is reviewed.

The first fuzzing run found real bugs, each now covered by a plain regression test:

* a NUL byte in `?category=` or `?q=` was a **500** (PostgreSQL text cannot hold `\x00`); it
  is now a 422, with the rule stated as a `pattern` in the contract;
* `405` responses listed only one route's methods in `Allow` (`GET` on a path that also
  takes `POST`);
* `?since=0.5` was accepted as a Unix timestamp, although the contract says ISO 8601;
* PATCH was documented as accepting `"summary": null`, which the API rejects;
* the 400 for a malformed JSON body was undocumented.

**Search.** `websearch_to_tsquery` accepts what users type (`"exact phrase"`, `or`,
`-exclude`) and never raises on hostile input; a test throws `'`, `&|!:*` and `\` at it.
Names are indexed with the `simple` config (no stemming, so `pgvector` stays `pgvector`, and
`_` splits tokens so `statements` finds `pg_stat_statements`). Prose is indexed with
`english`. The query ORs both parses, and weights rank name above summary above description.

**"Did you mean": guesses stay separate from results.** Full-text search matches whole words,
so `postgiss` and even `pgcron` (for `pg_cron`) match nothing. When a search's first page is
empty, the response lists up to three similar names, found by `pg_trgm` similarity:

```json
{"items": [], "next_cursor": null, "limit": 20, "suggestions": ["postgis"]}
```

* Mixing fuzzy matches into `items` would hide from clients which rows really matched, and
  would put a second kind of score into the `(rank, name)` cursor. In their own field, a UI
  can offer them as links and a script can ignore them. Adding a field breaks no client.
* The request's filters apply to suggestions too, so following one with the same filters
  never leads to another empty page. A test checks that every name finds itself.
* Successful searches pay nothing: the extra query runs only when there are no results.
* The threshold is `pg_trgm`'s default, 0.3. That catches most one-letter slips and gives no
  suggestions for `kubernetes`. It can miss swapped letters in very short names (`tlree` for
  `ltree`); a lower threshold would catch those but also suggest unrelated names.

**Auth.** Reads are public. Writes need `Authorization: Bearer pgx_<prefix>_<secret>`.
Only `sha256(secret)` is stored. A fast hash is right here: the secret is 256 random bits,
so there is nothing to brute-force, and bcrypt would only add latency to every request.
Lookup is by the indexed prefix, and comparison is constant-time. Keys can be revoked, and
`last_used_at` is updated at most once a minute to avoid a write per request. A key sent on
a *read* is also verified; otherwise a made-up key would get the higher rate limit.

**Rate limiting, shared by every replica.** A token bucket per client (verified API key,
else client IP): 120/min anonymous, 600/min with a key. Unlike fixed windows it allows short
bursts without a "double burst" at window edges. Responses carry
`RateLimit-Limit/Remaining/Reset`, and a 429 adds `Retry-After`. The client IP comes from
uvicorn's proxy-header handling, restricted to `FORWARDED_ALLOW_IPS`, so `X-Forwarded-For`
can't be spoofed to dodge limits.

Buckets kept in process memory give each of N replicas its own copy, so a client gets N
times the limit. The state therefore lives in PostgreSQL, which every replica already
shares, as GCRA (generic cell rate algorithm): the same decisions as a token bucket, stored
as one timestamp per client. Check-and-spend is a single atomic statement, so there is no
read-then-write race between replicas, and the database clock is the only clock:

```sql
INSERT INTO rate_limit_buckets AS b (key, tat) VALUES ($1, statement_timestamp() + $t)
ON CONFLICT (key) DO UPDATE
    SET tat = greatest(b.tat, statement_timestamp()) + $t
    WHERE greatest(b.tat, statement_timestamp()) + $t <= statement_timestamp() + '60s'
RETURNING tat - statement_timestamp()   -- no row returned = denied
```

Details that matter in production:

* The statement runs on the request's own session and **commits immediately**. Otherwise
  the row lock would be held for the whole request, and concurrent requests from one
  client would queue behind each other.
* The table is **UNLOGGED**, so a write per request costs no WAL. Losing it in a crash only
  hands everyone a full bucket. `fillfactor = 70` keeps the per-request update HOT (no
  index write), and full buckets, whose rows carry no information, are swept occasionally.
* The cost is one statement and one commit per request, on a connection the request needs
  anyway. A test runs 20 concurrent sessions against a 5-request bucket and checks that
  exactly 5 get through.

Why not Redis? It is the usual answer, but here it would be a second stateful service to
run, secure and monitor, for a load PostgreSQL handles easily. At much higher request
rates the next step is limiting at the edge, not Redis. `PGEXT_RATE_LIMIT_BACKEND=memory`
keeps the per-process limiter for single-process use.

**HTTP caching.** Detail endpoints send a strong `ETag` (hash of the response bytes, so it is
correct by construction) and answer `If-None-Match` with `304`. The comparison is *weak*,
as RFC 9110 requires: the live deployment showed Render's compressing edge rewriting the
ETag to `W/"..."`, and an exact string match would have meant 304 was never served in
production. `HEAD` is answered for every `GET` route. Lists use a short
`Cache-Control: public, max-age=60`. Writes return `no-store`, `201 + Location`, and `204`
for deletes.

**Observability.** One raw-ASGI middleware handles request IDs, JSON access logs and Prometheus
metrics: `pgext_http_requests_total{method,route,status}`,
`pgext_http_request_duration_seconds` and `pgext_http_requests_in_flight`. Metrics are labelled
by **route template** (`/v1/extensions/{name}`), never the raw path, because raw paths are
unbounded user input and would explode Prometheus cardinality (tested). `/readyz` checks the
database; `/healthz` checks only the process.

**Operational defaults.** A per-connection `statement_timeout` (5 s) means a pathological
query can't pin a pool slot. Migrations set `lock_timeout` and build indexes
`CONCURRENTLY` so they can run against a live database. The container runs as non-root, and
config is env-only (`PGEXT_*`).

## Query tuning

Plans on ~60 seed rows say nothing: everything is a seq scan and fast. So
`scripts/bench.sh` builds a **200k-extension synthetic catalogue** (500k versions, 2.25M
PG-support rows, 1.5M packages), migrated only to `0001`, which has constraint indexes
only. It then runs `EXPLAIN (ANALYZE, BUFFERS)` on the **exact SQL the API emits**:
`scripts/explain_queries.py` calls the real repository functions and captures statements
via a SQLAlchemy event, so the benchmark can't drift from the code. Then it migrates to
`0002` (query indexes), re-runs `ANALYZE`, and measures again. Full plans:
[`docs/tuning/before.txt`](docs/tuning/before.txt), [`docs/tuning/after.txt`](docs/tuning/after.txt).

The data is deliberately skewed: one category holds 0.1% of rows, and a brand-new
**PG 19** is supported by only 0.5% of extensions. That models release day, when
everyone starts asking `?pg=19` and almost nothing matches yet.

| Request (main query) | Before (0001) | After (0002) | What changed |
|---|---|---|---|
| `?q=vector similarity` | 33.9 ms, 16,018 buffers (14,730 from disk) | **6.5 ms**, 4,977 buffers | Seq scan → bitmap scan on `extensions_search_gin` |
| `?pg=19&format=deb` | 52.0 ms → **11.3 ms** by rewrite, 57,042 buffers | **2.8 ms**, 8,032 buffers | Query rewrite (below), then `packages_format_pg_major` |
| `?pg=19` | 10.5 ms, 57,042 buffers | **3.2 ms**, 8,032 buffers | Driven from `version_pg_support_pg_major` instead of walking all names |
| `?category=graph` (rare) | 3.8 ms, 1,971 buffers | **0.015 ms**, 24 buffers | `extensions_category_name` serves filter *and* sort |
| `?pg=18&format=deb` (common), deep page | 0.27 ms | 0.31 ms | No change, and none needed |
| `?category=scheduling` (common), deep page | 0.055 ms | 0.041 ms | No change, and none needed |
| `/v1/compatibility`, deep page | 0.014 ms + 0.09 ms | same | `DISTINCT ON` over PK/unique indexes |

What the numbers taught (and how I chose the indexes):

1. **Selectivity decides, not "is it filtered".** For *common* filters, the planner walks
   the `name` index in order and probes each row with PK lookups. With 20 matches needed
   and most rows matching, it stops after a few dozen rows, so no new index helps. For *rare*
   values the same plan walks all 200k names to find 20 matches. Each index in `0002` exists
   for one selective access path, and `pg_stat_user_indexes` confirmed all four were used.
2. **Constraints enable query rewrites.** With `?pg=19&format=deb` the API originally sent two
   `EXISTS` subqueries. The composite FK `packages(version_id, pg_major) →
   version_pg_support` guarantees a PG-19 package implies PG-19 support, so the first check is
   redundant. Dropping it cut the unindexed time **52 → 11 ms** and the indexed time
   5.4 → 2.8 ms.
3. **Don't select what you don't show.** The list query originally loaded the `search`
   tsvector and `description` for every row. They are now `deferred` in the ORM mapping.
4. **N+1 avoided by construction.** A page of 20 extensions loads its latest versions and PG
   majors in one `= ANY(...)` query served by the partial `extension_versions_one_latest`
   index (0.05–0.15 ms), not 20 queries.
5. **Remaining cost in search** (6.5 ms) is `ts_rank` reading the tsvector of ~5.8k matching
   rows to sort them. Next steps, if needed: a RUM index (ranking from the index) or ranking
   only the top-N GIN candidates.

Reproduce: `./scripts/bench.sh` (about 1 minute).

**Suggestions: GIN or GiST?** Both index `name % $q`. GiST can also return rows already
ordered by similarity (`ORDER BY name <-> $q LIMIT 3`), the textbook choice for "top 3 most
similar". Measured on 200k realistic names ([`docs/tuning/suggest.txt`](docs/tuning/suggest.txt)):

| Search | No index | GiST, ordered | GIN, then sort |
|---|---|---|---|
| `postgiss` | 244 ms | 19.0 ms | **1.3 ms** |
| `pgcron` | 234 ms | **17.0 ms** | 21.3 ms |
| `pg_stat_statments` | 337 ms | 22.0 ms | **19.0 ms** |
| `kubernetes` (no match) | 256 ms | 21.4 ms | **0.3 ms** |
| Index size | | 21 MB | **12 MB** |

GiST read about 2,700 buffers whatever the query, because its lossy signatures rule out few
pages. GIN's cost follows how common the query's trigrams are: cheap for distinctive words,
about the same as GiST when names share prefixes such as `pg_`. GIN is smaller and usually
much faster, so migration `0005` uses it. Reproduce: `./scripts/bench_suggest.sh`.

## Deploy (Render + Neon, free tiers)

The app is a single stateless container. The database is managed Postgres on Neon.

1. **Neon**: create a project in region *AWS Europe Central 1 (Frankfurt)*. Copy the
   **direct** connection string: turn *Connection pooling* off, so the host has no
   `-pooler`. Neon's pooler runs PgBouncer in transaction mode, which would drop the
   per-session `statement_timeout`, and `CREATE INDEX CONCURRENTLY` belongs on a direct
   session anyway. The `postgresql://...?sslmode=require` form is accepted as is.
2. **Render**: *New → Blueprint*, select this repository. [`render.yaml`](render.yaml) defines
   a free Docker web service with `/readyz` as its health check. Paste the Neon string when
   prompted for `PGEXT_DATABASE_URL`. On boot the container runs `alembic upgrade head`, seeds
   an empty catalogue, and starts uvicorn on Render's `$PORT`.
3. **API key**: Render's free tier has no shell, so create keys from your machine against Neon:

   ```bash
   docker compose run --rm -e PGEXT_DATABASE_URL='<neon direct url>' api pgext-catalog create-key "me"
   ```

Free-tier behaviour to know about: the Render service sleeps after ~15 idle minutes (the
first request after that takes ~1 min), and Neon suspends its compute after 5 idle minutes
(adds well under a second). `pool_pre_ping` transparently replaces connections Neon closed
while suspended. A suspended compute also empties the UNLOGGED rate-limit table, which
is harmless: after 5 idle minutes every bucket would be full anyway.

## Deploy with Juju (rock + charm)

The same API, packaged the Ubuntu way: [`rockcraft.yaml`](rockcraft.yaml) builds a
[rock](https://documentation.ubuntu.com/rockcraft/) (an OCI image with Pebble as its
entrypoint), and [`charm/`](charm/) is a Juju charm that operates it on Kubernetes. On a
machine prepared with `sudo concierge prepare -p k8s`:

```bash
rockcraft pack && ./scripts/load_rock.sh
(cd charm && charmcraft fetch-libs && charmcraft pack)
juju add-model pgext       # on arm64, then: juju set-model-constraints arch=arm64
juju deploy ./charm/pgext-catalog-k8s_*.charm --resource api-image=docker.io/library/pgext-catalog:0.1.0
juju deploy postgresql-k8s --channel 16/stable --trust
juju integrate pgext-catalog-k8s postgresql-k8s
juju run pgext-catalog-k8s/0 create-api-key name="my laptop"
juju scale-application pgext-catalog-k8s 3
```

**The rock** uses a `bare` base: Python, the app, CA certificates and Pebble, but no shell or
package manager, and it runs as the unprivileged `_daemon_` user.

**The charm** is written with [ops](https://documentation.ubuntu.com/ops/), without
Charmcraft's FastAPI extension. The choices worth explaining:

* **One reconcile function.** Every event (database ready, password rotated, config changed)
  compares the state Juju describes with the running service and changes only what differs.
  Nothing depends on the order in which events arrive.
* **Every unit migrates, not only the leader.** "The leader runs migrations" is the usual
  advice, but Kubernetes upgrades the highest unit first and the leader is often last, so
  new units would sit waiting. Instead `migrations/env.py` takes a PostgreSQL advisory lock
  and units take turns. It polls `pg_try_advisory_lock`, because a *blocked*
  `pg_advisory_lock` holds a snapshot that `CREATE INDEX CONCURRENTLY` waits for: a
  deadlock. The lock helps any deployment with replicas. Without it, a test starting three
  migrations at once failed with a duplicate-key error.
* **Two health checks that mean different things.** If `/healthz` fails, the process is
  stuck and Pebble restarts it. If `/readyz` fails, the database is unreachable and a restart
  would not help, so the pod only stops receiving traffic.
* **Failures are explained, not raised.** A failed migration sets a `blocked` status that says
  where to look, and is retried on the next `update-status`. Invalid config blocks too, but
  the API keeps serving with the last good settings.

Unit tests (`ops.testing`) run the charm against the rock's real Pebble layer. Integration
tests (Jubilant) deploy it next to the real PostgreSQL charm and check that it serves, that
API keys work, and that scaling to three units, upgrading them and removing the database all
behave.

## Seed data

`src/pgext_catalog/seed_data.py` has 63 hand-curated real extensions: 39 third-party
(PostGIS, pgvector, TimescaleDB, Citus, pg_cron, pg_partman, pgaudit, pg_stat_monitor, …) and
24 contrib modules, across PostgreSQL 14–19. Package rows follow how distro repos behave: for
each PG major only the newest version that supports it ships a package.

All 723 package rows were checked on 2026-12-02 against the live indexes: PGDG apt
(`noble-pgdg`), PGDG yum (`rhel-9-x86_64`, PG 14–19), and the Timescale, Citus and Percona
repositories. Every package name exists for the PG major it is listed under. 701 rows match the
listed version exactly; the other 22 are one format trailing the other (the widest gap is h3:
deb 4.2.3, rpm 4.5.0). Some real-world details the data now reflects:

- **Names that aren't the obvious pattern.** PostGIS rpms are per branch (`postgis37_18`).
  pgaudit's rpms for its 1.x branches carry the branch (`pgaudit16_14`, `pgaudit17_15`).
  Citus debs carry the Citus minor (`postgresql-18-citus-14.3`).
- **Formats that cover different majors.** `rum` and `periods` have debs up to PG 18 but
  rpms only to 17. `oracle_fdw` is deb-only (Oracle client licensing). `pg_auth_mon` is
  rpm-only. `topn` debs come from Citus' repo, not PGDG.
- **Per-major branches.** pgaudit, pg_hint_plan and Apache AGE release one line per PG
  major, so the compatibility matrix gives a different version for each.
- **Release lag.** TimescaleDB has no PG 19 build yet, and stopped at 2.19 for PG 14.

When the deb and rpm builds differ, the newer version is used: one version per (extension,
PG major) is what the API models. Releases older than the newest are upstream history; the
repos no longer carry them, so their PG-major sets aren't repo-verified.

## Project layout

```text
src/pgext_catalog/
  main.py           app factory, middleware, routers
  openapi.py        the published contract (problem+json, headers, auth)
  api/              HTTP layer (validation, status codes, headers), no SQL
  repository.py     all SQL
  models.py         ORM mapping (migrations own the schema)
  schemas.py        public request/response contract (drives OpenAPI)
  errors.py         RFC 9457 problem details
  pagination.py     opaque keyset cursors
  auth.py           API keys
  ratelimit.py      token bucket (GCRA in Postgres, or in memory)
  observability.py  request id, Prometheus metrics, JSON access log
  cli.py            seed / create-key / revoke-key / list-keys
migrations/         Alembic; 0001 schema, 0002 query-driven indexes (CONCURRENTLY),
                    0003 change log (catalog_events + triggers, with backfill)
                    0004 shared rate-limit buckets (UNLOGGED), 0005 trigram
                    index on names (suggestions)
tests/              unit + integration (real Postgres, transaction-per-test rollback)
scripts/            bench data + EXPLAIN harness, rock loader
rockcraft.yaml      the API as a rock
charm/              Juju charm for Kubernetes (ops), with unit and integration tests
```

## CI

GitHub Actions runs ruff lint and format checks; pytest against **PostgreSQL 16, 17 and 18**
(service containers), including the contract tests; a migration downgrade-to-base/upgrade
round trip; an oasdiff breaking-change check of `openapi.json`; and a Docker build
smoke-tested with `docker compose up --wait` plus real requests. A second workflow runs when
the app or its packaging changes: it packs the rock and the charm, then deploys them with
PostgreSQL on Canonical Kubernetes.
