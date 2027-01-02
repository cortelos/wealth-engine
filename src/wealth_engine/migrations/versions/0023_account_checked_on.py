"""accounts.checked_on: the day you last checked the account against the bank (for "Due for update")

Revision ID: 0023
Revises: 0022
Create Date: 2027-01-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("accounts") as batch:
        batch.add_column(sa.Column("checked_on", sa.Date()))


def downgrade() -> None:
    with op.batch_alter_table("accounts") as batch:
        batch.drop_column("checked_on")
