"""Imports Wealthsimple files, answers questions about their rows, and undoes imports.

The duplicate rules are in DECISIONS.md section 3. Like repository.py, nothing here commits.
"""

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ..models import Kind
from ..room import counting_date
from ..wealthsimple import CashRow, CsvError, FileRow, read_cash_row, read_csv
from .repository import NotFound, _is_direct_transfer, _to_model, _warn_if_confirmed
from .tables import (
    AccountRow,
    ImportRecord,
    ImportRow,
    RowStatus,
    Source,
    TransactionRow,
)

IMPORTED_WINDOW_DAYS = 3  # Short enough that weekly deposits are not questioned.
MANUAL_WINDOW_DAYS = 30  # People often remember the month but not the day.

# What a manual entry gets back when the import it was linked to is undone.
RESTORED = ("amount", "original_amount", "currency", "transaction_date", "posting_date",
            "confirmed_year", "user_edited")  # fmt: skip


class ChooseAccount(CsvError):
    """The file covers several TFSAs, so the user has to say which one this account is."""

    def __init__(self, external_ids: Collection[str]) -> None:
        self.external_ids = sorted(external_ids)
        super().__init__("The file covers several TFSAs. Choose which one to import.")


class ChangesWouldBeLost(Exception):
    """Undoing would remove transactions the user has changed. Ask first."""

    def __init__(self, transaction_ids: list[int]) -> None:
        self.transaction_ids = transaction_ids
        super().__init__("Some of these transactions were changed after the import.")


@dataclass
class ImportSummary:
    import_id: int
    added: list[int] = field(default_factory=list)  # Import row ids
    skipped: list[int] = field(default_factory=list)
    needs_review: list[int] = field(default_factory=list)
    ignored: int = 0
    other_accounts: int = 0  # Rows left out because they belong to another account.


@dataclass(frozen=True)
class Review:
    """A question for the user about one row."""

    row_id: int
    raw: dict[str, Any]
    is_recognized: bool
    possible_matches: tuple[int, ...]  # Transaction ids


# --- Lookups ------------------------------------------------------------------------


def _find_account(session: Session, user_id: int, account_id: int) -> AccountRow:
    """Lock the account, so two imports cannot both add the same row."""
    account = session.scalar(
        select(AccountRow)
        .where(AccountRow.id == account_id, AccountRow.user_id == user_id)
        .with_for_update()
    )
    if account is None:
        raise NotFound("account not found")
    return account


def _find_import(session: Session, user_id: int, import_id: int) -> ImportRecord:
    record = session.scalar(
        select(ImportRecord)
        .join(AccountRow)
        .where(
            ImportRecord.id == import_id,
            ImportRecord.undone_at.is_(None),
            AccountRow.user_id == user_id,
        )
    )
    if record is None:
        raise NotFound("import not found")
    _find_account(session, user_id, record.account_id)
    return record


def _find_row(
    session: Session, user_id: int, row_id: int, status: RowStatus
) -> tuple[ImportRow, ImportRecord, CashRow]:
    row = session.get(ImportRow, row_id)
    if row is None:
        raise NotFound("row not found")
    record = _find_import(session, user_id, row.import_id)
    session.refresh(row)  # The account is locked now, so this is the latest version.
    if row.status is not status:
        raise NotFound(f"row is not marked {status.value}")
    return row, record, read_cash_row(row.raw_data)


def _linked_rows(session: Session, account_id: int) -> dict[int, list[ImportRow]]:
    """The rows behind each of an account's transactions, from imports not undone."""
    linked: dict[int, list[ImportRow]] = defaultdict(list)
    rows = session.scalars(
        select(ImportRow)
        .join(ImportRecord)
        .where(
            ImportRecord.account_id == account_id,
            ImportRecord.undone_at.is_(None),
            ImportRow.transaction_id.is_not(None),
        )
        .order_by(ImportRow.id)
    )
    for row in rows:
        linked[row.transaction_id].append(row)
    return linked


