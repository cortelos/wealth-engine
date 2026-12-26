"""staged rows: the car a line belongs to, set at import review

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("staged_rows") as batch:
        batch.add_column(
            sa.Column(
                "car_id",
                sa.Integer(),
                sa.ForeignKey("cars.id", name="fk_staged_car", ondelete="SET NULL"),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("staged_rows") as batch:
        batch.drop_column("car_id")
