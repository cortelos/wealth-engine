"""app settings: Portfolio value chart starts from a month

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.add_column(sa.Column("portfolio_from", sa.String(7)))
    op.execute("UPDATE app_settings SET portfolio_from = '2023-01'")


def downgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.drop_column("portfolio_from")
