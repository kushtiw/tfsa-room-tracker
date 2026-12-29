"""Tests the tables and storage code on a real PostgreSQL test database."""

import unittest
from datetime import date
from decimal import Decimal as D
from pathlib import Path

try:
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from sqlalchemy import create_engine, inspect, select, text
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
except ImportError:
    raise unittest.SkipTest("database packages are not installed; see README.md") from None

from tfsa.limits import ANNUAL_LIMITS
from tfsa.models import CraFigure, Kind, ResidencyPeriod
from tfsa.storage import repository as repo
from tfsa.storage.config import setting
from tfsa.storage.tables import (
    AnnualLimitRow,
    Base,
    ImportRecord,
    ImportRow,
    ResidencyPeriodRow,
    RowStatus,
    TransactionRow,
    YearConfirmationRow,
)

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


class Tables(DatabaseTest):
    def test_migration_matches_the_table_definitions(self):
        context = MigrationContext.configure(self.connection)
        self.assertEqual(compare_metadata(context, Base.metadata), [])
        found = inspect(self.connection)
        for table in Base.metadata.sorted_tables:
            expected = {
                str(c.name) for c in table.constraints if type(c).__name__ == "CheckConstraint"
            }
            actual = {c["name"].split("_")[-1] for c in found.get_check_constraints(table.name)}
            self.assertEqual({name.split("_")[-1] for name in expected}, actual, table.name)

    def test_limits_match_the_code(self):
        rows = self.session.scalars(select(AnnualLimitRow))
        self.assertEqual({r.year: r.amount for r in rows}, ANNUAL_LIMITS)

    def test_database_rejects_overlapping_residency(self):
        user_id, _ = self.make_user(residency=[ResidencyPeriod(BORN, date(2020, 1, 1))])
        with self.assertRaises(IntegrityError), self.session.begin_nested():
            repo.add_residency_period(
                self.session, user_id, ResidencyPeriod(date(2020, 1, 1))
            )
        repo.add_residency_period(self.session, user_id, ResidencyPeriod(date(2020, 1, 2)))
        other, _ = self.make_user()  # The same dates are fine for someone else.
        self.assertNotEqual(user_id, other)

    def test_database_rejects_bad_transactions(self):
        _, account = self.make_user()
        good = dict(account_id=account, kind="contribution", amount=5,
                    transaction_date=date(2026, 1, 10), source="manual")
        bad = (dict(amount=-1), dict(transaction_date=None), dict(kind="gift"),
               dict(no_room_effect_reason="  "), dict(source="guess"))
        insert = text(
            "INSERT INTO transactions (account_id, kind, amount, transaction_date, source,"
            " no_room_effect_reason) VALUES (:account_id, :kind, :amount, :transaction_date,"
            " :source, :no_room_effect_reason)"
        )
        good.setdefault("no_room_effect_reason", None)
        self.session.execute(insert, good)
        for change in bad:
            with self.subTest(change), self.assertRaises(IntegrityError):
                with self.session.begin_nested():
                    self.session.execute(insert, good | change)

    def test_import_rows_keep_the_original_and_share_a_transaction(self):
        user_id, account = self.make_user()
        txn = repo.add_manual_transaction(
            self.session, user_id, account, IN, D(500), date(2026, 3, 1))
        raw = {"net_cash_amount": "500", "description": "Dépôt"}
        for status in (RowStatus.ADDED, RowStatus.DUPLICATE):
            record = ImportRecord(account_id=account, filename="a.csv")
            self.session.add(record)
            self.session.flush()
            self.session.add(ImportRow(import_id=record.id, row_number=1, raw_data=raw,
                                       fingerprint="f", status=status, transaction_id=txn.id))
        self.session.flush()
        self.session.expire_all()
        rows = self.session.scalars(select(ImportRow)).all()
        self.assertEqual([r.raw_data for r in rows], [raw, raw])
        self.assertEqual({r.transaction_id for r in rows}, {txn.id})


