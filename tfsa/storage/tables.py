"""Database tables (DECISIONS.md section 4)."""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    MetaData,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.dialects.postgresql import JSONB, ExcludeConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ..models import Kind

Money = Numeric(12, 2)


class Source(Enum):
    MANUAL = "manual"
    IMPORT = "import"


class RowStatus(Enum):
    ADDED = "added"  # Created a transaction.
    DUPLICATE = "duplicate"  # Matched one that was already stored.
    IGNORED = "ignored"  # Does not affect room, such as a trade or dividend.
    NEEDS_REVIEW = "needs_review"  # Waiting for the user's answer.


class WarningKind(Enum):
    LATE_CHANGE = "late_change"  # A confirmed year was changed afterwards (1.3).


def _choice(enum: type[Enum], name: str) -> SqlEnum:
    """Store an enum as text with a CHECK, which is easier to extend than a native enum."""
    return SqlEnum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=20,
        values_callable=lambda members: [m.value for m in members],
    )


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "ix": "ix_%(table_name)s_%(column_0_name)s",
        }
    )
    type_annotation_map = {
        int: BigInteger,
        Decimal: Money,
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
    }


class UserRow(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    date_of_birth: Mapped[date]


class ResidencyPeriodRow(Base):
    __tablename__ = "residency_periods"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    start_date: Mapped[date]
    end_date: Mapped[date | None]  # Last day of residency; empty means ongoing.

    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="ends_after_start"),
        # PostgreSQL itself refuses overlapping periods for the same person.
        ExcludeConstraint(
            ("user_id", "="),
            (text("daterange(start_date, end_date, '[]')"), "&&"),
            name="ex_residency_periods_no_overlap",
            using="gist",
        ),
    )


class AnnualLimitRow(Base):
    __tablename__ = "annual_limits"

    year: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    amount: Mapped[Decimal]

    __table_args__ = (CheckConstraint("amount > 0", name="amount_positive"),)


class AccountRow(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    institution: Mapped[str] = mapped_column(String(100))
    nickname: Mapped[str] = mapped_column(String(100))
    # The ID in the institution's CSV, learned on the first import. Never log it in full.
    external_id: Mapped[str | None] = mapped_column(String(100))

    __table_args__ = (UniqueConstraint("user_id", "institution", "external_id"),)


class CraFigureRow(Base):
    __tablename__ = "cra_room_figures"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    as_of_year: Mapped[int]
    amount: Mapped[Decimal]  # Can be negative.
    looked_up_on: Mapped[date]

    __table_args__ = (
        CheckConstraint("as_of_year >= 2009", name="year_valid"),
        CheckConstraint(
            "extract(year from looked_up_on) >= as_of_year", name="looked_up_after_start"
        ),
    )


class YearConfirmationRow(Base):
    __tablename__ = "year_confirmations"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    year: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    confirmed_at: Mapped[datetime] = mapped_column(server_default=func.now())


class WarningRow(Base):
    __tablename__ = "warnings"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    year: Mapped[int]
    kind: Mapped[WarningKind] = mapped_column(_choice(WarningKind, "kind_known"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    dismissed_at: Mapped[datetime | None]

    __table_args__ = (
        # At most one open warning of each kind per year.
        Index(
            "uq_warnings_open",
            "user_id",
            "year",
            "kind",
            unique=True,
            postgresql_where=text("dismissed_at IS NULL"),
        ),
    )


class ImportRecord(Base):
    __tablename__ = "imports"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    filename: Mapped[str] = mapped_column(String(255))
    uploaded_at: Mapped[datetime] = mapped_column(server_default=func.now())
    undone_at: Mapped[datetime | None]


class TransactionRow(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[Kind] = mapped_column(_choice(Kind, "kind_known"))
    amount: Mapped[Decimal | None]  # CAD; empty until known.
    original_amount: Mapped[Decimal | None]
    currency: Mapped[str] = mapped_column(String(3), server_default="CAD")
    transaction_date: Mapped[date | None]
    posting_date: Mapped[date | None]
    confirmed_year: Mapped[int | None]
    no_room_effect_reason: Mapped[str | None]
    source: Mapped[Source] = mapped_column(_choice(Source, "source_known"))
    manual_original: Mapped[dict[str, Any] | None]  # Manual values before linking to a CSV row.
    user_edited: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    deleted_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("original_amount > 0", name="original_amount_positive"),
        CheckConstraint(
            "transaction_date IS NOT NULL OR posting_date IS NOT NULL", name="has_a_date"
        ),
        CheckConstraint("btrim(no_room_effect_reason) <> ''", name="reason_not_blank"),
    )


class ImportRow(Base):
    __tablename__ = "import_rows"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("imports.id", ondelete="CASCADE"))
    row_number: Mapped[int]
    raw_data: Mapped[dict[str, Any]]  # The original row. Never changed.
    bank_transaction_id: Mapped[str | None] = mapped_column(String(100))
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[RowStatus] = mapped_column(_choice(RowStatus, "status_known"))
    transaction_id: Mapped[int | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="SET NULL"), index=True
    )

    __table_args__ = (UniqueConstraint("import_id", "row_number"),)


class TransferConfirmationRow(Base):
    __tablename__ = "transfer_confirmations"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    out_transaction_id: Mapped[int | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), unique=True
    )
    in_transaction_id: Mapped[int | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), unique=True
    )

    __table_args__ = (
        CheckConstraint(
            "out_transaction_id IS NOT NULL OR in_transaction_id IS NOT NULL",
            name="has_a_side",
        ),
    )
