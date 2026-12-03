from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from .config import get_settings


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    engine = create_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_pool_size,
        pool_pre_ping=True,
        connect_args={"application_name": "pgext-catalog"},
    )
    timeout = settings.db_statement_timeout_ms

    @event.listens_for(engine, "connect")
    def _set_session_defaults(dbapi_conn, _record):  # pragma: no cover - trivial
        # A runaway query must never hold a pool slot forever on a public API.
        with dbapi_conn.cursor() as cur:
            cur.execute(f"SET statement_timeout = {int(timeout)}")
            # An abandoned open transaction would also hold back the change feed's
            # visibility horizon (repository.list_changes), so don't let one linger.
            cur.execute("SET idle_in_transaction_session_timeout = '30s'")
        dbapi_conn.commit()

    return engine


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False, autoflush=False)


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session (one transaction) per request."""
    session = _session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
