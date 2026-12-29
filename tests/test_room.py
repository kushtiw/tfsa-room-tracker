"""Tests for each calculation rule in DECISIONS.md. Expected values are worked out by hand."""

import unittest
from datetime import date
from decimal import Decimal as D

from tfsa.limits import limit_for
from tfsa.models import CraFigure, ExcessPeriod, Kind, Profile, ResidencyPeriod, Transaction
from tfsa.room import calculate_room

ALWAYS = (ResidencyPeriod(date(1980, 1, 1)),)
ADULT = Profile(date(1980, 1, 1), ALWAYS)
# Turns 18 in 2026, so the only room is 2026's $7,000 (then $7,500 for 2027).
TEEN = Profile(date(2008, 12, 31), (ResidencyPeriod(date(2008, 12, 31)),))

IN, OUT = Kind.CONTRIBUTION, Kind.WITHDRAWAL


def txn(kind, amount, day, **extra):
    extra.setdefault("id", f"{kind.value}-{day}")
    amount = None if amount is None else D(amount)
    return Transaction(kind=kind, amount=amount, transaction_date=day, **extra)


def room(profile, txns, as_of, **extra):
    return calculate_room(profile, txns, as_of, **extra)


class AnnualRoom(unittest.TestCase):
    def test_full_totals(self):
        self.assertEqual(room(ADULT, [], date(2026, 12, 29)).headline.available_room, D(109000))
        self.assertEqual(room(ADULT, [], date(2027, 1, 1)).headline.available_room, D(116500))

    def test_turning_18_on_december_31_gives_the_whole_year(self):
        self.assertEqual(room(TEEN, [], date(2025, 12, 31)).headline.available_room, D(0))
        self.assertEqual(room(TEEN, [], date(2026, 1, 1)).headline.available_room, D(7000))

    def test_leaving_and_returning_skips_only_the_full_year_away(self):
        periods = (
            ResidencyPeriod(date(1980, 1, 1), date(2022, 6, 30)),
            ResidencyPeriod(date(2024, 3, 1)),
        )
        profile = Profile(date(1980, 1, 1), periods)
        got = room(profile, [], date(2024, 12, 1)).headline.available_room
        self.assertEqual(got, D(95000) - D(6500))

    def test_missing_limit_is_an_error_not_zero(self):
        with self.assertRaises(ValueError):
            limit_for(2028)

    def test_withdrawal_returns_next_january_only(self):
        txns = [txn(IN, 5000, date(2026, 2, 1)), txn(OUT, 3000, date(2026, 6, 1))]
        self.assertEqual(room(TEEN, txns, date(2026, 12, 31)).headline.available_room, D(2000))
        self.assertEqual(room(TEEN, txns, date(2027, 1, 1)).headline.available_room, D(12500))

    def test_future_transactions_are_ignored(self):
        got = room(TEEN, [txn(IN, 5000, date(2026, 8, 1))], date(2026, 7, 31))
        self.assertEqual(got.headline.available_room, D(7000))