def _near_matches(
    session: Session, account_id: int, cash: CashRow, exclude: Collection[int]
) -> list[int]:
    """Transactions that may be the same as this row, but do not match it exactly.

    `exclude` holds transactions already matched by the same file. One file lists each
    transaction once, so its other rows must be different transactions.
    """
    found = []
    linked = _linked_rows(session, account_id)
    for txn in session.scalars(
        select(TransactionRow)
        .where(TransactionRow.account_id == account_id)
        .order_by(TransactionRow.id)
    ):
        if txn.id in exclude:
            continue
        if rows := linked.get(txn.id):
            # Compare with the original rows, because the user may have edited the values.
            originals = [read_cash_row(row.raw_data) for row in rows]
            if any(
                o.value == cash.value and abs((o.day - cash.day).days) <= IMPORTED_WINDOW_DAYS
                for o in originals
            ):
                found.append(txn.id)
        elif txn.source is Source.MANUAL and txn.deleted_at is None:
            value = (txn.kind.is_incoming, txn.currency, txn.original_amount or txn.amount)
            day = txn.transaction_date or txn.posting_date
            if value == cash.value and abs((day - cash.day).days) <= MANUAL_WINDOW_DAYS:
                found.append(txn.id)
    return found


def _year(session: Session, txn: TransactionRow) -> int:
    return counting_date(_to_model(txn, _is_direct_transfer(session, txn.id))).year


# --- Importing ----------------------------------------------------------------------


def _rows_for_account(
    session: Session, account: AccountRow, rows: list[FileRow], external_id: str | None
) -> list[FileRow]:
    """Pick this account's rows, and learn its Wealthsimple ID on the first import."""
    tfsa_ids = {r.account_id for r in rows if r.raw["account_type"].strip().upper() == "TFSA"}
    if not tfsa_ids:
        raise CsvError("The file has no TFSA activity.")
    if account.external_id is None:
        if external_id is None:
            if len(tfsa_ids) > 1:
                raise ChooseAccount(tfsa_ids)
            (external_id,) = tfsa_ids
        elif external_id not in tfsa_ids:
            raise CsvError("The chosen TFSA is not in this file.")
        taken = select(AccountRow.id).where(
            AccountRow.user_id == account.user_id,
            AccountRow.institution == account.institution,
            AccountRow.external_id == external_id,
        )
        if session.scalar(taken) is not None:
            raise CsvError("This file belongs to another of your accounts.")
        account.external_id = external_id
    elif account.external_id not in tfsa_ids or external_id not in (None, account.external_id):
        raise CsvError("This file belongs to a different account.")
    return [r for r in rows if r.account_id == account.external_id]


def _add_transaction(session: Session, account_id: int, cash: CashRow, kind: Kind) -> TransactionRow:
    txn = TransactionRow(
        account_id=account_id,
        kind=kind,
        amount=cash.amount,
        original_amount=cash.original_amount,
        currency=cash.currency,
        transaction_date=cash.day,
        source=Source.IMPORT,
    )
    session.add(txn)
    session.flush()
    return txn


