"""Runs migrations against DATABASE_URL, or against a connection the tests pass in."""

from alembic import context
from sqlalchemy import create_engine

from tfsa.storage.config import database_url
from tfsa.storage.tables import Base


def run(connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    # Prints the SQL without connecting: alembic upgrade head --sql
    context.configure(
        dialect_name="postgresql", target_metadata=Base.metadata, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()
elif (given := context.config.attributes.get("connection")) is not None:
    run(given)
else:
    with create_engine(database_url()).connect() as connection:
        run(connection)
