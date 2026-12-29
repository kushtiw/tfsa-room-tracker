"""Creates the project's databases and its own login, then builds the tables.

Asks for the PostgreSQL administrator password, uses it once and never saves it.
The project's login gets a random password, saved only in .env, which Git ignores.
"""

import argparse
import getpass
import os
import secrets
import sys
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
ROLE = "tfsa"
DATABASES = {"DATABASE_URL": "tfsa", "TEST_DATABASE_URL": "tfsa_test"}


def main() -> None:
    parser = argparse.ArgumentParser(description="Set up the local database.")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--admin", default="postgres")
    args = parser.parse_args()

    if ENV_FILE.exists():
        sys.exit(".env already exists, so setup has probably been done. Nothing was changed.")

    admin_password = getpass.getpass(f"Password for the PostgreSQL user '{args.admin}': ")
    password = secrets.token_urlsafe(24)
    try:
        connection = psycopg.connect(
            host=args.host,
            port=args.port,
            user=args.admin,
            password=admin_password,
            dbname="postgres",
            autocommit=True,
        )
    except psycopg.OperationalError as error:
        sys.exit(f"Could not connect. Check the password and try again.\n{error}")

    with connection:
        role = sql.Identifier(ROLE)
        exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [ROLE]).fetchone()
        statement = "ALTER ROLE {} LOGIN PASSWORD {}" if exists else "CREATE ROLE {} LOGIN PASSWORD {}"
        connection.execute(sql.SQL(statement).format(role, sql.Literal(password)))
        for name in DATABASES.values():
            if connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name]).fetchone():
                print(f"Database {name} already exists; keeping it.")
                continue
            connection.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), role)
            )
            print(f"Created database {name}.")

    urls = {
        key: f"postgresql+psycopg://{ROLE}:{password}@{args.host}:{args.port}/{name}"
        for key, name in DATABASES.items()
    }
    ENV_FILE.write_text("".join(f"{k}={v}\n" for k, v in urls.items()), encoding="utf-8")

    os.environ["DATABASE_URL"] = urls["DATABASE_URL"]
    command.upgrade(Config(ROOT / "alembic.ini"), "head")
    print("Built the tables. The connection settings are in .env.")


if __name__ == "__main__":
    main()
