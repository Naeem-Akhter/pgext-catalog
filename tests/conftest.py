"""Integration tests run against a real PostgreSQL, never SQLite or mocks: the features under
test (tsvector search, partial unique indexes, composite FKs, DISTINCT ON, FOR UPDATE) don't
exist elsewhere.

Isolation: the test database is migrated and seeded once per session; every test runs
inside a transaction that is rolled back afterwards, so tests see the seed data, can write
freely, and leave no trace. The app's own commits become SAVEPOINT releases.
"""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import settings as hypothesis_settings
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.orm import Session

from pgext_catalog.auth import generate_key
from pgext_catalog.cli import seed
from pgext_catalog.config import get_settings
from pgext_catalog.db import get_session
from pgext_catalog.main import create_app
from pgext_catalog.models import ApiKey
from pgext_catalog.ratelimit import limiter

ROOT = Path(__file__).resolve().parents[1]

# Property-based tests (test_contract.py) run in a read-only container: keep Hypothesis's
# example database in memory instead of trying to write .hypothesis/.
hypothesis_settings.register_profile("default", database=None)
hypothesis_settings.load_profile("default")


def _require_db() -> str:
    url = os.environ.get("PGEXT_DATABASE_URL")
    if not url:
        pytest.skip("integration test: set PGEXT_DATABASE_URL to a disposable database")
    return url


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    url = _require_db()
    db_name = make_url(url).database
    assert db_name and db_name.endswith("_test"), "refusing to run against a non-_test database"

    admin_url = os.environ.get("PGEXT_TEST_ADMIN_URL") or str(
        # str(URL) masks the password as "***"; render it explicitly.
        make_url(url).set(database="postgres").render_as_string(hide_password=False)
    )
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    admin.dispose()

    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    eng = create_engine(url)
    with Session(eng) as s:
        seed(s, if_empty=False)
    yield eng
    eng.dispose()


@pytest.fixture
def connection(engine: Engine) -> Iterator[Connection]:
    conn = engine.connect()
    trans = conn.begin()
    try:
        yield conn
    finally:
        trans.rollback()
        conn.close()


@pytest.fixture
def db(connection: Connection) -> Iterator[Session]:
    session = Session(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    yield session
    session.close()


@pytest.fixture
def app(db: Session) -> FastAPI:
    """The app wired to the test transaction."""
    app = create_app()

    def _session() -> Iterator[Session]:
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise

    app.dependency_overrides[get_session] = _session
    return app


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    limiter.reset()
    with TestClient(app) as c:
        yield c
    limiter.reset()


@pytest.fixture
def api_key(db: Session) -> str:
    full, prefix, digest = generate_key()
    db.add(ApiKey(name="tests", key_prefix=prefix, key_hash=digest))
    db.flush()
    return full


@pytest.fixture
def auth(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


@pytest.fixture
def settings(monkeypatch):
    """Mutable view of the cached settings; changes are undone after the test."""
    s = get_settings()

    def set_(**kw):
        for k, v in kw.items():
            monkeypatch.setattr(s, k, v)

    return set_
