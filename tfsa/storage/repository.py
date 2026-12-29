"""Saves the user's data and loads it for the room calculation.

These functions never commit. The caller decides when a whole change is finished, so a
failure part-way through cannot leave half of it saved. Every lookup includes the user, so
one person can never read or change another person's data.
"""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..models import CraFigure, Kind, Profile, ResidencyPeriod, RoomReport, Transaction
from ..room import calculate_room, counting_date
from .tables import (
    AccountRow,
    AnnualLimitRow,
    CraFigureRow,
    ResidencyPeriodRow,
    Source,
    TransactionRow,
    TransferConfirmationRow,
    UserRow,
    WarningKind,
    WarningRow,
    YearConfirmationRow,
)

EDITABLE = frozenset(
    {
        "kind",
        "amount",
        "original_amount",
        "currency",
        "transaction_date",
        "posting_date",
        "confirmed_year",
        "no_room_effect_reason",
    }
)


class NotFound(LookupError):
    """The record does not exist, was deleted, or belongs to someone else."""


# --- Personal details ---------------------------------------------------------------


def add_user(
    session: Session, date_of_birth: date, residency: Iterable[ResidencyPeriod]
) -> UserRow:
    profile = Profile(date_of_birth, tuple(residency))  # Rejects overlapping periods.
    user = UserRow(date_of_birth=date_of_birth)
    session.add(user)
    session.flush()
    for period in profile.residency:
        add_residency_period(session, user.id, period)
    return user


def replace_profile(
    session: Session, user_id: int, date_of_birth: date, residency: Iterable[ResidencyPeriod]
) -> None:
    """Correct the user's birth date and residency."""
    profile = Profile(date_of_birth, tuple(residency))
    user = session.get(UserRow, user_id)
    if user is None:
        raise NotFound("user not found")
    user.date_of_birth = date_of_birth
    session.execute(delete(ResidencyPeriodRow).where(ResidencyPeriodRow.user_id == user_id))
    session.flush()
    for period in profile.residency:
        add_residency_period(session, user_id, period)


def add_residency_period(
    session: Session, user_id: int, period: ResidencyPeriod
) -> ResidencyPeriodRow:
    row = ResidencyPeriodRow(user_id=user_id, start_date=period.start, end_date=period.end)
    session.add(row)
    session.flush()
    return row


def add_account(
    session: Session, user_id: int, institution: str, nickname: str
) -> AccountRow:
    account = AccountRow(user_id=user_id, institution=institution, nickname=nickname)
    session.add(account)
    session.flush()
    return account


def add_cra_figure(session: Session, user_id: int, figure: CraFigure) -> CraFigureRow:
    """Keep every lookup. The calculation uses the latest one (1.2)."""
    row = CraFigureRow(
        user_id=user_id,
        as_of_year=figure.as_of_year,
        amount=figure.amount,
        looked_up_on=figure.looked_up_on,
    )
    session.add(row)
    session.flush()
    return row


# --- Yearly confirmations and warnings ----------------------------------------------


def confirm_year(session: Session, user_id: int, year: int) -> None:
    """Mark a year's history as complete, or refresh the time it was confirmed."""
    if not load_profile(session, user_id).is_eligible(year):
        raise ValueError(f"{year} is not a year that gives this user room")
    session.execute(
        insert(YearConfirmationRow)
        .values(user_id=user_id, year=year)
        .on_conflict_do_update(
            index_elements=["user_id", "year"], set_={"confirmed_at": func.now()}
        )
    )


def unconfirm_year(session: Session, user_id: int, year: int) -> None:
    """Take back a confirmation made by mistake."""
    session.execute(
        delete(YearConfirmationRow).where(
            YearConfirmationRow.user_id == user_id, YearConfirmationRow.year == year
        )
    )


def _warn_if_confirmed(session: Session, user_id: int, years: set[int]) -> None:
    """Warn about a late change, but leave the year confirmed (1.3)."""
    confirmed = session.scalars(
        select(YearConfirmationRow.year).where(
            YearConfirmationRow.user_id == user_id, YearConfirmationRow.year.in_(years)
        )
    )
    for year in confirmed.all():
        session.execute(
            insert(WarningRow)
            .values(user_id=user_id, year=year, kind=WarningKind.LATE_CHANGE)
            .on_conflict_do_nothing(
                index_elements=["user_id", "year", "kind"],
                index_where=text("dismissed_at IS NULL"),
            )
        )


