"""Tests reading Wealthsimple files. All data is made up."""

import csv
import io
import unittest
from datetime import date
from decimal import Decimal as D

from tfsa.models import Kind
from tfsa.wealthsimple import COLUMNS, CsvError, read_csv


def row(day="2026-03-02", cash="500", **changes):
    """One deposit row, in the same shape as a real export."""
    values = dict.fromkeys(COLUMNS, "") | {
        "effective_date": day,
        "effective_time": "10:15:00",
        "account_id": "FAKE00000001",
        "account_name": "TFSA",
        "account_type": "TFSA",
        "activity_type": "MoneyMovement",
        "activity_sub_type": "EFT",
        "description": "Deposit",
        "currency": "CAD",
        "quantity": cash,
        "net_cash_amount": cash,
    }
    return values | changes


def make_csv(*rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


def read_one(**changes):
    return read_csv(make_csv(row(**changes)))[0].cash


class Reading(unittest.TestCase):
    def test_deposit_is_a_contribution(self):
        cash = read_one(cash="10000")
        self.assertEqual((cash.kind, cash.amount, cash.day),
                         (Kind.CONTRIBUTION, D(10000), date(2026, 3, 2)))

    def test_activity_inside_the_account_is_ignored(self):
        rows = (
            row(cash="-1494.55", activity_type="Trade", activity_sub_type="BUY",
                description='XYZ: Bought 7.1 shares, "limit" order', symbol="XYZ",
                unit_price="210.09514618"),
            row(cash="0.36", activity_type="Dividend", activity_sub_type="-"),
            row(cash="-0.06", activity_type="Tax", activity_sub_type="NRT",
                description="Non-resident tax"),
        )
        self.assertEqual([r.cash for r in read_csv(make_csv(*rows))], [None] * 3)

    def test_unfamiliar_rows_are_never_guessed(self):
        cases = (
            (dict(cash="-200", description="Withdrawal"), Kind.UNKNOWN_OUT),
            (dict(cash="-200"), Kind.UNKNOWN_OUT),
            (dict(activity_sub_type="E_TRANSFER"), Kind.UNKNOWN_IN),
            (dict(activity_type="Transfer", description="Transfer in"), Kind.UNKNOWN_IN),
            (dict(activity_type="Interest"), Kind.UNKNOWN_IN),
            (dict(activity_type=""), Kind.UNKNOWN_IN),
        )
        for changes, kind in cases:
            with self.subTest(changes):
                self.assertIs(read_one(**changes).kind, kind)

    def test_missing_or_foreign_value_must_be_entered(self):
        for cash in ("", "0"):
            got = read_one(cash=cash)
            self.assertEqual((got.kind, got.amount), (Kind.UNKNOWN_IN, None))
        usd = read_one(cash="1000", currency="USD")
        self.assertEqual((usd.kind, usd.amount, usd.original_amount),
                         (Kind.CONTRIBUTION, None, D(1000)))

    def test_fingerprint_ignores_only_presentation(self):
        same = read_one().fingerprint
        for changes in (dict(description="  DEPOSIT "), dict(cash="500.00"),
                        dict(account_name="Renamed")):
            with self.subTest(changes):
                self.assertEqual(read_one(**changes).fingerprint, same)
        for changes in (dict(day="2026-03-03"), dict(effective_time="10:15:01"),
                        dict(cash="500.01"), dict(currency="USD"), dict(cash="-500")):
            with self.subTest(changes):
                self.assertNotEqual(read_one(**changes).fingerprint, same)

    def test_accepts_windows_line_endings_and_a_byte_order_mark(self):
        content = b"\xef\xbb\xbf" + make_csv(row(), row()).replace(b"\n", b"\r\n")
        self.assertEqual(len(read_csv(content)), 2)

    def test_bad_files_are_refused_with_the_row_number(self):
        good = make_csv(row())
        cases = (
            (b"", "Missing columns"),
            (b"date,amount\n2026-01-01,5\n", "Missing columns"),
            (make_csv(), "no activity"),
            (b"\xff\xfe\x00", "UTF-8"),
            (good + b"\x00\n", "binary"),
            (good + b"2026-01-01,5\n", "Row 2"),
            (make_csv(row(), row(day="03/02/2026")), "Row 2"),
            (make_csv(row(cash="1,000")), "Row 1"),
            (make_csv(row(cash="NaN")), "Row 1"),
            (make_csv(row(cash="1.005")), "Row 1"),
            (make_csv(row(cash="99999999999")), "too large"),
            (make_csv(row(day="2008-01-01")), "2009"),
            (make_csv(row(currency="")), "currency"),
        )
        for content, message in cases:
            with self.subTest(message), self.assertRaisesRegex(CsvError, message):
                read_csv(content)


if __name__ == "__main__":
    unittest.main()
