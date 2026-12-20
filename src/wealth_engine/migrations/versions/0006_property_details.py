"""property details: purchase, sale and linked mortgage

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "property_details",
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("purchase_date", sa.Date()),
        sa.Column("purchase_price", sa.Integer()),
        sa.Column("purchase_costs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "mortgage_account_id",
            sa.Integer(),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
        ),
        sa.Column("sold_on", sa.Date()),
        sa.Column("sale_price", sa.Integer()),
        sa.Column("sale_costs", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_table("property_details")