def open_warnings(session: Session, user_id: int) -> list[WarningRow]:
    return list(
        session.scalars(
            select(WarningRow)
            .where(WarningRow.user_id == user_id, WarningRow.dismissed_at.is_(None))
            .order_by(WarningRow.year)
        )
    )


def dismiss_warning(session: Session, user_id: int, warning_id: int) -> None:
    warning = session.scalar(
        select(WarningRow).where(WarningRow.id == warning_id, WarningRow.user_id == user_id)
    )
    if warning is None:
        raise NotFound("warning not found")
    if warning.dismissed_at is None:
        warning.dismissed_at = func.now()
        session.flush()


# --- Transactions -------------------------------------------------------------------


def _to_model(row: TransactionRow, confirmed_direct_transfer: bool) -> Transaction:
    return Transaction(
        id=str(row.id),
        kind=row.kind,
        amount=row.amount,
        transaction_date=row.transaction_date,
        posting_date=row.posting_date,
        confirmed_year=row.confirmed_year,
        confirmed_direct_transfer=confirmed_direct_transfer,
        no_room_effect_reason=row.no_room_effect_reason,
    )


def _find_transaction(session: Session, user_id: int, transaction_id: int) -> TransactionRow:
    row = session.scalar(
        select(TransactionRow)
        .join(AccountRow)
        .where(
            TransactionRow.id == transaction_id,
            TransactionRow.deleted_at.is_(None),
            AccountRow.user_id == user_id,
        )
    )
    if row is None:
        raise NotFound("transaction not found")
    return row


def _is_direct_transfer(session: Session, transaction_id: int) -> bool:
    found = select(TransferConfirmationRow.id).where(
        (TransferConfirmationRow.out_transaction_id == transaction_id)
        | (TransferConfirmationRow.in_transaction_id == transaction_id)
    )
    return session.scalar(found) is not None


def add_manual_transaction(
    session: Session,
    user_id: int,
    account_id: int,
    kind: Kind,
    amount: Decimal | None,
    transaction_date: date | None = None,
    posting_date: date | None = None,
    *,
    original_amount: Decimal | None = None,
    currency: str = "CAD",
    confirmed_year: int | None = None,
    no_room_effect_reason: str | None = None,
) -> TransactionRow:
    """Save a transaction typed in by the user. `amount` is in CAD, or None if not known yet."""
    owned = select(AccountRow.id).where(AccountRow.id == account_id, AccountRow.user_id == user_id)
    if session.scalar(owned) is None:
        raise NotFound("account not found")
    row = TransactionRow(
        account_id=account_id,
        kind=kind,
        amount=amount,
        transaction_date=transaction_date,
        posting_date=posting_date,
        original_amount=original_amount,
        currency=currency,
        confirmed_year=confirmed_year,
        no_room_effect_reason=no_room_effect_reason,
        source=Source.MANUAL,
    )
    counted_in = counting_date(_to_model(row, False)).year  # Also validates the values.
    session.add(row)
    session.flush()
    _warn_if_confirmed(session, user_id, {counted_in})
    return row


def update_transaction(
    session: Session, user_id: int, transaction_id: int, **changes: Any
) -> TransactionRow:
    if unknown := changes.keys() - EDITABLE:
        raise ValueError(f"cannot change: {', '.join(sorted(unknown))}")
    row = _find_transaction(session, user_id, transaction_id)
    direct = _is_direct_transfer(session, row.id)
    before = counting_date(_to_model(row, direct)).year
    previous = {name: getattr(row, name) for name in changes}
    for name, value in changes.items():
        setattr(row, name, value)
    try:
        after = counting_date(_to_model(row, direct)).year
    except (TypeError, ValueError):
        # Put the old values back, so a rejected edit is not saved by a later commit.
        for name, value in previous.items():
            setattr(row, name, value)
        raise
    row.user_edited = True
    session.flush()
    _warn_if_confirmed(session, user_id, {before, after})
    return row


