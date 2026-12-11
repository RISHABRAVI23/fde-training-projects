"""Alembic's entry point: connects to the database and runs migrations.

The database URL comes from DATABASE_URL (required: see notes_api.db.database_url), not from
alembic.ini, so the same migrations run against `notes`, `notes_test` or any other database:
    alembic upgrade head                                   # whatever DATABASE_URL points at
    DATABASE_URL=postgresql+psycopg://.../notes_test alembic upgrade head
"""

from logging.config import fileConfig

from alembic import context
from notes_api.db import Base, database_url, include_in_migrations
from sqlalchemy import create_engine, pool

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# The models' metadata: autogenerate compares this with the real database.
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """`alembic upgrade head --sql`: print the SQL instead of running it."""
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        include_object=include_in_migrations,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Connect and run the migrations, all inside one transaction."""
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_in_migrations,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