class Excess(unittest.TestCase):
    FULL = txn(IN, 7000, date(2026, 1, 10))

    def test_withdraw_then_contribute_is_an_excess(self):
        txns = [self.FULL, txn(OUT, 3000, date(2026, 3, 1)), txn(IN, 3000, date(2026, 6, 1))]
        got = room(TEEN, txns, date(2026, 7, 1)).headline
        self.assertEqual((got.available_room, got.excess), (D(0), D(3000)))
        self.assertEqual(got.excess_since, date(2026, 6, 1))

    def test_contribute_then_withdraw_ends_the_excess_and_keeps_history(self):
        txns = [self.FULL, txn(IN, 3000, date(2026, 3, 1)), txn(OUT, 3000, date(2026, 6, 1))]
        got = room(TEEN, txns, date(2026, 7, 1)).headline
        self.assertEqual((got.available_room, got.excess, got.excess_since), (D(0), D(0), None))
        self.assertEqual(
            got.excess_periods,
            (ExcessPeriod(date(2026, 3, 1), date(2026, 6, 1), D(3000)),),
        )

    def test_withdrawn_excess_is_not_counted_twice(self):
        txns = [self.FULL, txn(IN, 2000, date(2026, 3, 1)), txn(OUT, 5000, date(2026, 6, 1))]
        # $2,000 removes the excess; only the other $3,000 returns in January.
        got = room(TEEN, txns, date(2027, 1, 1)).headline
        self.assertEqual(got.available_room, D(10500))

    def test_same_day_withdrawal_comes_first(self):
        day = date(2026, 5, 1)
        for txns in ([txn(IN, 3000, day), txn(OUT, 3000, day)],
                     [txn(OUT, 3000, day), txn(IN, 3000, day)]):
            got = room(TEEN, [self.FULL, *txns], day).headline
            self.assertEqual(got.excess, D(3000))

    def test_new_limit_absorbs_an_excess(self):
        txns = [self.FULL, txn(IN, 1000, date(2026, 3, 1))]
        got = room(TEEN, txns, date(2027, 1, 1)).headline
        self.assertEqual(got.available_room, D(6500))
        self.assertEqual(got.excess_periods[0].end, date(2027, 1, 1))


class YearEnd(unittest.TestCase):
    def test_single_date_january_contribution_stays_in_january(self):
        txns = [txn(IN, 7000, date(2026, 2, 1)), txn(IN, 7500, date(2027, 1, 2), id="jan")]
        got = room(TEEN, txns, date(2027, 1, 3))
        self.assertEqual(got.headline.excess_periods, ())
        self.assertEqual(got.year_questions, ("jan",))

    def test_single_date_late_december_withdrawal_waits_a_year(self):
        base = txn(IN, 7000, date(2026, 2, 1))
        out = txn(OUT, 1000, date(2026, 12, 30))
        self.assertEqual(
            room(TEEN, [base, out], date(2027, 1, 1)).headline.available_room, D(7500))
        confirmed = txn(OUT, 1000, date(2026, 12, 30), confirmed_year=2026)
        got = room(TEEN, [base, confirmed], date(2027, 1, 1))
        self.assertEqual(got.headline.available_room, D(8500))
        self.assertEqual(got.year_questions, ())

    def test_window_edges(self):
        asked = {
            day: bool(room(ADULT, [txn(IN, 1, day)], date(2027, 1, 31)).year_questions)
            for day in (date(2026, 12, 26), date(2026, 12, 27), date(2027, 1, 5), date(2027, 1, 6))
        }
        self.assertEqual(list(asked.values()), [False, True, True, False])

    def test_two_dates_in_different_years(self):
        dates = dict(posting_date=date(2027, 1, 2))
        contribution = txn(IN, 8000, date(2026, 12, 31), **dates)
        got = room(TEEN, [contribution], date(2027, 1, 3))
        self.assertEqual(got.headline.excess_periods[0].start, date(2026, 12, 31))
        self.assertEqual(len(got.year_questions), 1)

        txns = [txn(IN, 7000, date(2026, 2, 1)), txn(OUT, 1000, date(2026, 12, 31), **dates)]
        got = room(TEEN, txns, date(2027, 1, 3))
        self.assertEqual(got.headline.available_room, D(7500))

    def test_two_dates_in_the_same_year_are_not_questioned(self):
        t = txn(OUT, 100, date(2026, 12, 29), posting_date=date(2026, 12, 30))
        self.assertEqual(room(ADULT, [t], date(2026, 12, 31)).year_questions, ())