def delete_transaction(session: Session, user_id: int, transaction_id: int) -> None:
    """Mark as deleted, so importing the same row later does not bring it back (2)."""
    row = _find_transaction(session, user_id, transaction_id)
    counted_in = counting_date(_to_model(row, _is_direct_transfer(session, row.id))).year
    row.deleted_at = func.now()
    session.flush()
    _warn_if_confirmed(session, user_id, {counted_in})


def confirm_transfer(
    session: Session, user_id: int, *, out_id: int | None = None, in_id: int | None = None
) -> TransferConfirmationRow:
    """Record that this was a direct transfer. Either side can be confirmed alone (1.5)."""
    if out_id is None and in_id is None:
        raise ValueError("a transfer needs at least one side")
    for transaction_id, expected in ((out_id, Kind.TRANSFER_OUT), (in_id, Kind.TRANSFER_IN)):
        if transaction_id is None:
            continue
        if _find_transaction(session, user_id, transaction_id).kind is not expected:
            raise ValueError(f"transaction {transaction_id} is not a {expected.value}")
        if _is_direct_transfer(session, transaction_id):
            raise ValueError(f"transaction {transaction_id} is already confirmed")
    row = TransferConfirmationRow(out_transaction_id=out_id, in_transaction_id=in_id)
    session.add(row)
    session.flush()
    return row


def remove_transfer(session: Session, user_id: int, transfer_id: int) -> None:
    """Take back a transfer confirmation made by mistake. The transactions stay."""
    row = session.get(TransferConfirmationRow, transfer_id)
    if row is None:
        raise NotFound("transfer not found")
    sides = [t for t in (row.out_transaction_id, row.in_transaction_id) if t is not None]
    owned = session.scalar(
        select(TransactionRow.id)
        .join(AccountRow)
        .where(TransactionRow.id.in_(sides), AccountRow.user_id == user_id)
        .limit(1)
    )
    if owned is None:
        raise NotFound("transfer not found")
    session.delete(row)
    session.flush()


# --- Calculating room ---------------------------------------------------------------


def load_profile(session: Session, user_id: int) -> Profile:
    user = session.get(UserRow, user_id)
    if user is None:
        raise NotFound("user not found")
    periods = session.scalars(
        select(ResidencyPeriodRow)
        .where(ResidencyPeriodRow.user_id == user_id)
        .order_by(ResidencyPeriodRow.start_date)
    )
    return Profile(
        user.date_of_birth, tuple(ResidencyPeriod(p.start_date, p.end_date) for p in periods)
    )


def _load_transactions(session: Session, user_id: int) -> list[Transaction]:
    confirmed: set[int] = set()
    pairs = select(
        TransferConfirmationRow.out_transaction_id, TransferConfirmationRow.in_transaction_id
    ).join(
        TransactionRow,
        (TransactionRow.id == TransferConfirmationRow.out_transaction_id)
        | (TransactionRow.id == TransferConfirmationRow.in_transaction_id),
    ).join(AccountRow).where(AccountRow.user_id == user_id)
    for pair in session.execute(pairs):
        confirmed.update(side for side in pair if side is not None)

    rows = session.scalars(
        select(TransactionRow)
        .join(AccountRow)
        .where(AccountRow.user_id == user_id, TransactionRow.deleted_at.is_(None))
        .order_by(TransactionRow.id)
    )
    return [_to_model(row, row.id in confirmed) for row in rows]


def room_report(session: Session, user_id: int, as_of: date) -> RoomReport:
    """Load everything about the user, across all their accounts, and work out their room."""
    figures = session.scalars(
        select(CraFigureRow)
        .where(CraFigureRow.user_id == user_id)
        # Newest first, so the last one entered wins when two share a lookup date.
        .order_by(CraFigureRow.id.desc())
    )
    return calculate_room(
        load_profile(session, user_id),
        _load_transactions(session, user_id),
        as_of,
        cra_figures=[CraFigure(f.as_of_year, f.amount, f.looked_up_on) for f in figures],
        confirmed_years=set(
            session.scalars(
                select(YearConfirmationRow.year).where(YearConfirmationRow.user_id == user_id)
            )
        ),
        limits={r.year: r.amount for r in session.scalars(select(AnnualLimitRow))},
    )
