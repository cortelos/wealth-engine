"""staged rows: the other account when the line is a transfer between your accounts

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("staged_rows") as batch:
        batch.add_column(
            sa.Column(
                "transfer_account_id",
                sa.Integer(),
                sa.ForeignKey(
                    "accounts.id", name="fk_staged_transfer_account", ondelete="SET NULL"
                ),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("staged_rows") as batch:
        batch.drop_column("transfer_account_id")