class CraStart(unittest.TestCase):
    def figure(self, amount, looked_up=date(2026, 4, 1), year=2026):
        return CraFigure(year, D(amount), looked_up)

    def test_earlier_transactions_do_not_change_the_cra_room(self):
        txns = [txn(IN, 4000, date(2025, 5, 1)), txn(OUT, 1000, date(2025, 6, 1)),
                txn(IN, 500, date(2026, 5, 1))]
        got = room(ADULT, txns, date(2026, 6, 1), cra_figures=[self.figure(20000)])
        self.assertEqual(got.headline.available_room, D(19500))
        self.assertFalse(got.is_provisional)
        self.assertIsNone(got.cautious_estimate)

    def test_provisional_until_march_with_cautious_estimate(self):
        txns = [txn(IN, 4000, date(2025, 5, 1)), txn(OUT, 1000, date(2025, 6, 1)),
                txn(IN, 900, date(2024, 5, 1))]
        got = room(ADULT, txns, date(2026, 6, 1),
                   cra_figures=[self.figure(20000, date(2026, 2, 28))])
        self.assertTrue(got.is_provisional)
        self.assertEqual(got.headline.available_room, D(20000))
        self.assertEqual(got.cautious_estimate, D(16000))
        self.assertFalse(self.figure(1, date(2026, 3, 1)).is_provisional)

    def test_latest_lookup_wins(self):
        figures = [self.figure(15000), self.figure(20000, date(2026, 1, 5))]
        got = room(ADULT, [], date(2026, 6, 1), cra_figures=figures)
        self.assertEqual(got.headline.available_room, D(15000))
        early = room(ADULT, [], date(2026, 2, 1), cra_figures=figures)
        self.assertEqual(early.headline.available_room, D(20000))

    def test_difference_is_shown(self):
        got = room(ADULT, [], date(2026, 6, 1), cra_figures=[self.figure(100000)])
        self.assertEqual(got.difference_from_cra, D(9000))

    def test_rolls_forward_to_the_next_year(self):
        txns = [txn(IN, 600, date(2026, 5, 1)), txn(OUT, 200, date(2026, 6, 1))]
        got = room(ADULT, txns, date(2027, 2, 1), cra_figures=[self.figure(1000)])
        self.assertEqual(got.headline.available_room, D(8100))

    def test_negative_figure_is_an_excess_that_may_be_older(self):
        got = room(ADULT, [], date(2026, 6, 1), cra_figures=[self.figure(-2000)]).headline
        self.assertEqual((got.available_room, got.excess), (D(0), D(2000)))
        self.assertTrue(got.excess_periods[0].may_have_started_earlier)

    def test_unclear_transactions_around_the_figure_never_add_room(self):
        dates = dict(posting_date=date(2026, 1, 2))
        figures = [self.figure(5000)]
        contribution = txn(IN, 1000, date(2025, 12, 31), **dates)
        got = room(ADULT, [contribution], date(2026, 6, 1), cra_figures=figures)
        self.assertEqual(got.headline.available_room, D(4000))
        # CRA's figure may already include the withdrawal, so it must not return again in 2027.
        for out in (txn(OUT, 1000, date(2025, 12, 31), **dates),
                    txn(OUT, 1000, date(2025, 12, 30))):
            got = room(ADULT, [out], date(2027, 2, 1), cra_figures=figures)
            self.assertEqual(got.headline.available_room, D(12500))

    def test_late_december_deposit_uses_cra_room_until_confirmed(self):
        def available(day, **extra):
            got = room(ADULT, [txn(IN, 1000, day, **extra)], date(2026, 6, 1),
                       cra_figures=[self.figure(5000)])
            return got.headline.available_room

        self.assertEqual(available(date(2025, 12, 30)), D(4000))
        self.assertEqual(available(date(2025, 12, 30), confirmed_year=2025), D(5000))
        self.assertEqual(available(date(2025, 12, 30), confirmed_year=2026), D(4000))
        self.assertEqual(available(date(2025, 12, 26)), D(5000))
        # A year-end that is not the figure's own January 1 is unaffected.
        self.assertEqual(available(date(2024, 12, 30)), D(5000))

    def test_late_december_deposit_keeps_its_date_in_the_full_history(self):
        got = room(ADULT, [txn(IN, 1000, date(2025, 12, 30))], date(2026, 6, 1),
                   cra_figures=[self.figure(5000)])
        self.assertEqual(got.calculated.openings[2026], D(108000))

    def test_late_december_deposit_is_subtracted_once_from_the_cautious_estimate(self):
        got = room(ADULT, [txn(IN, 1000, date(2025, 12, 30))], date(2026, 6, 1),
                   cra_figures=[self.figure(5000, date(2026, 1, 10))])
        self.assertEqual(got.cautious_estimate, D(4000))


