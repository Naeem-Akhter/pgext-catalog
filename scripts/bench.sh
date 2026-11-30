#!/usr/bin/env bash
# Reproduce the README "Query tuning" numbers:
#   1. fresh database at migration 0001 (constraint indexes only) + 200k synthetic rows
#   2. EXPLAIN ANALYZE the API's real queries          -> docs/tuning/before.txt
#   3. migrate to head (0002 query indexes), ANALYZE    -> docs/tuning/after.txt
set -euo pipefail
cd "$(dirname "$0")/.."
DB=pgext_bench
URL=postgresql+psycopg://pgext:pgext@db:5432/$DB
psql() { docker compose exec -T db psql -U pgext -v ON_ERROR_STOP=1 "$@"; }
run() { docker compose run --rm -T -v "$PWD/scripts:/app/scripts:ro" -e PGEXT_DATABASE_URL=$URL api "$@"; }

docker compose up -d --wait db
psql -d postgres -qc "DROP DATABASE IF EXISTS $DB" -c "CREATE DATABASE $DB"
run alembic upgrade 0001
psql -d $DB -q < scripts/bench_data.sql
mkdir -p docs/tuning
run python scripts/explain_queries.py > docs/tuning/before.txt
run alembic upgrade head
psql -d $DB -qc "ANALYZE"
run python scripts/explain_queries.py > docs/tuning/after.txt
grep -E '^(===|--- query)' docs/tuning/before.txt > /tmp/b.$$; grep -E '^(===|--- query)' docs/tuning/after.txt > /tmp/a.$$
paste -d'|' /tmp/b.$$ /tmp/a.$$ | sed 's/|/   ->   /'; rm -f /tmp/[ab].$$
