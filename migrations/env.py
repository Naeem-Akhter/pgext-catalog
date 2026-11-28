from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine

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


def run_migrations_online() -> None:
    engine = create_engine(get_settings().database_url)
    with engine.connect() as connection:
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
