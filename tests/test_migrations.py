"""Several replicas may start at once, and each one runs `alembic upgrade head`."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.integration
def test_concurrent_upgrades_of_an_empty_database(engine: Engine):
    name = "pgext_migrations_test"
    url = engine.url.set(database=name)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
        admin.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        admin.execute(text(f"CREATE DATABASE {name}"))
        try:
            env = {
                **os.environ,
                "PGEXT_DATABASE_URL": url.render_as_string(hide_password=False),
            }
            replicas = [
                subprocess.Popen(
                    [sys.executable, "-m", "alembic", "upgrade", "head"],
                    cwd=ROOT,
                    env=env,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for _ in range(3)
            ]
            errors = [p.communicate(timeout=60)[1] for p in replicas]
            assert [p.returncode for p in replicas] == [0, 0, 0], "\n".join(errors)

            target = create_engine(url)
            with target.connect() as c:
                assert len(c.execute(text("SELECT version_num FROM alembic_version")).all()) == 1
                # A failed CREATE INDEX CONCURRENTLY leaves an invalid index behind.
                invalid = text("SELECT count(*) FROM pg_index WHERE NOT indisvalid")
                assert c.scalar(invalid) == 0
            target.dispose()
        finally:
            admin.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