class Storage(DatabaseTest):
    def test_saved_data_gives_the_same_answer_as_the_calculation(self):
        user_id, account = self.make_user()
        self.assertEqual(self.room(user_id), D(109000))
        second = repo.add_account(self.session, user_id, "Other Bank", "Old TFSA").id
        repo.add_manual_transaction(
            self.session, user_id, account, IN, D("5000.25"), date(2026, 2, 1))
        repo.add_manual_transaction(
            self.session, user_id, second, OUT, D(1000), date(2026, 3, 1))
        self.assertEqual(self.room(user_id), D("103999.75"))
        self.assertEqual(self.room(user_id, date(2027, 1, 1)), D("112499.75"))

    def test_limits_come_from_the_database(self):
        user_id, _ = self.make_user()
        with self.assertRaises(ValueError):
            self.room(user_id, date(2028, 1, 1))
        self.session.add(AnnualLimitRow(year=2028, amount=D(7500)))
        self.session.flush()
        self.assertEqual(self.room(user_id, date(2028, 1, 1)), D(124000))

    def test_users_cannot_reach_each_other(self):
        owner, account = self.make_user()
        other, _ = self.make_user()
        txn = repo.add_manual_transaction(
            self.session, owner, account, IN, D(500), date(2026, 3, 1))
        repo.confirm_year(self.session, owner, 2026)
        repo.update_transaction(self.session, owner, txn.id, amount=D(600))
        warning = repo.open_warnings(self.session, owner)[0]
        attempts = (
            lambda: repo.add_manual_transaction(
                self.session, other, account, IN, D(1), date(2026, 3, 1)),
            lambda: repo.update_transaction(self.session, other, txn.id, amount=D(1)),
            lambda: repo.delete_transaction(self.session, other, txn.id),
            lambda: repo.dismiss_warning(self.session, other, warning.id),
        )
        for attempt in attempts:
            with self.assertRaises(repo.NotFound):
                attempt()
        self.assertEqual(self.room(other), D(109000))
        self.assertEqual(self.room(owner), D(108400))

    def test_deleted_transaction_is_kept_but_not_counted(self):
        user_id, account = self.make_user()
        txn_id = repo.add_manual_transaction(
            self.session, user_id, account, IN, D(500), date(2026, 3, 1)).id
        repo.delete_transaction(self.session, user_id, txn_id)
        self.assertEqual(self.room(user_id), D(109000))
        self.assertIsNotNone(self.session.get(TransactionRow, txn_id).deleted_at)
        with self.assertRaises(repo.NotFound):
            repo.update_transaction(self.session, user_id, txn_id, amount=D(1))

    def test_rejected_edit_changes_nothing(self):
        user_id, account = self.make_user()
        txn = repo.add_manual_transaction(
            self.session, user_id, account, IN, D(500), date(2026, 3, 1))
        with self.assertRaises(ValueError):
            repo.update_transaction(
                self.session, user_id, txn.id, amount=D(700), transaction_date=None)
        with self.assertRaises(ValueError):
            repo.update_transaction(self.session, user_id, txn.id, source="import")
        self.session.flush()
        self.assertEqual(self.room(user_id), D(108500))
        self.assertFalse(self.session.get(TransactionRow, txn.id).user_edited)

    def test_late_changes_warn_but_keep_the_confirmation(self):
        user_id, account = self.make_user()
        repo.confirm_year(self.session, user_id, 2025)
        repo.confirm_year(self.session, user_id, 2026)
        repo.confirm_year(self.session, user_id, 2026)  # Confirming twice is harmless.
        self.assertEqual(repo.open_warnings(self.session, user_id), [])

        txn = repo.add_manual_transaction(
            self.session, user_id, account, IN, D(500), date(2026, 3, 1))
        repo.update_transaction(self.session, user_id, txn.id, amount=D(600))
        self.assertEqual([w.year for w in repo.open_warnings(self.session, user_id)], [2026])

        # Moving it to another year affects both years.
        repo.update_transaction(
            self.session, user_id, txn.id, transaction_date=date(2025, 3, 1))
        warnings = repo.open_warnings(self.session, user_id)
        self.assertEqual([w.year for w in warnings], [2025, 2026])
        years = self.session.scalars(select(YearConfirmationRow.year)).all()
        self.assertEqual(sorted(years), [2025, 2026])

        for warning in warnings:
            repo.dismiss_warning(self.session, user_id, warning.id)
        self.assertEqual(repo.open_warnings(self.session, user_id), [])
        repo.delete_transaction(self.session, user_id, txn.id)
        self.assertEqual([w.year for w in repo.open_warnings(self.session, user_id)], [2025])

    def test_only_eligible_years_can_be_confirmed(self):
        user_id, _ = self.make_user(born=date(2008, 6, 1))
        with self.assertRaises(ValueError):
            repo.confirm_year(self.session, user_id, 2025)
        repo.confirm_year(self.session, user_id, 2026)
        self.assertFalse(self.report(user_id).is_unverified)

    def test_latest_cra_figure_is_used_and_all_are_kept(self):
        user_id, _ = self.make_user()
        for amount, day in ((20000, date(2026, 1, 5)), (15000, date(2026, 4, 1)),
                            (14000, date(2026, 4, 1))):
            repo.add_cra_figure(self.session, user_id, CraFigure(2026, D(amount), day))
        self.assertEqual(self.room(user_id), D(14000))
        self.assertEqual(self.room(user_id, date(2026, 2, 1)), D(20000))

    def test_confirmed_transfers(self):
        user_id, account = self.make_user()
        out = repo.add_manual_transaction(
            self.session, user_id, account, Kind.TRANSFER_OUT, D(10000), date(2026, 2, 1))
        into = repo.add_manual_transaction(
            self.session, user_id, account, Kind.TRANSFER_IN, D(9850), date(2026, 2, 8))
        self.assertEqual(self.room(user_id), D(99150))
        with self.assertRaises(ValueError):
            repo.confirm_transfer(self.session, user_id, out_id=into.id)
        with self.assertRaises(ValueError):
            repo.confirm_transfer(self.session, user_id)
        repo.confirm_transfer(self.session, user_id, out_id=out.id, in_id=into.id)
        self.assertEqual(self.room(user_id), D(109000))
        with self.assertRaises(ValueError):
            repo.confirm_transfer(self.session, user_id, in_id=into.id)

    def test_foreign_amount_is_incomplete_until_the_cad_value_is_entered(self):
        user_id, account = self.make_user()
        txn = repo.add_manual_transaction(
            self.session, user_id, account, IN, None, date(2026, 3, 1),
            original_amount=D(1000), currency="USD")
        self.assertTrue(self.report(user_id).is_incomplete)
        repo.update_transaction(self.session, user_id, txn.id, amount=D("1400.10"))
        self.assertFalse(self.report(user_id).is_incomplete)
        self.assertEqual(self.room(user_id), D("107599.90"))

    def test_deleting_a_user_removes_their_data(self):
        user_id, account = self.make_user()
        repo.add_manual_transaction(
            self.session, user_id, account, IN, D(500), date(2026, 3, 1))
        self.session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
        self.assertEqual(self.session.scalars(select(TransactionRow.id)).all(), [])
        self.assertEqual(self.session.scalars(select(ResidencyPeriodRow.id)).all(), [])


if __name__ == "__main__":
    unittest.main()
