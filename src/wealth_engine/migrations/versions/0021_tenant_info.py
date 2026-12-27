"""leases.tenant_info: contacts and details of the people living in the house

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("leases") as batch:
        batch.add_column(sa.Column("tenant_info", sa.Text()))


def downgrade() -> None:
    with op.batch_alter_table("leases") as batch:
        batch.drop_column("tenant_info")
