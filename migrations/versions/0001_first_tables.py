"""Create the first tables."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Copied here on purpose: a migration must keep working even if limits.py changes later.
LIMITS = {
    **dict.fromkeys(range(2009, 2013), 5000),
    **dict.fromkeys(range(2013, 2015), 5500),
    2015: 10000,
    **dict.fromkeys(range(2016, 2019), 5500),
    **dict.fromkeys(range(2019, 2023), 6000),
    2023: 6500,
    **dict.fromkeys(range(2024, 2027), 7000),
    2027: 7500,
}


def upgrade() -> None:
    # Lets the residency overlap rule compare user_id and dates together.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    op.create_table(
        'annual_limits',
        sa.Column('year', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('amount', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.CheckConstraint('amount > 0', name=op.f('ck_annual_limits_amount_positive')),
        sa.PrimaryKeyConstraint('year', name=op.f('pk_annual_limits')),
    )
    op.create_table(
        'users',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('date_of_birth', sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    )
    op.create_table(
        'accounts',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('institution', sa.String(length=100), nullable=False),
        sa.Column('nickname', sa.String(length=100), nullable=False),
        sa.Column('external_id', sa.String(length=100), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_accounts_user_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_accounts')),
        sa.UniqueConstraint('user_id', 'institution', 'external_id', name=op.f('uq_accounts_user_id')),
    )
    op.create_table(
        'cra_room_figures',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('as_of_year', sa.BigInteger(), nullable=False),
        sa.Column('amount', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('looked_up_on', sa.Date(), nullable=False),
        sa.CheckConstraint('as_of_year >= 2009', name=op.f('ck_cra_room_figures_year_valid')),
        sa.CheckConstraint('extract(year from looked_up_on) >= as_of_year', name=op.f('ck_cra_room_figures_looked_up_after_start')),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_cra_room_figures_user_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_cra_room_figures')),
    )
    op.create_index(op.f('ix_cra_room_figures_user_id'), 'cra_room_figures', ['user_id'], unique=False)
    op.create_table(
        'residency_periods',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('start_date', sa.Date(), nullable=False),
        sa.Column('end_date', sa.Date(), nullable=True),
        postgresql.ExcludeConstraint((sa.column('user_id'), '='), (sa.text("daterange(start_date, end_date, '[]')"), '&&'), using='gist', name='ex_residency_periods_no_overlap'),
        sa.CheckConstraint('end_date >= start_date', name=op.f('ck_residency_periods_ends_after_start')),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_residency_periods_user_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_residency_periods')),
    )
    op.create_table(
        'warnings',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('year', sa.BigInteger(), nullable=False),
        sa.Column('kind', sa.Enum('late_change', name='kind_known', native_enum=False, create_constraint=True, length=20), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('dismissed_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_warnings_user_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_warnings')),
    )
    op.create_index('uq_warnings_open', 'warnings', ['user_id', 'year', 'kind'], unique=True, postgresql_where=sa.text('dismissed_at IS NULL'))
    op.create_table(
        'year_confirmations',
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('year', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_year_confirmations_user_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id', 'year', name=op.f('pk_year_confirmations')),
    )
    op.create_table(
        'imports',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('account_id', sa.BigInteger(), nullable=False),
        sa.Column('filename', sa.String(length=255), nullable=False),
        sa.Column('uploaded_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('undone_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], name=op.f('fk_imports_account_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_imports')),
    )
    op.create_index(op.f('ix_imports_account_id'), 'imports', ['account_id'], unique=False)
    op.create_table(
        'transactions',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('account_id', sa.BigInteger(), nullable=False),
        sa.Column('kind', sa.Enum('contribution', 'withdrawal', 'transfer_in', 'transfer_out', 'unknown_in', 'unknown_out', name='kind_known', native_enum=False, create_constraint=True, length=20), nullable=False),
        sa.Column('amount', sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column('original_amount', sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column('currency', sa.String(length=3), server_default='CAD', nullable=False),
        sa.Column('transaction_date', sa.Date(), nullable=True),
        sa.Column('posting_date', sa.Date(), nullable=True),
        sa.Column('confirmed_year', sa.BigInteger(), nullable=True),
        sa.Column('no_room_effect_reason', sa.String(), nullable=True),
        sa.Column('source', sa.Enum('manual', 'import', name='source_known', native_enum=False, create_constraint=True, length=20), nullable=False),
        sa.Column('manual_original', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('user_edited', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("btrim(no_room_effect_reason) <> ''", name=op.f('ck_transactions_reason_not_blank')),
        sa.CheckConstraint('amount > 0', name=op.f('ck_transactions_amount_positive')),
        sa.CheckConstraint('original_amount > 0', name=op.f('ck_transactions_original_amount_positive')),
        sa.CheckConstraint('transaction_date IS NOT NULL OR posting_date IS NOT NULL', name=op.f('ck_transactions_has_a_date')),
        sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], name=op.f('fk_transactions_account_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_transactions')),
    )
    op.create_index(op.f('ix_transactions_account_id'), 'transactions', ['account_id'], unique=False)
    op.create_table(
        'import_rows',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('import_id', sa.BigInteger(), nullable=False),
        sa.Column('row_number', sa.BigInteger(), nullable=False),
        sa.Column('raw_data', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('bank_transaction_id', sa.String(length=100), nullable=True),
        sa.Column('fingerprint', sa.String(length=64), nullable=False),
        sa.Column('status', sa.Enum('added', 'duplicate', 'ignored', 'needs_review', name='status_known', native_enum=False, create_constraint=True, length=20), nullable=False),
        sa.Column('transaction_id', sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(['import_id'], ['imports.id'], name=op.f('fk_import_rows_import_id'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['transaction_id'], ['transactions.id'], name=op.f('fk_import_rows_transaction_id'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_import_rows')),
        sa.UniqueConstraint('import_id', 'row_number', name=op.f('uq_import_rows_import_id')),
    )
    op.create_index(op.f('ix_import_rows_fingerprint'), 'import_rows', ['fingerprint'], unique=False)
    op.create_index(op.f('ix_import_rows_transaction_id'), 'import_rows', ['transaction_id'], unique=False)
    op.create_table(
        'transfer_confirmations',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('out_transaction_id', sa.BigInteger(), nullable=True),
        sa.Column('in_transaction_id', sa.BigInteger(), nullable=True),
        sa.CheckConstraint('out_transaction_id IS NOT NULL OR in_transaction_id IS NOT NULL', name=op.f('ck_transfer_confirmations_has_a_side')),
        sa.ForeignKeyConstraint(['in_transaction_id'], ['transactions.id'], name=op.f('fk_transfer_confirmations_in_transaction_id'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['out_transaction_id'], ['transactions.id'], name=op.f('fk_transfer_confirmations_out_transaction_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_transfer_confirmations')),
        sa.UniqueConstraint('in_transaction_id', name=op.f('uq_transfer_confirmations_in_transaction_id')),
        sa.UniqueConstraint('out_transaction_id', name=op.f('uq_transfer_confirmations_out_transaction_id')),
    )

    annual_limits = sa.table("annual_limits", sa.column("year"), sa.column("amount"))
    op.bulk_insert(annual_limits, [{"year": y, "amount": a} for y, a in LIMITS.items()])


def downgrade() -> None:
    for table in (
        "transfer_confirmations",
        "import_rows",
        "transactions",
        "imports",
        "year_confirmations",
        "warnings",
        "residency_periods",
        "cra_room_figures",
        "accounts",
        "users",
        "annual_limits",
    ):
        op.drop_table(table)
