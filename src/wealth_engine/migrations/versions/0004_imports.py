"""import batches, staged rows and category rules

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "import_batches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("importer", sa.String(length=50), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("file_hash", sa.String(length=64), nullable=False),
        sa.Column("bank_account", sa.String(length=50)),
        sa.Column("bank_balance", sa.Integer()),
        sa.Column("bank_balance_date", sa.Date()),
        sa.Column("uploaded_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_import_batches_file_hash", "import_batches", ["file_hash"])
    op.create_table(
        "staged_rows",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "batch_id",
            sa.Integer(),
            sa.ForeignKey("import_batches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("bank_type", sa.String(length=20)),
        sa.Column("balance_after", sa.Integer()),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("category_id", sa.Integer(), sa.ForeignKey("categories.id")),
        sa.Column("property_id", sa.Integer(), sa.ForeignKey("accounts.id")),
        sa.Column("notes", sa.Text()),
        sa.Column("suggestion", sa.String(length=50)),
        sa.Column("duplicate_of_id", sa.Integer(), sa.ForeignKey("transactions.id")),
        sa.Column("transaction_id", sa.Integer(), sa.ForeignKey("transactions.id")),
        sa.UniqueConstraint("account_id", "fingerprint", name="uq_staged_fingerprint"),
    )
    op.create_index("ix_staged_rows_status", "staged_rows", ["status"])
    op.create_index("ix_staged_rows_batch", "staged_rows", ["batch_id"])
    op.create_table(
        "category_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("keyword", sa.String(length=200), nullable=False),
        sa.Column("category_id", sa.Integer(), sa.ForeignKey("categories.id")),
        sa.Column("property_id", sa.Integer(), sa.ForeignKey("accounts.id")),
        sa.Column("ignore", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("notes", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("keyword", name="uq_category_rule_keyword"),
    )


def downgrade() -> None:
    op.drop_table("category_rules")
    op.drop_table("staged_rows")
    op.drop_table("import_batches")
