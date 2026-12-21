"""categories: a role the app finds them by, so they can be renamed safely

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-21
"""

import unicodedata
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Same names as services/categories.py had them on this date (copied: migrations stay fixed).
GROUPS = {
    "imobiliario": "real_estate",
    "rendimento": "income",
    "rendimentos": "income",
    "herancas": "inheritance",
    "herencas": "inheritance",
}
SUBS = {
    "prestacao": "installment",
    "juros credito": "loan_interest",
    "manutencao": "improvement",
    "ordenado andre": "salary",
    "ordenado natalina": "salary",
}


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower().strip()


def upgrade() -> None:
    with op.batch_alter_table("categories") as batch:
        batch.add_column(sa.Column("role", sa.String(30)))
    conn = op.get_bind()
    for cid, name, parent_id in conn.execute(sa.text("SELECT id, name, parent_id FROM categories")):
        role = (GROUPS if parent_id is None else SUBS).get(_plain(name))
        if role:
            conn.execute(
                sa.text("UPDATE categories SET role = :r WHERE id = :i"), {"r": role, "i": cid}
            )


def downgrade() -> None:
    with op.batch_alter_table("categories") as batch:
        batch.drop_column("role")
