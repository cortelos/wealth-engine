"""solar panels: system, grid tariffs and monthly readings

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "solar_systems",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("start", sa.Date, nullable=False),
        sa.Column("investment", sa.Integer, nullable=False, server_default="0"),
        sa.Column("notes", sa.Text),
    )
    op.create_table(
        "solar_tariffs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "system_id",
            sa.Integer,
            sa.ForeignKey("solar_systems.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("valid_from", sa.Date, nullable=False),
        sa.Column("offpeak", sa.Float, nullable=False),
        sa.Column("peak", sa.Float, nullable=False),
        sa.Column("vat_pct", sa.Float, nullable=False, server_default="23"),
        sa.Column("summer_offpeak", sa.Float, nullable=False),
        sa.Column("winter_offpeak", sa.Float, nullable=False),
        sa.Column("sale_price", sa.Float, nullable=False),
        sa.UniqueConstraint("system_id", "valid_from", name="uq_solar_tariff_from"),
    )
    op.create_table(
        "solar_readings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "system_id",
            sa.Integer,
            sa.ForeignKey("solar_systems.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("month", sa.String(7), nullable=False),
        sa.Column("used_kwh", sa.Float, nullable=False, server_default="0"),
        sa.Column("sold_kwh", sa.Float, nullable=False, server_default="0"),
        sa.Column("used_price", sa.Float),
        sa.Column("sale_price", sa.Float),
        sa.UniqueConstraint("system_id", "month", name="uq_solar_reading_month"),
    )


def downgrade() -> None:
    op.drop_table("solar_readings")
    op.drop_table("solar_tariffs")
    op.drop_table("solar_systems")
