#!/usr/bin/env bash
# Compare trigram indexes for "did you mean" suggestions -> docs/tuning/suggest.txt
set -euo pipefail
cd "$(dirname "$0")/.."
DB=pgext_bench_suggest
psql() { docker compose exec -T db psql -U pgext -d postgres -v ON_ERROR_STOP=1 -q "$@"; }
run() {
  docker compose run --rm -T -v "$PWD/scripts:/app/scripts:ro" \
    -e PGEXT_DATABASE_URL=postgresql+psycopg://pgext:pgext@db:5432/$DB api "$@"
}

docker compose up -d --wait db
psql -c "DROP DATABASE IF EXISTS $DB" -c "CREATE DATABASE $DB"
run alembic upgrade head
run python scripts/bench_suggest.py | tee docs/tuning/suggest.txt
psql -c "DROP DATABASE $DB"