def import_file(
    session: Session,
    user_id: int,
    account_id: int,
    filename: str,
    content: bytes,
    external_id: str | None = None,
) -> ImportSummary:
    """Save every row, and add transactions for the ones not stored yet.

    `external_id` is only needed to answer ChooseAccount.
    """
    file_rows = read_csv(content)
    account = _find_account(session, user_id, account_id)
    own_rows = _rows_for_account(session, account, file_rows, external_id)

    record = ImportRecord(account_id=account_id, filename=filename[:255])
    session.add(record)
    session.flush()
    summary = ImportSummary(record.id, other_accounts=len(file_rows) - len(own_rows))

    # Transactions already stored for each fingerprint, including ones the user deleted.
    stored: dict[str, list[int]] = defaultdict(list)
    for txn_id, rows in _linked_rows(session, account_id).items():
        for print_ in {row.fingerprint for row in rows}:
            stored[print_].append(txn_id)

    # First match identical rows one to one. Only the extra copies are new.
    new_rows: list[FileRow] = []
    matched: set[int] = set()
    for file_row in own_rows:
        cash = file_row.cash
        row = ImportRow(
            import_id=record.id,
            row_number=file_row.number,
            raw_data=file_row.raw,
            fingerprint="",
            status=RowStatus.IGNORED,
        )
        if cash is None:
            summary.ignored += 1
        else:
            row.fingerprint = cash.fingerprint
            unused = [t for t in stored[cash.fingerprint] if t not in matched]
            if not unused:
                new_rows.append(file_row)
                continue
            row.status, row.transaction_id = RowStatus.DUPLICATE, unused[0]
            matched.add(unused[0])
        session.add(row)
        session.flush()
        if cash is not None:
            summary.skipped.append(row.id)

    # Look for near matches before adding anything, so new rows are not compared together.
    near = {
        r.number: bool(_near_matches(session, account_id, r.cash, matched)) for r in new_rows
    }
    years: set[int] = set()
    for file_row in new_rows:
        cash = file_row.cash
        ask = near[file_row.number] or not cash.is_recognized
        # Until answered, money in uses room. Money out must not add any, so it stays unknown.
        kind = Kind.UNKNOWN_OUT if ask and not cash.kind.is_incoming else cash.kind
        txn = _add_transaction(session, account_id, cash, kind)
        row = ImportRow(
            import_id=record.id,
            row_number=file_row.number,
            raw_data=file_row.raw,
            fingerprint=cash.fingerprint,
            status=RowStatus.NEEDS_REVIEW if ask else RowStatus.ADDED,
            transaction_id=txn.id,
        )
        session.add(row)
        session.flush()
        (summary.needs_review if ask else summary.added).append(row.id)
        years.add(_year(session, txn))
    _warn_if_confirmed(session, user_id, years)
    return summary


# --- Answering questions ------------------------------------------------------------


def _same_file_transactions(session: Session, import_id: int) -> set[int]:
    return set(
        session.scalars(
            select(ImportRow.transaction_id).where(
                ImportRow.import_id == import_id, ImportRow.transaction_id.is_not(None)
            )
        )
    )


def open_reviews(session: Session, user_id: int) -> list[Review]:
    found = session.execute(
        select(ImportRow, ImportRecord.account_id)
        .join(ImportRecord, ImportRow.import_id == ImportRecord.id)
        .join(AccountRow, ImportRecord.account_id == AccountRow.id)
        .where(
            AccountRow.user_id == user_id,
            ImportRecord.undone_at.is_(None),
            ImportRow.status == RowStatus.NEEDS_REVIEW,
        )
        .order_by(ImportRow.id)
    ).all()
    reviews = []
    for row, account_id in found:
        cash = read_cash_row(row.raw_data)
        exclude = _same_file_transactions(session, row.import_id)
        matches = _near_matches(session, account_id, cash, exclude)
        reviews.append(Review(row.id, row.raw_data, cash.is_recognized, tuple(matches)))
    return reviews


def keep_row(
    session: Session,
    user_id: int,
    row_id: int,
    *,
    kind: Kind | None = None,
    amount: Decimal | None = None,
    no_room_effect_reason: str | None = None,
) -> TransactionRow:
    """The user says this row is its own transaction, and what it is if that was unclear.

    `amount` is the CAD value, for rows that do not have one.
    """
    row, _, cash = _find_row(session, user_id, row_id, RowStatus.NEEDS_REVIEW)
    if kind is None and not cash.is_recognized and no_room_effect_reason is None:
        raise ValueError("say what kind of transaction this is, or why it does not affect room")
    kind = kind or cash.kind
    if kind.is_incoming != cash.kind.is_incoming and cash.value[2] is not None:
        raise ValueError("the answer does not match the direction of the money")
    if amount is not None and cash.amount is not None:
        raise ValueError("this row already has a CAD amount")

    txn = session.get(TransactionRow, row.transaction_id)
    before = _year(session, txn)
    checked = TransactionRow(  # Never saved. It only checks the answer before any change.
        id=txn.id,
        kind=kind,
        amount=amount if amount is not None else txn.amount,
        transaction_date=txn.transaction_date,
        posting_date=txn.posting_date,
        confirmed_year=txn.confirmed_year,
        no_room_effect_reason=no_room_effect_reason,
    )
    _to_model(checked, _is_direct_transfer(session, txn.id))
    txn.kind, txn.amount = checked.kind, checked.amount
    txn.no_room_effect_reason = no_room_effect_reason
    txn.user_edited = True
    row.status = RowStatus.ADDED
    session.flush()
    _warn_if_confirmed(session, user_id, {before, _year(session, txn)})
    return txn


