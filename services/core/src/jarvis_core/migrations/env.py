"""Alembic environment (online mode only; we always have a database)."""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, pool

from jarvis_core.db.models import Base

config = context.config
target_metadata = Base.metadata


def run_migrations_online() -> None:
    """Run migrations in a single transaction."""
    url = config.get_main_option("sqlalchemy.url")
    if not url:
        msg = "sqlalchemy.url is not configured"
        raise RuntimeError(msg)
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            transaction_per_migration=False,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    msg = "offline migrations are not supported"
    raise RuntimeError(msg)
run_migrations_online()
