"""Shared setup for tests that need PostgreSQL."""

import unittest
from datetime import date
from pathlib import Path

try:
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session
except ImportError:
    raise unittest.SkipTest("database packages are not installed; see README.md") from None

from tfsa.models import Kind, ResidencyPeriod
from tfsa.storage import repository as repo
from tfsa.storage.config import setting

URL = setting("TEST_DATABASE_URL")
IN, OUT = Kind.CONTRIBUTION, Kind.WITHDRAWAL
BORN = date(1980, 1, 1)
ALWAYS = [ResidencyPeriod(BORN)]


@unittest.skipUnless(URL, "TEST_DATABASE_URL is not set; see README.md")
class DatabaseTest(unittest.TestCase):
    """Each test runs in a transaction that is undone afterwards."""

    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(URL)
        cls.addClassCleanup(cls.engine.dispose)
        # Everything in this database is erased, so refuse to touch any other one.
        if not cls.engine.url.database.endswith("_test"):
            raise RuntimeError("TEST_DATABASE_URL must name a database ending in _test")
        with cls.engine.begin() as connection:
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
            config = Config(Path(__file__).parents[1] / "alembic.ini")
            config.attributes["connection"] = connection
            # Going down and up again proves the migration can be reversed.
            command.upgrade(config, "head")
            command.downgrade(config, "base")
            command.upgrade(config, "head")

    def setUp(self):
        self.connection = self.engine.connect()
        self.addCleanup(self.connection.close)
        outer = self.connection.begin()
        self.addCleanup(lambda: outer.is_active and outer.rollback())
        self.session = Session(self.connection, join_transaction_mode="create_savepoint")
        self.addCleanup(self.session.close)

    def make_user(self, born=BORN, residency=ALWAYS):
        user = repo.add_user(self.session, born, residency)
        return user.id, repo.add_account(self.session, user.id, "Wealthsimple", "TFSA").id

    def report(self, user_id, as_of=date(2026, 12, 1)):
        self.session.expire_all()  # Read from the database, not from memory.
        return repo.room_report(self.session, user_id, as_of)

    def room(self, user_id, as_of=date(2026, 12, 1)):
        return self.report(user_id, as_of).headline.available_room
