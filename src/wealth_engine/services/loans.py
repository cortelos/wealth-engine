"""Mortgage installments split into interest (an expense) and capital (paid into the loan).

The bank line keeps its date, text and import reference; its amount becomes the interest
and its category "Juros crédito". The capital is a transfer pair: a line on the bank account
and a matching + line on the loan, both with transfer id "loan-<bank line id>", so every page
that leaves transfers out leaves the capital out too.

The capital of a month is how much the loan went down: the loan's value entered in the month
of the installment minus the value entered before it. A month is split as soon as both the
installment and that value exist, in whatever order they arrive; changing the value later
recalculates it. Running the split again never adds lines twice.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.models import (
    Account,
    AccountType,
    AppSettings,
    Category,
    PropertyDetails,
    Transaction,
)
from wealth_engine.services import categories as cats
from wealth_engine.services.categories import role_of

PREFIX = "loan-"
INTEREST = cats.INTEREST_NAME
CAPITAL_NOTE = "Capital"

NEW, UPDATE, DONE, WAITING, ODD = "new", "update", "done", "waiting", "odd"


@dataclass
class Payment:
    tx: Transaction  # the bank line
    loan: Account
    total: int  # the whole installment, positive cents
    capital: int | None  # positive cents; None while the loan has no value for that month
    state: str  # new | update | done | waiting | odd
    bank_capital: Transaction | None = None
    loan_capital: Transaction | None = None

    @property
    def interest(self) -> int | None:
        return None if self.capital is None else self.total - self.capital

    @property
    def split(self) -> bool:
        return self.bank_capital is not None


def enabled(session: Session) -> bool:
    row = session.scalar(select(AppSettings).limit(1))
    return bool(row and row.loan_split)


def switch_on(session: Session) -> None:
    row = session.scalar(select(AppSettings).limit(1))
    if row is None:
        row = AppSettings()
        session.add(row)
    row.loan_split = True


def _ym(day: date) -> tuple[int, int]:
    return day.year, day.month


def capital_for(snaps: list[tuple[date, int]], day: date) -> int | None:
    """How much the loan went down in the month of ``day`` (positive cents), from its values.

    ``snaps`` are (date, value) oldest first, values negative (money owed). The month's value is
    the last one entered in that month; it is compared with the last value of an earlier month.
    """
    month = [v for d, v in snaps if _ym(d) == _ym(day)]
    before = [v for d, v in snaps if _ym(d) < _ym(day)]
    if not month or not before:
        return None
    return month[-1] - before[-1]


def payments(session: Session, loan_id: int | None = None) -> list[Payment]:
    """Every mortgage installment found on the bank accounts, with its split."""
    loans = {
        a.id: a
        for a in session.scalars(
            select(Account)
            .where(Account.type == AccountType.LOAN)
            .options(selectinload(Account.snapshots))
        )
    }
    if not loans:
        return []
    categories = {c.id: c for c in session.scalars(select(Category))}
    wanted = {
        cid
        for cid, c in categories.items()
        if role_of(c) in (cats.INSTALLMENT, cats.LOAN_INTEREST) and c.parent_id is not None
    }
    if not wanted:
        return []
    by_property = {
        d.account_id: d.mortgage_account_id
        for d in session.scalars(select(PropertyDetails))
        if d.mortgage_account_id in loans
    }
    capital_lines: dict[str, list[Transaction]] = defaultdict(list)
    for t in session.scalars(select(Transaction).where(Transaction.transfer_id.like(PREFIX + "%"))):
        capital_lines[t.transfer_id].append(t)
    lines = session.scalars(
        select(Transaction)
        .where(
            Transaction.category_id.in_(wanted),
            Transaction.transfer_id.is_(None),
            Transaction.account_id.not_in(list(loans)),
        )
        .order_by(Transaction.date, Transaction.id)
    ).all()

    def by_text_or_house(tx: Transaction) -> int | None:
        text = (tx.description or "").replace(" ", "")
        for loan in loans.values():
            if loan.loan_ref and loan.loan_ref.replace(" ", "") in text:
                return loan.id
        return by_property.get(tx.property_id)

    found = {tx.id: by_text_or_house(tx) for tx in lines}
    # lines with no text or house (old history): the one loan the rest of their group points to
    group = {tx.id: categories[tx.category_id].parent_id for tx in lines}
    per_group: dict[int, set[int]] = defaultdict(set)
    for tx in lines:
        if found[tx.id]:
            per_group[group[tx.id]].add(found[tx.id])
    snaps = {lid: sorted((s.date, s.value) for s in a.snapshots) for lid, a in loans.items()}

    out = []
    for tx in lines:
        owners = per_group[group[tx.id]]
        lid = found[tx.id] or (next(iter(owners)) if len(owners) == 1 else None)
        pair = capital_lines.get(f"{PREFIX}{tx.id}", [])
        bank = next((t for t in pair if t.account_id == tx.account_id), None)
        if lid is None:
            continue  # not a mortgage installment we can place
        if loan_id is not None and lid != loan_id:
            continue
        loan_side = next((t for t in pair if t.account_id == lid), None)
        total = -(tx.amount + (bank.amount if bank else 0))
        capital = capital_for(snaps[lid], tx.date)
        if total <= 0:
            continue
        if capital is None:
            state = WAITING
        elif capital <= 0 or capital >= total:
            state = ODD  # the values don't fit this installment: left as it is
        elif bank is None:
            state = NEW
        elif -bank.amount != capital or loan_side is None or loan_side.amount != capital:
            state = UPDATE
        else:
            state = DONE
        out.append(Payment(tx, loans[lid], total, capital, state, bank, loan_side))
    return out


def _interest_category(session: Session, category: Category) -> Category:
    """The interest category next to the installment's (same parent), made if missing."""
    if role_of(category) == cats.LOAN_INTEREST:
        return category
    found = next(
        (
            c
            for c in session.scalars(
                select(Category).where(Category.parent_id == category.parent_id)
            )
            if role_of(c) == cats.LOAN_INTEREST
        ),
        None,
    )
    if found is None:
        found = Category(name=INTEREST, parent_id=category.parent_id, role=cats.LOAN_INTEREST)
        session.add(found)
        session.flush()
    return found


def apply(session: Session, todo: list[Payment]) -> int:
    """Write the split of each NEW or UPDATE payment. Returns how many were written."""
    count = 0
    for p in todo:
        if p.state not in (NEW, UPDATE) or p.capital is None:
            continue
        tx, tid = p.tx, f"{PREFIX}{p.tx.id}"
        tx.category_id = _interest_category(session, tx.category).id
        tx.amount = -(p.total - p.capital)
        bank = p.bank_capital or Transaction(
            account_id=tx.account_id, transfer_id=tid, source="loan", notes=CAPITAL_NOTE
        )
        bank.date, bank.amount = tx.date, -p.capital
        bank.description, bank.property_id = tx.description, tx.property_id
        loan = p.loan_capital or Transaction(
            account_id=p.loan.id, transfer_id=tid, source="loan", notes=CAPITAL_NOTE
        )
        loan.date, loan.amount = tx.date, p.capital
        loan.description = tx.description
        session.add_all([bank, loan])
        count += 1
    session.flush()
    return count


def refresh(session: Session) -> int:
    """Split whatever can be split now. Does nothing until the split is switched on."""
    if not enabled(session):
        return 0
    return apply(session, payments(session))
