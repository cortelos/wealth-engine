"""app settings: Home and Spending charts start from a month

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.add_column(sa.Column("charts_from", sa.String(7)))
        batch.add_column(sa.Column("spending_from", sa.String(7)))
    # older data is incomplete: start the charts in Jan 2023 (André, 21 Dec 2026)
    op.execute("UPDATE app_settings SET charts_from = '2023-01', spending_from = '2023-01'")


def downgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.drop_column("spending_from")
        batch.drop_column("charts_from")
