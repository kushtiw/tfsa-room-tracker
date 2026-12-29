"""Works out TFSA contribution room. Section numbers refer to DECISIONS.md."""

from collections.abc import Collection, Iterable, Mapping
from datetime import date
from decimal import Decimal

from .limits import ANNUAL_LIMITS, FIRST_YEAR, limit_for
from .models import (
    Balance,
    CraFigure,
    ExcessPeriod,
    Kind,
    Profile,
    RoomReport,
    Transaction,
)

ZERO = Decimal(0)


def _has_two_years(txn: Transaction) -> bool:
    return bool(
        txn.transaction_date
        and txn.posting_date
        and txn.transaction_date.year != txn.posting_date.year
    )


def _is_late_december(day: date) -> bool:
    return day.month == 12 and day.day >= 27


def needs_year_confirmation(txn: Transaction) -> bool:
    """Whether to ask the user which year the transaction counts in (1.6)."""
    if txn.confirmed_year is not None:
        return False
    if txn.transaction_date and txn.posting_date:
        return _has_two_years(txn)
    day = txn.main_date
    return _is_late_december(day) or (day.month == 1 and day.day <= 5)


def counting_date(txn: Transaction, cra_year: int | None = None) -> date | None:
    """The day the transaction counts on (1.6).

    `cra_year` is set when starting from a CRA figure. An unconfirmed transaction that may
    fall on either side of that January 1 then takes the reading that gives less room: money
    in counts after the figure, and money out is left out (None).
    """
    day = txn.main_date
    if txn.confirmed_year is not None:
        for candidate in (txn.transaction_date, txn.posting_date):
            if candidate and candidate.year == txn.confirmed_year:
                return candidate
        if txn.confirmed_year > day.year:
            return date(txn.confirmed_year, 1, 1)
        return date(txn.confirmed_year, 12, 31)

    if _has_two_years(txn):
        earlier, later = sorted((txn.transaction_date, txn.posting_date))
    elif needs_year_confirmation(txn) and _is_late_december(day):
        earlier, later = day, date(day.year + 1, 1, 1)
    else:
        return day

    straddles_figure = cra_year is not None and earlier.year < cra_year <= later.year
    if txn.kind.is_incoming:
        return later if straddles_figure else earlier
    return None if straddles_figure else later


def _run(
    profile: Profile,
    transactions: Iterable[Transaction],
    as_of: date,
    limits: Mapping[int, Decimal],
    cra_year: int | None = None,
    cra_amount: Decimal = ZERO,
) -> Balance:
    """Go through the transactions in date order, from 2009 or from a CRA figure (1.7)."""
    first_year = cra_year or FIRST_YEAR
    by_year: dict[int, list[tuple[date, bool, Decimal]]] = {}
    for txn in transactions:
        # Unconfirmed transfers out and unrecognized money out must not add room (1.5, 2).
        if txn.kind in (Kind.TRANSFER_OUT, Kind.UNKNOWN_OUT):
            continue
        day = counting_date(txn, cra_year)
        if day is None or day > as_of or day.year < first_year:
            continue
        by_year.setdefault(day.year, []).append((day, txn.kind.is_incoming, txn.amount))

    balance = ZERO
    to_restore = ZERO  # Withdrawals that add room next January 1.
    openings: dict[int, Decimal] = {}
    finished: list[ExcessPeriod] = []
    start: date | None = None
    peak = ZERO
    from_cra = False

    def track_excess(day: date) -> None:
        """Start, extend or finish an excess period after the balance changes."""
        nonlocal start, peak, from_cra
        if balance < 0:
            if start is None:
                start, peak = day, ZERO
                from_cra = cra_year is not None and day == date(cra_year, 1, 1) and not touched
            peak = max(peak, -balance)
        elif start is not None:
            finished.append(ExcessPeriod(start, day, peak, from_cra))
            start = None

    touched = False
    for year in range(first_year, as_of.year + 1):
        if year == cra_year:
            balance = cra_amount
        else:
            balance += to_restore
            if profile.is_eligible(year):
                balance += limit_for(year, limits)
        to_restore = ZERO
        openings[year] = balance
        track_excess(date(year, 1, 1))

        # False sorts before True, so same-day withdrawals come first (1.7).
        for day, incoming, amount in sorted(by_year.get(year, [])):
            touched = True
            if incoming:
                balance -= amount
            else:
                # Removing an excess helps now; only the rest adds room next year.
                removed_excess = min(amount, max(ZERO, -balance))
                balance += removed_excess
                to_restore += amount - removed_excess
            track_excess(day)

    if start is not None:
        finished.append(ExcessPeriod(start, None, peak, from_cra))
    return Balance(max(ZERO, balance), max(ZERO, -balance), tuple(finished), openings)


def _latest_figure(figures: Iterable[CraFigure], as_of: date) -> CraFigure | None:
    usable = [f for f in figures if f.as_of_year <= as_of.year and f.looked_up_on <= as_of]
    return max(usable, key=lambda f: (f.as_of_year, f.looked_up_on), default=None)


def calculate_room(
    profile: Profile,
    transactions: Iterable[Transaction],
    as_of: date,
    cra_figures: Iterable[CraFigure] = (),
    confirmed_years: Collection[int] = (),
    limits: Mapping[int, Decimal] = ANNUAL_LIMITS,
) -> RoomReport:
    """Work out room at the end of `as_of`. Later transactions are ignored."""
    if as_of.year < FIRST_YEAR:
        raise ValueError(f"TFSAs did not exist before {FIRST_YEAR}")

    known = [t for t in transactions if t.main_date <= as_of]
    relevant = [t for t in known if t.affects_room]
    usable = [t for t in relevant if t.amount is not None]

    calculated = _run(profile, usable, as_of, limits)
    headline = calculated
    cautious = difference = None

    figure = _latest_figure(cra_figures, as_of)
    if figure is not None:
        year = figure.as_of_year
        headline = _run(profile, usable, as_of, limits, year, figure.amount)
        difference = calculated.openings[year] - figure.amount
        if figure.is_provisional:
            maybe_missing = ZERO
            for txn in usable:
                day = counting_date(txn, year)
                if txn.kind.is_incoming and day is not None and day.year == year - 1:
                    maybe_missing += txn.amount
            cautious = _run(
                profile, usable, as_of, limits, year, figure.amount - maybe_missing
            ).available_room

    return RoomReport(
        as_of=as_of,
        headline=headline,
        calculated=calculated,
        cra_figure=figure,
        cautious_estimate=cautious,
        difference_from_cra=difference,
        unconfirmed_years=tuple(
            y
            for y in range(FIRST_YEAR, as_of.year + 1)
            if profile.is_eligible(y) and y not in confirmed_years
        ),
        missing_amounts=tuple(t.id for t in relevant if t.amount is None),
        year_questions=tuple(t.id for t in relevant if needs_year_confirmation(t)),
        non_resident_contributions=tuple(
            t.id
            for t in relevant
            if t.kind.is_incoming and not profile.is_resident_on(t.main_date)
        ),
        no_room_effect=tuple(t.id for t in known if t.no_room_effect_reason is not None),
    )
