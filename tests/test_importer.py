"""Tests importing, duplicates, questions and undo on PostgreSQL. All data is made up."""

import unittest
from datetime import date
from decimal import Decimal as D

from .database import IN, OUT, DatabaseTest, repo  # Skips this file if packages are missing.
from .test_wealthsimple import make_csv, row

from sqlalchemy import select

from tfsa.models import Kind
from tfsa.storage import importer
from tfsa.storage.tables import AccountRow, ImportRecord, ImportRow, RowStatus, TransactionRow
from tfsa.wealthsimple import CsvError

FULL = D(109000)


class ImporterTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.user, self.account = self.make_user()

    def load(self, *rows, account=None, **extra):
        return importer.import_file(
            self.session, self.user, account or self.account, "a.csv", make_csv(*rows), **extra)

    def manual(self, kind, amount, day, **extra):
        return repo.add_manual_transaction(
            self.session, self.user, self.account, kind, D(amount), day, **extra).id

    def used(self):
        return FULL - self.room(self.user)

    def undo(self, import_id, **extra):
        importer.undo_import(self.session, self.user, import_id, **extra)

    def transaction_of(self, row_id):
        self.session.expire_all()
        return self.session.get(ImportRow, row_id).transaction_id


class Duplicates(ImporterTest):
    def test_overlapping_files_add_each_deposit_once(self):
        jan, feb, mar = row("2026-01-10"), row("2026-02-10"), row("2026-03-10")
        self.load(jan, feb)
        second = self.load(feb, mar)
        self.assertEqual((len(second.added), len(second.skipped)), (1, 1))
        self.assertEqual(self.used(), D(1500))

    def test_counts_decide_how_many_are_new(self):
        # (already stored, in the new file, added), as in DECISIONS.md section 3
        for stored, new, added in ((0, 2, 2), (1, 2, 1), (2, 2, 0), (2, 1, 0)):
            with self.subTest(stored=stored, new=new):
                self.user, self.account = self.make_user()
                if stored:
                    self.load(*[row()] * stored)
                self.assertEqual(len(self.load(*[row()] * new).added), added)

    def test_ignored_rows_are_saved_without_a_transaction(self):
        raw = row(cash="-99.5", activity_type="Trade", description="Achat – café")
        got = self.load(row(), raw)
        self.assertEqual((len(got.added), got.ignored), (1, 1))
        saved = self.session.scalar(
            select(ImportRow).where(ImportRow.status == RowStatus.IGNORED))
        self.assertEqual((saved.raw_data, saved.transaction_id), (raw, None))

    def test_edited_and_deleted_transactions_do_not_come_back(self):
        a, b = row("2026-01-10"), row("2026-02-10")
        first = self.load(a, b)
        edited, deleted = (self.transaction_of(r) for r in first.added)
        repo.update_transaction(self.session, self.user, edited, amount=D(550))
        repo.delete_transaction(self.session, self.user, deleted)
        self.assertEqual(len(self.load(a, b).skipped), 2)
        self.assertEqual(self.used(), D(550))

    def test_skipped_row_can_be_added_and_is_then_remembered(self):
        self.load(row())
        second = self.load(row())
        importer.add_skipped_row(self.session, self.user, second.skipped[0])
        self.assertEqual(self.used(), D(1000))
        self.assertEqual(len(self.load(row(), row()).skipped), 2)

    def test_same_rows_in_another_account_are_not_duplicates(self):
        self.load(row())
        other = repo.add_account(self.session, self.user, "Wealthsimple", "Second").id
        got = self.load(row(account_id="FAKE00000002"), account=other)
        self.assertEqual(len(got.added), 1)


