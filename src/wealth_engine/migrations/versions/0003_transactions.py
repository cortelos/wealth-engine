"""categories, transactions and property rules

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "categories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("parent_id", sa.Integer(), sa.ForeignKey("categories.id")),
        sa.UniqueConstraint("parent_id", "name", name="uq_category_parent_name"),
    )
    op.create_table(
        "transactions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("category_id", sa.Integer(), sa.ForeignKey("categories.id")),
        sa.Column("property_id", sa.Integer(), sa.ForeignKey("accounts.id")),
        sa.Column("description", sa.String(length=300)),
        sa.Column("notes", sa.Text()),
        sa.Column("transfer_id", sa.String(length=36)),
        sa.Column("source", sa.String(length=20), nullable=False, server_default="manual"),
        sa.Column("import_ref", sa.String(length=64)),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("account_id", "import_ref", name="uq_tx_import_ref"),
    )
    op.create_index("ix_transactions_date", "transactions", ["date"])
    op.create_index("ix_transactions_account_date", "transactions", ["account_id", "date"])
    op.create_index("ix_transactions_transfer_id", "transactions", ["transfer_id"])
    op.create_index("ix_transactions_property_id", "transactions", ["property_id"])

    op.create_table(
        "property_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "property_id",
            sa.Integer(),
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("keyword", sa.String(length=100), nullable=False),
        sa.UniqueConstraint("property_id", "keyword", name="uq_property_keyword"),
    )


def downgrade() -> None:
    op.drop_table("property_rules")
    op.drop_table("transactions")
    op.drop_table("categories")
