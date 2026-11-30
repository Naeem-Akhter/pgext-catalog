"""EXPLAIN (ANALYZE, BUFFERS) the exact SQL the API runs for representative requests.

Rather than hand-copying SQL (which drifts from the code), this calls the real repository
functions, captures every statement SQLAlchemy sends, and re-runs each one under EXPLAIN.

    PGEXT_DATABASE_URL=... python scripts/explain_queries.py [--summary]
"""

import re
import sys

from sqlalchemy import event
from sqlalchemy.orm import Session

from pgext_catalog import repository as repo
from pgext_catalog.db import get_engine

ALL_PG = [14, 15, 16, 17, 18]

SCENARIOS = {
    "search: GET /v1/extensions?q=vector similarity": lambda s: repo.list_extensions(
        s, repo.ListFilters(q="vector similarity"), 20, None
    ),
    "filter: GET /v1/extensions?pg=18&format=deb (deep page)": lambda s: repo.list_extensions(
        s, repo.ListFilters(pg=18, format="deb"), 20, ["ext_150000"]
    ),
    "facet: GET /v1/extensions?category=scheduling (deep page)": lambda s: repo.list_extensions(
        s, repo.ListFilters(category="scheduling"), 20, ["ext_150000"]
    ),
    "rare filter: GET /v1/extensions?pg=19&format=deb": lambda s: repo.list_extensions(
        s, repo.ListFilters(pg=19, format="deb"), 20, None
    ),
    "rare filter: GET /v1/extensions?pg=19": lambda s: repo.list_extensions(
        s, repo.ListFilters(pg=19), 20, None
    ),
    "rare facet: GET /v1/extensions?category=graph": lambda s: repo.list_extensions(
        s, repo.ListFilters(category="graph"), 20, None
    ),
    "matrix: GET /v1/compatibility (deep page)": lambda s: repo.catalog_matrix(
        s, ALL_PG, 20, "ext_150000", None
    ),
}


def main() -> None:
    summary_only = "--summary" in sys.argv
    engine = get_engine()
    captured: list[tuple[str, dict]] = []
    capturing = True

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, parameters, context, executemany):
        if capturing and statement.lstrip().upper().startswith("SELECT"):
            captured.append((statement, parameters))

    for title, run in SCENARIOS.items():
        captured.clear()
        capturing = True
        with Session(engine) as s:
            run(s)
        capturing = False
        print(f"\n=== {title}")
        for i, (sql, params) in enumerate(captured, 1):
            with engine.connect() as c:
                c.exec_driver_sql("SET max_parallel_workers_per_gather = 0")  # stable timings
                c.exec_driver_sql("SELECT 1 FROM extensions LIMIT 1")  # warm
                plan = [
                    r[0]
                    for r in c.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + sql, params or {})
                ]
            ms = next(
                m.group(1) for line in plan if (m := re.search(r"Execution Time: ([\d.]+)", line))
            )
            if summary_only:
                print(f"  query {i}: {ms} ms   top node: {plan[0].strip()[:90]}")
            else:
                print(f"--- query {i} ({ms} ms)\n{sql}\n" + "\n".join(plan))


if __name__ == "__main__":
    main()