class Accounts(ImporterTest):
    def test_wrong_file_is_refused(self):
        self.load(row())
        with self.assertRaisesRegex(CsvError, "different account"):
            self.load(row(account_id="FAKE00000002"))
        other = repo.add_account(self.session, self.user, "Wealthsimple", "Second").id
        with self.assertRaisesRegex(CsvError, "another of your accounts"):
            self.load(row(), account=other)
        self.assertEqual(self.used(), D(500))

    def test_combined_export_asks_then_leaves_other_accounts_out(self):
        rows = (row(), row(account_id="FAKE00000002"),
                row(account_id="FAKE00000003", account_type="RRSP"))
        with self.assertRaises(importer.ChooseAccount) as caught:
            self.load(*rows)
        self.assertEqual(caught.exception.external_ids, ["FAKE00000001", "FAKE00000002"])
        self.assertEqual(self.session.scalars(select(ImportRecord)).all(), [])
        got = self.load(*rows, external_id="FAKE00000002")
        self.assertEqual((len(got.added), got.other_accounts), (1, 2))
        self.assertEqual(self.session.get(AccountRow, self.account).external_id, "FAKE00000002")

    def test_file_without_a_tfsa_is_refused(self):
        with self.assertRaisesRegex(CsvError, "no TFSA"):
            self.load(row(account_type="RRSP"))

    def test_other_users_are_kept_out(self):
        got = self.load(row(cash="-5"))
        stranger, _ = self.make_user()
        calls = (
            lambda: importer.import_file(
                self.session, stranger, self.account, "a.csv", make_csv(row())),
            lambda: importer.keep_row(
                self.session, stranger, got.needs_review[0], kind=OUT),
            lambda: importer.undo_import(self.session, stranger, got.import_id),
        )
        for call in calls:
            with self.assertRaises(repo.NotFound):
                call()
        self.assertEqual(importer.open_reviews(self.session, stranger), [])


class Questions(ImporterTest):
    def test_changed_time_asks_and_counts_both_until_answered(self):
        first = self.load(row())
        second = self.load(row(effective_time="09:00:00"))
        original = self.transaction_of(first.added[0])
        review = importer.open_reviews(self.session, self.user)[0]
        self.assertEqual((review.row_id, review.is_recognized, review.possible_matches),
                         (second.needs_review[0], True, (original,)))
        self.assertEqual(self.used(), D(1000))

        # A third copy with the new time must follow the merge.
        third = self.load(row(effective_time="09:00:00"))
        importer.merge_row(self.session, self.user, review.row_id, original)
        self.assertEqual(self.used(), D(500))
        self.assertEqual(importer.open_reviews(self.session, self.user), [])
        again = self.load(row(effective_time="09:00:00"))
        self.assertEqual(len(again.skipped), 1)
        for done in (first, second, again):
            self.undo(done.import_id)
        self.assertEqual(self.transaction_of(third.skipped[0]), original)
        self.assertEqual(self.used(), D(500))

    def test_keeping_a_near_match_counts_both(self):
        self.load(row("2026-03-02"))
        second = self.load(row("2026-03-05"))
        importer.keep_row(self.session, self.user, second.needs_review[0])
        self.assertEqual(self.used(), D(1000))
        self.assertEqual(importer.open_reviews(self.session, self.user), [])

    def test_weekly_deposits_and_rows_in_one_file_are_not_questioned(self):
        self.load(row("2026-03-02"))
        self.assertEqual(self.load(row("2026-03-09")).needs_review, [])
        # The file lists March 2 itself, so March 3 must be a different deposit.
        got = self.load(row("2026-03-02"), row("2026-03-03"))
        self.assertEqual((len(got.skipped), len(got.added)), (1, 1))

    def test_near_match_uses_the_original_row_not_the_edit(self):
        first = self.load(row())
        repo.update_transaction(
            self.session, self.user, self.transaction_of(first.added[0]), amount=D(550))
        self.assertEqual(len(self.load(row("2026-03-03")).needs_review), 1)

    def test_manual_entry_window_is_30_days(self):
        self.manual(IN, 500, date(2026, 3, 2))
        self.assertEqual(len(self.load(row("2026-04-01")).needs_review), 1)
        self.user, self.account = self.make_user()
        self.manual(IN, 500, date(2026, 3, 2))
        self.assertEqual(len(self.load(row("2026-04-02")).added), 1)

    def test_unknown_money_out_adds_no_room_until_answered(self):
        got = self.load(row("2026-01-05", "1000"), row(cash="-200", description="Withdrawal"))
        next_year = date(2027, 1, 10)
        self.assertEqual(self.room(self.user, next_year), D(115500))
        with self.assertRaises(ValueError):
            importer.keep_row(self.session, self.user, got.needs_review[0])
        with self.assertRaises(ValueError):
            importer.keep_row(self.session, self.user, got.needs_review[0], kind=IN)
        importer.keep_row(self.session, self.user, got.needs_review[0], kind=OUT)
        self.assertEqual(self.room(self.user, next_year), D(115700))

    def test_answer_applies_to_one_row(self):
        got = self.load(row("2026-02-01", activity_type="Interest"),
                        row("2026-04-01", activity_type="Interest"))
        self.assertEqual(self.used(), D(1000))
        importer.keep_row(self.session, self.user, got.needs_review[0],
                          no_room_effect_reason="Interest earned in the account")
        self.assertEqual(self.used(), D(500))
        self.assertEqual(len(importer.open_reviews(self.session, self.user)), 1)

    def test_missing_cad_value_is_entered_with_the_answer(self):
        got = self.load(row(cash="1000", currency="USD", activity_sub_type="WIRE"))
        self.assertTrue(self.report(self.user).is_incomplete)
        importer.keep_row(self.session, self.user, got.needs_review[0], kind=IN, amount=D(1400))
        self.assertFalse(self.report(self.user).is_incomplete)
        self.assertEqual(self.used(), D(1400))

    def test_only_possible_matches_can_be_merged(self):
        self.load(row("2026-01-05", "900"))
        other = self.session.scalar(select(TransactionRow.id))
        got = self.load(row(activity_type="Interest"))
        with self.assertRaises(ValueError):
            importer.merge_row(self.session, self.user, got.needs_review[0], other)


