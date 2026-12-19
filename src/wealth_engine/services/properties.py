"""Tag transactions with the property they belong to, using keyword rules."""

import unicodedata

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from wealth_engine.models import PropertyRule, Transaction


def normalise(text: str | None) -> str:
    """Lower-case and strip accents, so "Alfeizerão" matches "ALFEIZERAO"."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def load_rules(session: Session) -> list[tuple[str, int]]:
    rules = [(normalise(r.keyword), r.property_id) for r in session.scalars(select(PropertyRule))]
    # longest keywords first, so "Henriques Sales Garagem" beats "Henriques Sales"
    return sorted((r for r in rules if r[0]), key=lambda r: -len(r[0]))


def match_property(rules: list[tuple[str, int]], *texts: str | None) -> int | None:
    haystack = " ".join(normalise(t) for t in texts)
    for keyword, property_id in rules:
        if keyword in haystack:
            return property_id
    return None


def apply_rules(session: Session, only_untagged: bool = True) -> int:
    """Tag existing transactions. Returns how many were tagged."""
    rules = load_rules(session)
    query = select(Transaction.id, Transaction.notes, Transaction.description)
    if only_untagged:
        query = query.where(Transaction.property_id.is_(None))
    tagged = 0
    for tx_id, notes, description in session.execute(query).all():
        property_id = match_property(rules, notes, description)
        if property_id:
            session.execute(
                update(Transaction).where(Transaction.id == tx_id).values(property_id=property_id)
            )
            tagged += 1
    session.commit()
    return tagged
