"""rent contracts (leases), their rent changes, marked months and payment links

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-21
"""

import unicodedata
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower().strip()


def upgrade() -> None:
    op.create_table(
        "leases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "property_id",
            sa.Integer(),
            sa.ForeignKey("accounts.id", name="fk_lease_property", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tenant", sa.String(120), nullable=False),
        sa.Column("start", sa.Date(), nullable=False),
        sa.Column("end", sa.Date()),
        sa.Column("first_payment", sa.Date()),
        sa.Column("due_day", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("grace_days", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("paid_ahead", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("payer_words", sa.String(200)),
        sa.Column("deposit_amount", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deposit_kept", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deposit_note", sa.Text()),
        sa.Column("notes", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_table(
        "lease_rents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "lease_id",
            sa.Integer(),
            sa.ForeignKey("leases.id", name="fk_lease_rent_lease", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("from_month", sa.String(7), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
    )
    op.create_table(
        "lease_months",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "lease_id",
            sa.Integer(),
            sa.ForeignKey("leases.id", name="fk_lease_month_lease", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("month", sa.String(7), nullable=False),
        sa.Column("not_owed", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("note", sa.Text()),
    )
    op.create_table(
        "lease_payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "lease_id",
            sa.Integer(),
            sa.ForeignKey("leases.id", name="fk_lease_payment_lease", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "transaction_id",
            sa.Integer(),
            sa.ForeignKey("transactions.id", name="fk_lease_payment_tx", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("slot", sa.String(20), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("manual", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    # the rent sub-category gets its role, so the matching finds it whatever its name
    conn = op.get_bind()
    for cid, name, parent_id, role in conn.execute(
        sa.text("SELECT id, name, parent_id, role FROM categories")
    ):
        if parent_id is not None and role is None and _plain(name) in ("renda", "rendas"):
            conn.execute(sa.text("UPDATE categories SET role = 'rent' WHERE id = :i"), {"i": cid})


def downgrade() -> None:
    op.drop_table("lease_payments")
    op.drop_table("lease_months")
    op.drop_table("lease_rents")
    op.drop_table("leases")
