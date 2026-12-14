"""Which trigram index serves "did you mean" best? Reproduces docs/tuning/suggest.txt.

bench_data.sql is no use here: its names (ext_000123) share nearly all their trigrams. This
loads 200k pronounceable, extension-like names into an empty migrated database, then times
the statement repository.suggest_names() really sends under each index.

    ./scripts/bench_suggest.sh
"""

import re

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from pgext_catalog import repository as repo
from pgext_catalog.db import get_engine

QUERIES = [
    "postgiss",
    "pgcron",
    "pg_stat_statments",
    "kubernetes",
    "xqzwvk",
    "a machine learning extension for time series",
]

LOAD = """
INSERT INTO extensions (name, summary, category, source)
SELECT DISTINCT p || a || s || b || '_' || tail, 'Synthetic', 'testing', 'third_party'
FROM (
    SELECT (array['pg_', 'pg_', 'pg', '', ''])[1 + floor(random() * 5)::int] AS p,
           (array['stat','cron','part','audit','time','vector','geo','graph','json','hash',
                  'tree','text','trgm','repl','logic','index','cache','bloat','sched','crypt',
                  'uuid','fdw','mysql','oracle','redis','mongo','kafka','queue','lock','wait',
                  'plan','hint','sample','track','monitor','backup','shard','column','compress',
                  'similar'])[1 + floor(random() * 40)::int] AS a,
           (array['_', '_', ''])[1 + floor(random() * 3)::int] AS s,
           (array['man','scale','store','ix','db','log','gis','ly','er','set','map','view',
                  'gen','kit','lite','plus','ify','sync','flow','base','hub','ops','meter',
                  'guard','scan','pack','link','dump','load','walk'])
               [1 + floor(random() * 30)::int] AS b,
           chr(97 + floor(random() * 26)::int) || substr('aeiou', 1 + floor(random() * 5)::int, 1)
               || chr(97 + floor(random() * 26)::int)
               || substr('aeiou', 1 + floor(random() * 5)::int, 1)
               || chr(97 + floor(random() * 26)::int) AS tail
    FROM generate_series(1, 200000)
) parts
ON CONFLICT DO NOTHING
"""

KNN = "SELECT name FROM extensions WHERE name %% %(q)s ORDER BY name <-> %(q)s, name LIMIT 3"
DROP = "DROP INDEX IF EXISTS extensions_name_trgm"
CREATE = "CREATE INDEX extensions_name_trgm ON extensions USING "


def api_statement(engine, q: str) -> tuple[str, dict]:
    captured = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        captured.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture)
    with Session(engine) as s:
        repo.suggest_names(s, repo.ListFilters(q=q))
    event.remove(engine, "before_cursor_execute", capture)
    return captured[-1]


def explain(engine, sql: str, params: dict) -> tuple[float, list[str]]:
    """Fastest of five runs, so every variant is measured warm."""
    runs = []
    with engine.connect() as c:
        c.exec_driver_sql("SET max_parallel_workers_per_gather = 0")
        for _ in range(5):
            plan = [r[0] for r in c.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + sql, params)]
            ms = float(re.search(r"Execution Time: ([\d.]+)", plan[-1]).group(1))
            runs.append((ms, plan))
    return min(runs, key=lambda r: r[0])


def main() -> None:
    engine = get_engine()
    with engine.begin() as c:
        c.execute(text("SET LOCAL statement_timeout = 0"))
        c.execute(text("ALTER TABLE extensions DISABLE TRIGGER USER"))  # no change-feed rows
        c.execute(text("SELECT setseed(0.42)"))
        print("names loaded:", c.execute(text(LOAD)).rowcount)

    sample = None
    for title, ddl, knn in [
        ("no index", None, False),
        ("GiST, ordered by <-> from the index", "gist (name gist_trgm_ops)", True),
        ("GIN (shipped in 0005)", "gin (name gin_trgm_ops)", False),
    ]:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.execute(text("SET statement_timeout = 0"))
            c.execute(text(DROP))
            if ddl:
                c.execute(text(CREATE + ddl))
            c.execute(text("VACUUM ANALYZE extensions"))
            size = c.scalar(
                text("SELECT pg_size_pretty(pg_relation_size(to_regclass('extensions_name_trgm')))")
            )
        print(f"\n=== {title}" + (f", {size}" if ddl else ""))
        for q in QUERIES:
            sql, params = (KNN, {"q": q}) if knn else api_statement(engine, q)
            ms, plan = explain(engine, sql, params)
            buffers = next(line.strip() for line in plan if "Buffers:" in line)
            print(f"{ms:9.2f} ms  {buffers:<40} {q}")
            if q == "postgiss":
                sample = (sql, plan)
    print("\n--- plan for 'postgiss' with GIN\n" + sample[0] + "\n" + "\n".join(sample[1]))


if __name__ == "__main__":
    main()
