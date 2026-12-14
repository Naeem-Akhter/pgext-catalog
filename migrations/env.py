import time
from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.pool import NullPool

from pgext_catalog.config import get_settings
from pgext_catalog.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(url=get_settings().database_url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


MIGRATION_LOCK = 7_238_401_955  # arbitrary, but must never change
LOCK_WAIT_SECONDS = 300


def wait_for_migration_lock(connection: Connection) -> None:
    """Let one process migrate at a time: replicas start together and all run this.

    Whoever waits finds the work done and upgrades nothing. Polling with pg_try_ is
    deliberate: a blocked pg_advisory_lock() is a running statement that holds a snapshot,
    CREATE INDEX CONCURRENTLY waits for old snapshots to go away, and so the two deadlock."""
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while not connection.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": MIGRATION_LOCK}):
        connection.rollback()  # don't hold a snapshot while sleeping either
        if time.monotonic() > deadline:
            raise TimeoutError("another process has held the migration lock for too long")
        time.sleep(0.5)
    connection.commit()


def run_migrations_online() -> None:
    # NullPool: closing the connection ends the session, which releases the advisory lock
    # even if a migration fails.
    engine = create_engine(get_settings().database_url, poolclass=NullPool)
    with engine.connect() as connection:
        wait_for_migration_lock(connection)
        # Fail fast instead of queueing behind a long-running query holding a lock.
        connection.exec_driver_sql("SET lock_timeout = '5s'")
        # End the implicit transaction the SET opened (the setting is session-level and
        # persists) so Alembic owns transaction boundaries, which autocommit_block() needs.
        connection.commit()
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
