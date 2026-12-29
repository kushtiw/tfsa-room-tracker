"""What the API accepts and returns. Amounts are sent as text, such as "500.00"."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, StringConstraints

from ..models import Balance, Kind, RoomReport
from ..storage.tables import Source

Id = Annotated[int, Field(ge=1, le=2**63 - 1)]
Year = Annotated[int, Field(ge=2009, le=2200)]
Money = Annotated[Decimal, Field(max_digits=12, decimal_places=2)]
PositiveMoney = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
# Always two decimals, so 500 and 500.00 are not shown differently.
MoneyOut = Annotated[Decimal, PlainSerializer(lambda value: f"{value:.2f}", return_type=str)]
# PostgreSQL cannot store a zero byte in text.
Name = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00]*$"
    ),
]
Reason = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\x00]*$"
    ),
]
Currency = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Za-z]{3}$")]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")  # A misspelled field is an error, not ignored.


class Response(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Requests -----------------------------------------------------------------------


class Residency(Request):
    model_config = ConfigDict(from_attributes=True)

    start: date
    end: date | None = Field(None, description="Last day of residency. Leave out if ongoing.")


class ProfileBody(Request):
    date_of_birth: date
    residency: list[Residency] = Field(min_length=1, max_length=50)


class AccountBody(Request):
    institution: Name
    nickname: Name


class CraFigureBody(Request):
    as_of_year: Year = Field(description="The figure applies to January 1 of this year.")
    amount: Money
    looked_up_on: date


class TransactionBody(Request):
    account_id: Id
    kind: Kind
    amount: PositiveMoney | None = Field(None, description="In CAD. Leave out if not known yet.")
    transaction_date: date | None = None
    posting_date: date | None = None
    original_amount: PositiveMoney | None = None
    currency: Currency = "CAD"
    confirmed_year: Year | None = None
    no_room_effect_reason: Reason | None = None


class TransactionChanges(Request):
    """Only the fields that are sent are changed."""

    kind: Kind = Field(None)  # Can be left out, but cannot be null.
    amount: PositiveMoney | None = None
    transaction_date: date | None = None
    posting_date: date | None = None
    original_amount: PositiveMoney | None = None
    currency: Currency = Field(None)
    confirmed_year: Year | None = None
    no_room_effect_reason: Reason | None = None


class TransferBody(Request):
    out_transaction_id: Id | None = None
    in_transaction_id: Id | None = None


class KeepBody(Request):
    kind: Kind | None = None
    amount: PositiveMoney | None = Field(None, description="CAD value, if the row has none.")
    no_room_effect_reason: Reason | None = None


class MergeBody(Request):
    transaction_id: Id


class UndoBody(Request):
    discard_changes: bool = False


# --- Responses ----------------------------------------------------------------------


class ProfileOut(Response):
    date_of_birth: date
    residency: list[Residency]


class AccountOut(Response):
    id: int
    institution: str
    nickname: str
    external_id_ending: str | None  # Never the full ID.


class CraFigureOut(Response):
    id: int
    as_of_year: int
    amount: MoneyOut
    looked_up_on: date


class YearOut(Response):
    year: int
    confirmed_at: datetime | None


class WarningOut(Response):
    id: int
    year: int
    message: str
    created_at: datetime


class TransactionOut(Response):
    id: int
    account_id: int
    kind: Kind
    amount: MoneyOut | None
    original_amount: MoneyOut | None
    currency: str
    transaction_date: date | None
    posting_date: date | None
    confirmed_year: int | None
    no_room_effect_reason: str | None
    source: Source
    user_edited: bool
    transfer_id: int | None  # Set if it was confirmed as a direct transfer.


class TransferOut(Response):
    id: int
    out_transaction_id: int | None
    in_transaction_id: int | None


class ImportOut(Response):
    id: int
    account_id: int
    filename: str
    uploaded_at: datetime
    undone_at: datetime | None


class ImportSummaryOut(Response):
    import_id: int
    added: list[int]
    skipped: list[int]
    needs_review: list[int]
    ignored: int
    other_accounts: int


class RowOut(Response):
    row_id: int
    data: dict[str, Any]


class ReviewOut(RowOut):
    is_recognized: bool
    possible_matches: list[int]


class ExcessOut(Response):
    start: date
    end: date | None
    peak: MoneyOut
    may_have_started_earlier: bool


class RoomOut(Response):
    as_of: date
    available_room: MoneyOut
    excess: MoneyOut
    excess_since: date | None
    excess_periods: list[ExcessOut]
    based_on: str
    is_provisional: bool
    is_unverified: bool
    is_incomplete: bool
    cautious_estimate: MoneyOut | None
    calculated_room: MoneyOut
    difference_from_cra: MoneyOut | None
    unconfirmed_years: list[int]
    missing_amounts: list[int]
    year_questions: list[int]
    non_resident_contributions: list[int]
    no_room_effect: list[int]
    notes: list[str]

    @classmethod
    def from_report(cls, report: RoomReport) -> "RoomOut":
        headline: Balance = report.headline
        return cls(
            as_of=report.as_of,
            available_room=headline.available_room,
            excess=headline.excess,
            excess_since=headline.excess_since,
            excess_periods=[ExcessOut.model_validate(p) for p in headline.excess_periods],
            based_on="history" if report.cra_figure is None else "cra_figure",
            is_provisional=report.is_provisional,
            is_unverified=report.is_unverified,
            is_incomplete=report.is_incomplete,
            cautious_estimate=report.cautious_estimate,
            calculated_room=report.calculated.available_room,
            difference_from_cra=report.difference_from_cra,
            unconfirmed_years=list(report.unconfirmed_years),
            missing_amounts=[int(i) for i in report.missing_amounts],
            year_questions=[int(i) for i in report.year_questions],
            non_resident_contributions=[int(i) for i in report.non_resident_contributions],
            no_room_effect=[int(i) for i in report.no_room_effect],
            notes=_notes(report),
        )


def _notes(report: RoomReport) -> list[str]:
    """Explain the labels in plain words, most important first."""
    notes = []
    if report.headline.excess:
        notes.append(
            "You are over your limit. CRA generally charges 1% per month on the excess."
        )
    if report.is_incomplete:
        notes.append("Incomplete: some transactions still need a Canadian dollar value.")
    if report.is_unverified:
        notes.append("Unverified: actual room may be lower until every year is confirmed.")
    if report.is_provisional:
        notes.append(
            "Provisional: the CRA figure was looked up before March, so it may be missing "
            "last year's transactions. Check it again later. "
            f"Cautious estimate until then: ${report.cautious_estimate:,.2f}."
        )
    if report.difference_from_cra:
        history = f"${report.calculated.available_room:,.2f}"
        cause = " Missing transactions could be why." if report.unconfirmed_years else ""
        notes.append(
            f"The CRA figure does not match your history, which alone gives {history}.{cause}"
        )
    if report.year_questions:
        notes.append("Some year-end transactions need their year confirmed.")
    if report.non_resident_contributions:
        notes.append("Some contributions were made while you were not resident in Canada.")
    return notes
