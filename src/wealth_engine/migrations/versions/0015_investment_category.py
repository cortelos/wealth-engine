"""categories: Investimento (money invested in a house: its cost, never an expense)

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-26
"""

import unicodedata
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower().strip()


def upgrade() -> None:
    """Adds Investimento under the real estate group and under Casa, where they exist."""
    conn = op.get_bind()
    groups = conn.execute(
        sa.text("SELECT id, name, role FROM categories WHERE parent_id IS NULL")
    ).all()
    parents = [gid for gid, name, role in groups if role == "real_estate" or _plain(name) == "casa"]
    for gid in parents:
        found = conn.execute(
            sa.text("SELECT id FROM categories WHERE parent_id = :p AND name = 'Investimento'"),
            {"p": gid},
        ).first()
        if found:
            conn.execute(
                sa.text("UPDATE categories SET role = 'investment' WHERE id = :i"), {"i": found[0]}
            )
        else:
            conn.execute(
                sa.text(
                    "INSERT INTO categories (name, parent_id, role) "
                    "VALUES ('Investimento', :p, 'investment')"
                ),
                {"p": gid},
            )


def downgrade() -> None:
    op.execute("UPDATE categories SET role = NULL WHERE role = 'investment'")
