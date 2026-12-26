"""Categories: the roles the app finds some of them by, and creating, renaming, moving,
merging and deleting them.

Some features need a particular category (the mortgage split needs "Prestação", Portfolio
needs "Manutenção"...). They find it by its role, not by its name, so you can rename it.
A category made before roles existed, or made by name while editing a line, still gets its
role from its name (role_by_name) until it is saved with one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from wealth_engine.i18n import L_
from wealth_engine.models import Category, CategoryRule, RowStatus, StagedRow, Transaction
from wealth_engine.services.properties import normalise

INSTALLMENT = "installment"  # mortgage installment (Prestação)
LOAN_INTEREST = "loan_interest"  # mortgage interest (Juros crédito), made by the split
IMPROVEMENT = "improvement"  # money put into a house (Manutenção)
CAR_ENERGY = "car_energy"  # fuel or charging: a car's running cost, shown apart on Cars
INVESTMENT = "investment"  # money invested in a house (Investimento): its cost, never an expense
SALARY = "salary"  # its own slice in the Spending income pie
REAL_ESTATE = "real_estate"  # group: one "Real estate" slice on Home and Spending
INCOME = "income"  # group: income, kept out of the expenses pie
INHERITANCE = "inheritance"  # group: own slice in the income pie, out of the expenses pie
RENT = "rent"  # rent received (Renda): matched to contract months on the Rents page
DEPOSIT = "deposit"  # tenants' deposits (Caução): held money, not income

GROUP_NAMES = {
    "imobiliario": REAL_ESTATE,
    "rendimento": INCOME,
    "rendimentos": INCOME,
    "herancas": INHERITANCE,
    "herencas": INHERITANCE,
}
SUB_NAMES = {
    "prestacao": INSTALLMENT,
    "juros credito": LOAN_INTEREST,
    "manutencao": IMPROVEMENT,
    "investimento": INVESTMENT,
    "compra de carro": INVESTMENT,
    "combustivel": CAR_ENERGY,
    "eletricidade": CAR_ENERGY,
    "ordenado andre": SALARY,
    "ordenado natalina": SALARY,
    "renda": RENT,
    "rendas": RENT,
    "caucao": DEPOSIT,
}
USED_BY = {
    INSTALLMENT: L_("mortgage split, Portfolio"),
    LOAN_INTEREST: L_("mortgage split, Portfolio net rent"),
    IMPROVEMENT: L_("Portfolio (money put into a house)"),
    INVESTMENT: L_("not an expense (house investment, car purchase)"),
    CAR_ENERGY: L_("Cars (energy: fuel or charging)"),
    SALARY: L_("Spending income chart"),
    REAL_ESTATE: L_("Real estate slice on Home and Spending"),
    INCOME: L_("income on Home and Spending"),
    INHERITANCE: L_("Spending income chart"),
    RENT: L_("Rents (contract payments)"),
    DEPOSIT: L_("Rents (deposits)"),
}
INTEREST_NAME = "Juros crédito"
DEPOSIT_NAME = "Caução"


class CategoryError(ValueError):
    """A change that can't be made; the message is shown to you."""


def role_by_name(name: str | None, is_group: bool) -> str | None:
    return (GROUP_NAMES if is_group else SUB_NAMES).get(normalise(name).strip())


def role_of(cat: Category | None) -> str | None:
    if cat is None:
        return None
    return cat.role or role_by_name(cat.name, cat.parent_id is None)


def roles(session: Session) -> dict[int, str]:
    """Category id -> role, for every category that has one."""
    out = {}
    for c in session.scalars(select(Category)):
        r = role_of(c)
        if r:
            out[c.id] = r
    return out


def with_role(session: Session, role: str) -> set[int]:
    return {cid for cid, r in roles(session).items() if r == role}


def not_investment():
    """SQL condition: the line isn't an investment in a house. Investments turn cash into part
    of an asset, so they are left out of income, expenses and Spending, like transfers."""
    return or_(
        Transaction.category_id.is_(None),
        Transaction.category_id.not_in(select(Category.id).where(Category.role == INVESTMENT)),
    )