class LabelsAndSpecialCases(unittest.TestCase):
    AS_OF = date(2026, 6, 1)

    def test_unverified_until_every_eligible_year_is_confirmed(self):
        self.assertTrue(room(TEEN, [], self.AS_OF).is_unverified)
        self.assertFalse(room(TEEN, [], self.AS_OF, confirmed_years={2026}).is_unverified)
        got = room(ADULT, [], self.AS_OF, confirmed_years=set(range(2009, 2027)) - {2015})
        self.assertEqual(got.unconfirmed_years, (2015,))

    def test_unconfirmed_transfers_and_unknown_rows_are_cautious(self):
        for kind_in, kind_out in ((Kind.TRANSFER_IN, Kind.TRANSFER_OUT),
                                  (Kind.UNKNOWN_IN, Kind.UNKNOWN_OUT)):
            txns = [txn(kind_in, 1000, date(2026, 3, 1)), txn(kind_out, 1000, date(2026, 2, 1))]
            got = room(TEEN, txns, date(2027, 1, 10)).headline
            self.assertEqual(got.available_room, D(13500))

    def test_confirmed_transfer_has_no_effect(self):
        txns = [txn(Kind.TRANSFER_OUT, 10000, date(2026, 2, 1), confirmed_direct_transfer=True),
                txn(Kind.TRANSFER_IN, 9850, date(2026, 2, 8), confirmed_direct_transfer=True)]
        self.assertEqual(room(TEEN, txns, date(2027, 1, 10)).headline.available_room, D(14500))

    def test_non_resident_contribution_is_flagged_but_still_counts(self):
        profile = Profile(date(1980, 1, 1), (ResidencyPeriod(date(1980, 1, 1), date(2026, 3, 1)),))
        txns = [txn(IN, 100, date(2026, 3, 1), id="last day"),
                txn(IN, 100, date(2026, 3, 2), id="after")]
        got = room(profile, txns, self.AS_OF)
        self.assertEqual(got.non_resident_contributions, ("after",))
        self.assertEqual(got.headline.available_room, D(108800))

    def test_missing_cad_value_makes_the_result_incomplete(self):
        got = room(ADULT, [txn(IN, None, date(2026, 3, 1), id="usd")], self.AS_OF)
        self.assertTrue(got.is_incomplete)
        self.assertEqual(got.missing_amounts, ("usd",))

    def test_no_room_effect_is_listed_and_needs_a_reason(self):
        t = txn(IN, 500, date(2026, 3, 1), id="x", no_room_effect_reason="Exempt contribution")
        got = room(TEEN, [t], self.AS_OF)
        self.assertEqual(got.headline.available_room, D(7000))
        self.assertEqual(got.no_room_effect, ("x",))
        with self.assertRaises(ValueError):
            txn(IN, 500, date(2026, 3, 1), no_room_effect_reason=" ")


class Validation(unittest.TestCase):
    def test_bad_input_is_rejected(self):
        day = date(2026, 3, 1)
        with self.assertRaises(TypeError):
            Transaction("a", IN, 1.5, day)
        for amount in (D(0), D(-5), D("1.005"), D("NaN")):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                Transaction("a", IN, amount, day)
        with self.assertRaises(ValueError):
            Transaction("a", IN, D(5))
        with self.assertRaises(ValueError):
            Transaction("a", IN, D(5), day, confirmed_year=2030)

    def test_overlapping_residency_is_rejected(self):
        with self.assertRaises(ValueError):
            Profile(date(1980, 1, 1), (ResidencyPeriod(date(1980, 1, 1), date(2020, 1, 1)),
                                       ResidencyPeriod(date(2020, 1, 1))))


if __name__ == "__main__":
    unittest.main()
