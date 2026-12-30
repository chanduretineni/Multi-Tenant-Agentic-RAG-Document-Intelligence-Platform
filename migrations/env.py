from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.config import get_settings
from app.db import models  # noqa: F401  (register tables on Base.metadata)
from app.db.base import Base

config = context.config
if config.config_file_name is not None:
    # Keep structlog/app logging intact when invoked programmatically (tests).
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _url() -> str:
    # Tests point Alembic at a throwaway database through this attribute.
    override = config.attributes.get("sqlalchemy_url")
    return str(override) if override else get_settings().DATABASE_URL_SYNC


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # Plain engine on purpose: the vector extension does not exist yet on a fresh database,
    # so register_vector (session_sync) must not run on migration connections.
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
