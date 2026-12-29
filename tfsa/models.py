"""Inputs and results for the room calculation. Nothing here knows about a database or CSV."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum

from .limits import FIRST_YEAR


def _check_money(value: Decimal, name: str) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal")
    if not value.is_finite() or value != round(value, 2):
        raise ValueError(f"{name} must be a finite amount in whole cents")


class Kind(Enum):
    """What a transaction is. UNKNOWN means the import did not recognize the row type."""

    CONTRIBUTION = "contribution"
    WITHDRAWAL = "withdrawal"
    TRANSFER_IN = "transfer_in"
    TRANSFER_OUT = "transfer_out"
    UNKNOWN_IN = "unknown_in"
    UNKNOWN_OUT = "unknown_out"

    @property
    def is_incoming(self) -> bool:
        return self in (Kind.CONTRIBUTION, Kind.TRANSFER_IN, Kind.UNKNOWN_IN)

    @property
    def is_transfer(self) -> bool:
        return self in (Kind.TRANSFER_IN, Kind.TRANSFER_OUT)


@dataclass(frozen=True)
class Transaction:
    """One movement of money in or out of a TFSA. Trades and dividends are not included."""

    id: str
    kind: Kind
    amount: Decimal | None  # Positive CAD value. None means it still has to be entered.
    transaction_date: date | None = None
    posting_date: date | None = None
    confirmed_year: int | None = None
    confirmed_direct_transfer: bool = False
    no_room_effect_reason: str | None = None

    def __post_init__(self) -> None:
        if self.amount is not None:
            _check_money(self.amount, "amount")
            if self.amount <= 0:
                raise ValueError("amount must be positive; kind gives the direction")
        if self.transaction_date is None and self.posting_date is None:
            raise ValueError("a transaction needs at least one date")
        if self.main_date.year < FIRST_YEAR:
            raise ValueError(f"TFSAs did not exist before {FIRST_YEAR}")
        if self.confirmed_year is not None:
            years = [d.year for d in (self.transaction_date, self.posting_date) if d]
            if not min(years) - 1 <= self.confirmed_year <= max(years) + 1:
                raise ValueError("confirmed_year is too far from the transaction's dates")
        if self.confirmed_direct_transfer and not self.kind.is_transfer:
            raise ValueError("only a transfer can be confirmed as a direct transfer")
        if self.no_room_effect_reason is not None and not self.no_room_effect_reason.strip():
            raise ValueError("a reason is required for 'doesn't affect room'")

    @property
    def main_date(self) -> date:
        return self.transaction_date or self.posting_date

    @property
    def affects_room(self) -> bool:
        return not self.confirmed_direct_transfer and self.no_room_effect_reason is None


@dataclass(frozen=True)
class ResidencyPeriod:
    """A stretch of time when the person was resident in Canada."""

    start: date
    end: date | None = None  # Last day of residency; None means it is ongoing.

    def __post_init__(self) -> None:
        if self.end is not None and self.end < self.start:
            raise ValueError("a residency period cannot end before it starts")

    def includes(self, day: date) -> bool:
        return self.start <= day and (self.end is None or day <= self.end)

    def touches_year(self, year: int) -> bool:
        return self.start.year <= year and (self.end is None or year <= self.end.year)


@dataclass(frozen=True)
class CraFigure:
    """Room reported by the Canada Revenue Agency for January 1 of one year."""

    as_of_year: int  # The figure applies to January 1 of this year.
    amount: Decimal  # Can be negative.
    looked_up_on: date

    def __post_init__(self) -> None:
        _check_money(self.amount, "amount")
        if self.as_of_year < FIRST_YEAR:
            raise ValueError(f"TFSAs did not exist before {FIRST_YEAR}")
        if self.looked_up_on < date(self.as_of_year, 1, 1):
            raise ValueError("a CRA figure cannot be looked up before its January 1")

    @property
    def is_provisional(self) -> bool:
        # Issuers have until the end of February to report the previous year.
        return self.looked_up_on < date(self.as_of_year, 3, 1)


@dataclass(frozen=True)
class Profile:
    """The personal details that decide which years give room."""

    date_of_birth: date
    residency: tuple[ResidencyPeriod, ...]

    def __post_init__(self) -> None:
        periods = sorted(self.residency, key=lambda p: p.start)
        for earlier, later in zip(periods, periods[1:]):
            if earlier.end is None or later.start <= earlier.end:
                raise ValueError("residency periods cannot overlap")

    def is_eligible(self, year: int) -> bool:
        return (
            year >= max(FIRST_YEAR, self.date_of_birth.year + 18)
            and any(p.touches_year(year) for p in self.residency)
        )

    def is_resident_on(self, day: date) -> bool:
        return any(p.includes(day) for p in self.residency)


@dataclass(frozen=True)
class ExcessPeriod:
    """A stretch of time when contributions were over the limit."""

    start: date
    end: date | None  # The day the excess was gone; None means it is ongoing.
    peak: Decimal
    may_have_started_earlier: bool = False  # True when the CRA figure was already negative.


@dataclass(frozen=True)
class Balance:
    """Room on one day, worked out from one starting point."""

    available_room: Decimal
    excess: Decimal
    excess_periods: tuple[ExcessPeriod, ...]
    openings: dict[int, Decimal] = field(repr=False)  # Room each January 1; can be negative.

    @property
    def excess_since(self) -> date | None:
        if self.excess_periods and self.excess_periods[-1].end is None:
            return self.excess_periods[-1].start
        return None


@dataclass(frozen=True)
class RoomReport:
    """The result, plus everything the user should know or check about it."""

    as_of: date
    headline: Balance  # Based on the CRA figure if there is one, otherwise on the history.
    calculated: Balance  # Always based on the full history.
    cra_figure: CraFigure | None
    cautious_estimate: Decimal | None  # Only while the CRA figure is provisional.
    difference_from_cra: Decimal | None  # Calculated minus CRA, on the figure's January 1.
    unconfirmed_years: tuple[int, ...]
    missing_amounts: tuple[str, ...]  # Transaction ids
    year_questions: tuple[str, ...]
    non_resident_contributions: tuple[str, ...]
    no_room_effect: tuple[str, ...]

    @property
    def is_provisional(self) -> bool:
        return self.cra_figure is not None and self.cra_figure.is_provisional

    @property
    def is_unverified(self) -> bool:
        return self.cra_figure is None and bool(self.unconfirmed_years)

    @property
    def is_incomplete(self) -> bool:
        return bool(self.missing_amounts)