class Undo(ImporterTest):
    def test_keeps_rows_another_import_contains(self):
        jan, feb, mar = row("2026-01-10"), row("2026-02-10"), row("2026-03-10")
        first = self.load(jan, feb)
        second = self.load(feb, mar)
        self.undo(first.import_id)
        self.assertEqual(self.used(), D(1000))
        self.assertEqual(len(self.load(jan, feb).added), 1)
        with self.assertRaises(repo.NotFound):
            self.undo(first.import_id)
        self.undo(second.import_id)
        self.assertEqual(self.used(), D(1000))

    def test_asks_before_removing_changed_transactions(self):
        got = self.load(row("2026-01-10"), row("2026-02-10"))
        txn = self.transaction_of(got.added[0])
        repo.update_transaction(self.session, self.user, txn, amount=D(700))
        with self.assertRaises(importer.ChangesWouldBeLost) as caught:
            self.undo(got.import_id)
        self.assertEqual(caught.exception.transaction_ids, [txn])
        self.assertEqual(self.used(), D(1200))
        self.undo(got.import_id, discard_changes=True)
        self.assertEqual(self.used(), D(0))

    def test_confirmed_transfer_counts_as_a_change(self):
        got = self.load(row(activity_type="Transfer"))
        importer.keep_row(self.session, self.user, got.needs_review[0], kind=Kind.TRANSFER_IN)
        txn = self.transaction_of(got.needs_review[0])
        repo.confirm_transfer(self.session, self.user, in_id=txn)
        self.assertEqual(self.used(), D(0))
        with self.assertRaises(importer.ChangesWouldBeLost):
            self.undo(got.import_id)

    def test_restores_a_linked_manual_entry(self):
        txn = self.manual(IN, 500, date(2026, 3, 20), posting_date=date(2026, 3, 21))
        got = self.load(row("2026-03-02"))
        self.assertEqual(self.used(), D(1000))
        importer.merge_row(self.session, self.user, got.needs_review[0], txn)
        self.assertEqual(self.used(), D(500))
        linked = self.session.get(TransactionRow, txn)
        self.assertEqual((linked.transaction_date, linked.posting_date), (date(2026, 3, 2), None))

        self.undo(got.import_id)
        self.session.expire_all()
        restored = self.session.get(TransactionRow, txn)
        self.assertEqual(
            (restored.transaction_date, restored.posting_date, restored.amount,
             restored.manual_original),
            (date(2026, 3, 20), date(2026, 3, 21), D(500), None))
        self.assertEqual(self.used(), D(500))

    def test_import_and_undo_warn_about_confirmed_years(self):
        repo.confirm_year(self.session, self.user, 2025)
        got = self.load(row("2025-05-01"), row("2026-05-01"))
        (warning,) = repo.open_warnings(self.session, self.user)
        self.assertEqual(warning.year, 2025)
        repo.dismiss_warning(self.session, self.user, warning.id)
        self.undo(got.import_id)
        self.assertEqual(len(repo.open_warnings(self.session, self.user)), 1)


if __name__ == "__main__":
    unittest.main()