def locked(session: Session, cat: Category) -> bool:
    """The app needs at least one category for each role: that last one can't be deleted."""
    role = role_of(cat)
    return role is not None and not (with_role(session, role) - {cat.id})


# ---- the Categories page ------------------------------------------------------------


@dataclass
class Row:
    category: Category
    role: str | None
    count: int = 0
    latest: date | None = None
    rules: int = 0
    pending: int = 0  # rows waiting in an import
    children: list[Row] = field(default_factory=list)

    @property
    def used(self) -> bool:
        return bool(self.count or self.rules or self.pending)

    @property
    def total(self) -> int:
        return self.count + sum(c.count for c in self.children)

    @property
    def last(self) -> date | None:
        days = [d for d in [self.latest, *(c.latest for c in self.children)] if d]
        return max(days) if days else None

    @property
    def protected(self) -> bool:
        return self.role is not None or any(c.role for c in self.children)


def overview(session: Session) -> tuple[list[Row], int, date | None]:
    """Groups with their sub-categories (by name), plus uncategorised count and latest date."""
    tx = {
        cid: (n, last)
        for cid, n, last in session.execute(
            select(Transaction.category_id, func.count(), func.max(Transaction.date)).group_by(
                Transaction.category_id
            )
        )
    }
    rules = dict(
        session.execute(
            select(CategoryRule.category_id, func.count()).group_by(CategoryRule.category_id)
        ).all()
    )
    pending = dict(
        session.execute(
            select(StagedRow.category_id, func.count())
            .where(StagedRow.status == RowStatus.PENDING)
            .group_by(StagedRow.category_id)
        ).all()
    )

    def row(c: Category) -> Row:
        n, last = tx.get(c.id, (0, None))
        return Row(c, role_of(c), n, last, rules.get(c.id, 0), pending.get(c.id, 0))

    cats = session.scalars(select(Category)).all()
    groups = sorted((c for c in cats if c.parent_id is None), key=lambda c: normalise(c.name))
    out = []
    for g in groups:
        r = row(g)
        r.children = [
            row(c)
            for c in sorted(
                (c for c in cats if c.parent_id == g.id), key=lambda c: normalise(c.name)
            )
        ]
        out.append(r)
    none_n, none_last = tx.get(None, (0, None))
    return out, none_n, none_last


# ---- changes ---------------------------------------------------------------------------


