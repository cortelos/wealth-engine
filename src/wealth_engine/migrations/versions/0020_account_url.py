"""accounts.url: the bank's or broker's website for that account

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("accounts") as batch:
        batch.add_column(sa.Column("url", sa.String(300)))


def downgrade() -> None:
    with op.batch_alter_table("accounts") as batch:
        batch.drop_column("url")
