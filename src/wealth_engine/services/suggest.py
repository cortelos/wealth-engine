"""Suggest a category and house for a bank line, from your rules and your history."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from wealth_engine.models import CategoryRule, StagedRow, Transaction
from wealth_engine.services.properties import load_rules, match_property, normalise

_NOISE = [
    r"\bcompra( mbway)?( cartao)?\b",
    r"\bcartao\b",
    r"\*+\s*\d*\*?",  # masked card numbers like **** 437*
    r"\btrf imediata sepa\+?",
    r"\b(app|online|mb way|mbway)\b",
    r"\bpag(amento)? serv\b",
    r"\bcobranca sdd\b",
    r"\bordem permanente sepa\+?",
    r"\badc\b",
    r"\bch n\S*\s+\d+\b",  # installment number (Nº / N°), changes every month
    r"\b\d{1,2}[/.-]\d{1,2}([/.-]\d{2,4})?\b",  # dates
    r"\b\d+[.,]\d{2} eur\b",  # "6,00 EUR"
    r"\b\d{4}-\d{3}\b",  # postcodes
    r"\b\d{4,}\b",  # references, ids, long numbers
    r"[^a-z0-9 ]",
]


def merchant_key(description: str | None) -> str:
    """Reduce a bank description to a stable merchant key.

    "COMPRA CARTAO **** 437* ALDI CALDAS 12/11" -> "aldi caldas"
    """
    text = normalise(description)
    for pattern in _NOISE:
        text = re.sub(pattern, " ", text)
    return " ".join(text.split())


_MANDATE = re.compile(r"\badc\s+(\w*\d\w*)")
_LOAN = re.compile(r"\bprocesso\s+(\d+)")  # mortgage contract number


def contract_key(description: str | None) -> str:
    """Merchant key plus the direct-debit mandate or loan contract number, when there is one.

    One insurer can collect several policies ("REALVSEGUROS ADC 07097815001" and
    "... ADC 07097821001"); the mandate number tells them apart. Likewise each mortgage's
    installment ("PAGAMENTO PRESTACAO CH Nº 57 PROCESSO 0233001686") keeps its contract number.
    """
    key = merchant_key(description)
    plain = normalise(description)
    match = _MANDATE.search(plain) or _LOAN.search(plain)
    if key and match:
        return f"{key} {match.group(1)}"
    return key


@dataclass
class Suggestion:
    category_id: int | None = None
    property_id: int | None = None
    notes: str | None = None
    ignore: bool = False
    source: str | None = None  # "rule", "history", "history (mixed)"


class Suggester:
    """Built once per import; holds your rules and a merchant → category index."""

    def __init__(self, session: Session):
        self.rules = [
            (merchant_key(r.keyword) or normalise(r.keyword), r)
            for r in session.scalars(select(CategoryRule))
        ]
        self.rules.sort(key=lambda item: -len(item[0]))  # most specific first
        self.house_rules = load_rules(session)
        self.contracts = _contract_words(session)
        self.history: dict[str, Counter] = defaultdict(Counter)
        rows = session.execute(
            select(Transaction.description, Transaction.category_id, Transaction.property_id).where(
                Transaction.description.is_not(None), Transaction.category_id.is_not(None)
            )
        )
        for description, category_id, property_id in rows:
            key = merchant_key(description)
            if key:
                self.history[key][(category_id, property_id)] += 1
                specific = contract_key(description)
                if specific != key:
                    self.history[specific][(category_id, property_id)] += 1

    def suggest(self, description: str) -> Suggestion:
        key = merchant_key(description)
        plain = normalise(description)
        result = Suggestion()
        for rule_key, rule in self.rules:
            if rule_key and all(word in plain for word in rule_key.split()):
                result = Suggestion(
                    category_id=rule.category_id,
                    property_id=rule.property_id,
                    notes=rule.notes,
                    ignore=rule.ignore,
                    source="rule",
                )
                break
        else:
            for words, category_id, property_id in self.contracts:
                if all(w in plain for w in words):
                    result = Suggestion(
                        category_id=category_id, property_id=property_id, source="contract"
                    )
                    return result  # the contract's house wins over house words too
            counts = self.history.get(contract_key(description)) or self.history.get(key)
            if counts:
                (category_id, property_id), n = counts.most_common(1)[0]
                share = n / sum(counts.values())
                result = Suggestion(
                    category_id=category_id,
                    property_id=property_id,
                    source="history" if share >= 0.75 else "history (mixed)",
                )
        # your house matching words win over history (e.g. two loans with similar text)
        house = match_property(self.house_rules, description)
        if house:
            result.property_id = house
        return result


def _contract_words(session: Session) -> list[tuple[list[str], int | None, int]]:
    """(payer words, rent category, house) of each rent contract that has payer words."""
    from wealth_engine.models import Lease
    from wealth_engine.services import categories as cats

    rent_ids = [cid for cid, r in cats.roles(session).items() if r == cats.RENT]
    out = []
    for lease in session.scalars(select(Lease).where(Lease.payer_words.is_not(None))):
        words = normalise(lease.payer_words).split()
        if not words:
            continue
        category_id = session.scalar(
            select(Transaction.category_id)
            .where(
                Transaction.property_id == lease.property_id,
                Transaction.category_id.in_(rent_ids),
            )
            .order_by(Transaction.date.desc())
            .limit(1)
        ) or (rent_ids[0] if rent_ids else None)
        out.append((words, category_id, lease.property_id))
    out.sort(key=lambda item: -len(" ".join(item[0])))
    return out


def refresh_suggestions(session: Session, rows: list[StagedRow]) -> None:
    """Re-run suggestions on pending rows that you haven't edited by hand."""
    suggester = Suggester(session)
    for row in rows:
        if row.status != "pending" or row.suggestion == "manual":
            continue
        s = suggester.suggest(row.description)
        if s.source is None and row.category_id:
            continue  # nothing new to say; keep what is there
        row.category_id = s.category_id
        row.property_id = s.property_id
        row.suggestion = s.source
        if s.ignore:
            row.status = "ignored"
            row.suggestion = "rule (ignore)"
