"""Reads Wealthsimple's activities export. It does not touch the database.

Only row types seen in real exports are recognized. Anything else is marked as unknown, so
the user is asked instead of the app guessing (DECISIONS.md section 2).
"""

import csv
import hashlib
import io
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from .models import Kind, Transaction

COLUMNS = (
    "effective_date", "effective_time", "settlement_date", "account_id", "account_name",
    "account_type", "activity_type", "activity_sub_type", "description", "direction",
    "symbol", "name", "currency", "quantity", "unit_price", "commission", "net_cash_amount",
)  # fmt: skip

# These happen inside the TFSA. "Tax" is tax withheld on dividends, not a residency sign.
NO_ROOM_EFFECT = frozenset({"trade", "dividend", "tax"})


class CsvError(ValueError):
    """The file cannot be imported. The message is safe to show to the user."""


@dataclass(frozen=True)
class CashRow:
    """A row that may affect room."""

    kind: Kind
    amount: Decimal | None  # CAD, or None if the user has to enter it.
    original_amount: Decimal | None  # Only for other currencies.
    currency: str
    day: date
    fingerprint: str

    @property
    def is_recognized(self) -> bool:
        return self.kind not in (Kind.UNKNOWN_IN, Kind.UNKNOWN_OUT)

    @property
    def value(self) -> tuple[bool, str, Decimal | None]:
        """Direction, currency and amount: what two rows must share to be a near match."""
        return self.kind.is_incoming, self.currency, self.original_amount or self.amount


@dataclass(frozen=True)
class FileRow:
    number: int  # 1 is the first row after the header.
    raw: dict[str, str]
    cash: CashRow | None  # None if the row does not affect room.

    @property
    def account_id(self) -> str:
        return self.raw["account_id"]


def _tidy(text: str) -> str:
    return " ".join(text.split()).casefold()


def _number(text: str) -> Decimal | None:
    if not text.strip():
        return None
    value = Decimal(text.strip())
    if not value.is_finite():
        raise InvalidOperation
    return value


def fingerprint(raw: Mapping[str, str]) -> str:
    """Identify a row by its contents, ignoring capitals, spacing and forms like 5 and 5.00."""
    parts = [
        _tidy(raw[name])
        for name in ("effective_date", "effective_time", "activity_type", "activity_sub_type",
                     "description", "symbol", "currency")
    ]  # fmt: skip
    for name in ("quantity", "net_cash_amount"):
        value = _number(raw[name])
        parts.append("" if value is None else format(value.normalize(), "f"))
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def read_cash_row(raw: Mapping[str, str]) -> CashRow | None:
    """Work out what a row means. Raises ValueError if its values make no sense."""
    if _tidy(raw["activity_type"]) in NO_ROOM_EFFECT:
        return None

    day = date.fromisoformat(raw["effective_date"].strip())
    cash = _number(raw["net_cash_amount"])
    currency = raw["currency"].strip().upper()
    if len(currency) != 3:
        raise ValueError("currency should be a three-letter code")

    label = tuple(_tidy(raw[n]) for n in ("activity_type", "activity_sub_type", "description"))
    if label == ("moneymovement", "eft", "deposit") and cash is not None and cash > 0:
        kind = Kind.CONTRIBUTION
    elif cash is not None and cash < 0:
        kind = Kind.UNKNOWN_OUT
    else:
        kind = Kind.UNKNOWN_IN

    amount = abs(cash) if cash else None  # Zero or blank: the user has to enter the value.
    if amount is not None and amount >= 10**10:
        raise ValueError("the amount is too large")
    is_cad = currency == "CAD"
    # Building a Transaction checks the amount and date.
    Transaction("check", kind, amount, day)
    return CashRow(
        kind=kind,
        amount=amount if is_cad else None,
        original_amount=None if is_cad else amount,
        currency=currency,
        day=day,
        fingerprint=fingerprint(raw),
    )


def read_csv(content: bytes) -> list[FileRow]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvError("The file is not a UTF-8 text file.") from None
    if "\0" in text:
        raise CsvError("The file is damaged: it contains binary data.")

    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    rows: list[FileRow] = []
    try:
        if missing := set(COLUMNS) - set(reader.fieldnames or ()):
            raise CsvError(
                "This is not a Wealthsimple activities export. "
                f"Missing columns: {', '.join(sorted(missing))}."
            )
        for number, raw in enumerate(reader, start=1):
            if None in raw or None in raw.values():
                raise CsvError(f"Row {number} has the wrong number of columns.")
            try:
                rows.append(FileRow(number, raw, read_cash_row(raw)))
            except (ValueError, InvalidOperation) as error:
                detail = "a number is not valid" if isinstance(error, InvalidOperation) else error
                raise CsvError(f"Row {number} could not be read: {detail}.") from None
    except csv.Error as error:
        raise CsvError(f"The file is damaged: {error}.") from None
    if not rows:
        raise CsvError("The file has no activity rows.")
    return rows