def _clean(name: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise CategoryError(L_("Give it a name."))
    if len(name) > 100:
        raise CategoryError(L_("That name is too long."))
    return name


def _sibling(session: Session, parent_id: int | None, name: str, not_id: int | None = None):
    """A category with the same name (ignoring case and accents) in the same place."""
    where = Category.parent_id.is_(None) if parent_id is None else Category.parent_id == parent_id
    for c in session.scalars(select(Category).where(where)):
        if c.id != not_id and normalise(c.name).strip() == normalise(name).strip():
            return c
    return None


def create(session: Session, name: str, parent_id: int | None) -> Category:
    name = _clean(name)
    if parent_id is not None:
        parent = session.get(Category, parent_id)
        if parent is None or parent.parent_id is not None:
            raise CategoryError(L_("Pick a main category."))
    if _sibling(session, parent_id, name):
        raise CategoryError(L_("There is already a category with that name there."))
    cat = Category(name=name, parent_id=parent_id, role=role_by_name(name, parent_id is None))
    session.add(cat)
    session.flush()
    return cat


def rename(session: Session, cat: Category, name: str) -> None:
    name = _clean(name)
    if _sibling(session, cat.parent_id, name, not_id=cat.id):
        raise CategoryError(L_("There is already a category with that name there."))
    cat.role = role_of(cat)  # keep what it's used for, whatever the new name
    cat.name = name


def clash_on_move(session: Session, cat: Category, parent_id: int) -> Category | None:
    """The sub-category in the target group with the same name, if any (then it's a merge)."""
    return _sibling(session, parent_id, cat.name, not_id=cat.id)


def move(session: Session, cat: Category, parent_id: int) -> None:
    """Move a sub-category to another group, with its transactions."""
    parent = session.get(Category, parent_id)
    if cat.parent_id is None:
        raise CategoryError(L_("Only sub-categories can be moved."))
    if parent is None or parent.parent_id is not None:
        raise CategoryError(L_("Pick a main category."))
    if clash_on_move(session, cat, parent_id):
        raise CategoryError(L_("There is already a category with that name there."))
    cat.role = role_of(cat)
    cat.parent_id = parent_id


@dataclass
class Impact:
    transactions: int
    rules: int
    pending: int
    children: int


def impact(session: Session, cat: Category) -> Impact:
    ids = [cat.id] + [c.id for c in cat.children]

    def count(stmt) -> int:
        return session.scalar(stmt) or 0

    return Impact(
        transactions=count(
            select(func.count()).select_from(Transaction).where(Transaction.category_id.in_(ids))
        ),
        rules=count(
            select(func.count()).select_from(CategoryRule).where(CategoryRule.category_id.in_(ids))
        ),
        pending=count(
            select(func.count())
            .select_from(StagedRow)
            .where(StagedRow.category_id.in_(ids), StagedRow.status == RowStatus.PENDING)
        ),
        children=len(cat.children),
    )


def _repoint(session: Session, old_id: int, new_id: int | None) -> None:
    """Every line, rule and import row on old_id goes to new_id (None = no category)."""
    session.execute(
        update(Transaction).where(Transaction.category_id == old_id).values(category_id=new_id)
    )
    session.execute(
        update(StagedRow).where(StagedRow.category_id == old_id).values(category_id=new_id)
    )
    for rule in session.scalars(select(CategoryRule).where(CategoryRule.category_id == old_id)):
        if new_id is None and not rule.ignore and rule.property_id is None:
            session.delete(rule)  # a rule that would set nothing at all
        else:
            rule.category_id = new_id


def _merge_into(session: Session, cat: Category, target: Category) -> None:
    """Move everything of a sub-category into target, then drop it. Its role goes along."""
    if role_of(cat) and not role_of(target):
        target.role = role_of(cat)
    elif role_of(target):
        target.role = role_of(target)
    _repoint(session, cat.id, target.id)
    session.delete(cat)


def delete(session: Session, cat: Category, target_id: int | None) -> None:
    """Delete a category, moving what used it to target_id (None = no category).

    A sub-category's target is another sub-category. A group's target is another group: its
    sub-categories move there (merged with a same-named one) and lines on the group itself
    go to the target group. Categories the app relies on can't be deleted.
    """
    if locked(session, cat):
        raise CategoryError(L_("The app relies on this category, so it can't be deleted."))
    target = session.get(Category, target_id) if target_id is not None else None
    if target_id is not None and (target is None or target.id == cat.id):
        raise CategoryError(L_("Pick where its transactions should go."))
    if cat.parent_id is not None:  # sub-category
        if target is not None and target.parent_id is None:
            raise CategoryError(L_("Pick a sub-category to move them to."))
        _repoint(session, cat.id, target_id)
        session.delete(cat)
        session.flush()
        return
    # a group
    if target is not None and target.parent_id is not None:
        raise CategoryError(L_("Pick a main category to move them to."))
    if cat.children and target is None:
        raise CategoryError(L_("Move its sub-categories to another main category first."))
    for child in list(cat.children):
        same = clash_on_move(session, child, target.id)
        if same:
            _merge_into(session, child, same)
        else:
            child.role = role_of(child)
            child.parent_id = target.id
    session.flush()
    session.refresh(cat)  # its children have moved: don't let the delete touch them
    _repoint(session, cat.id, target_id)
    session.delete(cat)
    session.flush()
