"""cars: car, odometer, values, battery range, costs outside the bank, transactions.car_id;
categories Transportes › Compra de carro (not an expense), Inspecao and Pneus; energy role

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-26
"""

import unicodedata
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower().strip()


def upgrade() -> None:
    op.create_table(
        "cars",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("keywords", sa.String(200)),
        sa.Column("bought_on", sa.Date),
        sa.Column("purchase_price", sa.Integer, nullable=False, server_default="0"),
        sa.Column("purchase_tx_id", sa.Integer),
        sa.Column("sold_on", sa.Date),
        sa.Column("electric", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("notes", sa.Text),
    )
    for table, extra in (
        ("car_odometer", [sa.Column("km", sa.Integer, nullable=False)]),
        ("car_values", [sa.Column("value", sa.Integer, nullable=False)]),
        ("car_range", [sa.Column("km", sa.Float, nullable=False)]),
        (
            "car_costs",
            [
                sa.Column("amount", sa.Integer, nullable=False),
                sa.Column("category_id", sa.Integer, sa.ForeignKey("categories.id")),
                sa.Column("notes", sa.Text),
            ],
        ),
    ):
        op.create_table(
            table,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column(
                "car_id", sa.Integer, sa.ForeignKey("cars.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("date", sa.Date, nullable=False),
            *extra,
        )
    with op.batch_alter_table("transactions") as batch:
        batch.add_column(sa.Column("car_id", sa.Integer))
        batch.create_foreign_key(
            "fk_transactions_car_id", "cars", ["car_id"], ["id"], ondelete="SET NULL"
        )
        batch.create_index("ix_transactions_car_id", ["car_id"])

    conn = op.get_bind()
    groups = conn.execute(sa.text("SELECT id, name FROM categories WHERE parent_id IS NULL")).all()
    transport = next((gid for gid, name in groups if _plain(name) == "transportes"), None)
    if transport is None:
        return
    subs = {
        _plain(name): cid
        for cid, name in conn.execute(
            sa.text("SELECT id, name FROM categories WHERE parent_id = :p"), {"p": transport}
        )
    }
    for name, role in (("Compra de carro", "investment"), ("Inspecao", None), ("Pneus", None)):
        if _plain(name) not in subs:
            conn.execute(
                sa.text("INSERT INTO categories (name, parent_id, role) VALUES (:n, :p, :r)"),
                {"n": name, "p": transport, "r": role},
            )
    for name in ("combustivel", "eletricidade"):  # fuel and charging: the car's energy
        if name in subs:
            conn.execute(
                sa.text("UPDATE categories SET role = 'car_energy' WHERE id = :i"),
                {"i": subs[name]},
            )


def downgrade() -> None:
    with op.batch_alter_table("transactions") as batch:
        batch.drop_index("ix_transactions_car_id")
        batch.drop_constraint("fk_transactions_car_id", type_="foreignkey")
        batch.drop_column("car_id")
    for table in ("car_costs", "car_range", "car_values", "car_odometer", "cars"):
        op.drop_table(table)
    op.execute("UPDATE categories SET role = NULL WHERE role = 'car_energy'")
