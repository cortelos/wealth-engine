"""asset report: account number and holder on accounts; report folder, daily on/off and
"what to do" text in app settings

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("accounts") as batch:
        batch.add_column(sa.Column("account_number", sa.String(80)))
        batch.add_column(sa.Column("holder", sa.String(100)))
    with op.batch_alter_table("app_settings") as batch:
        batch.add_column(sa.Column("report_dir", sa.String(300)))
        batch.add_column(
            sa.Column("report_auto", sa.Boolean(), nullable=False, server_default=sa.true())
        )
        batch.add_column(sa.Column("report_notes", sa.Text()))


def downgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.drop_column("report_notes")
        batch.drop_column("report_auto")
        batch.drop_column("report_dir")
    with op.batch_alter_table("accounts") as batch:
        batch.drop_column("holder")
        batch.drop_column("account_number")