def merge_row(
    session: Session, user_id: int, row_id: int, transaction_id: int
) -> TransactionRow:
    """The user says this row is a transaction that is already stored."""
    row, record, cash = _find_row(session, user_id, row_id, RowStatus.NEEDS_REVIEW)
    exclude = _same_file_transactions(session, record.id)
    if transaction_id not in _near_matches(session, record.account_id, cash, exclude):
        raise ValueError("that transaction is not a possible match for this row")

    target = session.get(TransactionRow, transaction_id)
    extra = session.get(TransactionRow, row.transaction_id)
    years = {_year(session, target), _year(session, extra)}

    # Later files may already point to the extra transaction, so move all of its rows.
    session.execute(
        update(ImportRow)
        .where(ImportRow.transaction_id == extra.id)
        .values(transaction_id=target.id)
    )
    row.status = RowStatus.DUPLICATE
    session.delete(extra)
    if target.source is Source.MANUAL and target.manual_original is None:
        _use_file_values(target, cash)
    session.flush()
    years.add(_year(session, target))
    _warn_if_confirmed(session, user_id, years)
    return target


def _use_file_values(txn: TransactionRow, cash: CashRow) -> None:
    """Give a manual entry the file's date, and remember its own values for undo."""
    txn.manual_original = {
        name: value if value is None or isinstance(value, bool | int) else str(value)
        for name, value in ((name, getattr(txn, name)) for name in RESTORED)
    }
    txn.transaction_date, txn.posting_date = cash.day, None
    if txn.confirmed_year is not None and abs(txn.confirmed_year - cash.day.year) > 1:
        txn.confirmed_year = None
    txn.user_edited = False


def _restore_manual_values(txn: TransactionRow) -> None:
    for name, value in txn.manual_original.items():
        if value is not None and name in ("amount", "original_amount"):
            value = Decimal(value)
        elif value is not None and name in ("transaction_date", "posting_date"):
            value = date.fromisoformat(value)
        setattr(txn, name, value)
    txn.manual_original = None


def add_skipped_row(session: Session, user_id: int, row_id: int) -> TransactionRow:
    """The user says a skipped row was a real, separate transaction."""
    row, record, cash = _find_row(session, user_id, row_id, RowStatus.DUPLICATE)
    txn = _add_transaction(session, record.account_id, cash, cash.kind)
    row.transaction_id = txn.id
    row.status = RowStatus.ADDED if cash.is_recognized else RowStatus.NEEDS_REVIEW
    session.flush()
    _warn_if_confirmed(session, user_id, {_year(session, txn)})
    return txn


# --- Undoing ------------------------------------------------------------------------


def undo_import(
    session: Session, user_id: int, import_id: int, *, discard_changes: bool = False
) -> None:
    """Remove what only this import supports. Manual entries get their own values back.

    Raises ChangesWouldBeLost, changing nothing, unless `discard_changes` is set.
    """
    record = _find_import(session, user_id, import_id)
    affected = [
        session.get(TransactionRow, txn_id)
        for txn_id, rows in _linked_rows(session, record.account_id).items()
        if all(row.import_id == import_id for row in rows)
    ]
    changed = [
        txn.id
        for txn in affected
        if txn.user_edited or txn.deleted_at or _is_direct_transfer(session, txn.id)
    ]
    if changed and not discard_changes:
        raise ChangesWouldBeLost(changed)

    years = {_year(session, txn) for txn in affected if txn.deleted_at is None}
    manual = [txn for txn in affected if txn.source is Source.MANUAL]
    for txn in manual:
        if txn.manual_original is not None:
            _restore_manual_values(txn)
    session.flush()
    years |= {_year(session, txn) for txn in manual if txn.deleted_at is None}

    session.execute(
        update(ImportRow).where(ImportRow.import_id == import_id).values(transaction_id=None)
    )
    imported = [txn.id for txn in affected if txn.source is Source.IMPORT]
    session.execute(delete(TransactionRow).where(TransactionRow.id.in_(imported)))
    record.undone_at = func.now()
    session.flush()
    _warn_if_confirmed(session, user_id, years)
