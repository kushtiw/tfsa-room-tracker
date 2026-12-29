"""Finds the database connection settings."""

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def setting(name: str) -> str | None:
    """Read a setting from the environment, or from the project's .env file."""
    if value := os.environ.get(name):
        return value
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() == name:
                return value.strip()
    return None


def database_url() -> str:
    url = setting("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Run: python scripts/setup_database.py")
    return url
