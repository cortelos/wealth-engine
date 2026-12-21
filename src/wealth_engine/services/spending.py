"""Income and spending per category, for the Spending page."""

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from wealth_engine.i18n import _
from wealth_engine.models import Account, Category, Transaction
from wealth_engine.services.properties import normalise

DAILY_TYPES = ["current", "cash", "credit_card"]


@dataclass
class SpendingFilters:
    accounts: list[int] = field(default_factory=list)
    account_types: list[str] = field(default_factory=list)
    years: list[int] = field(default_factory=list)
    months: list[int] = field(default_factory=list)  # 1..12, any year
    groups: list[int] = field(default_factory=list)
    categories: list[int] = field(default_factory=list)
    # "all but these": uncategorised lines stay in
    not_groups: list[int] = field(default_factory=list)
    not_categories: list[int] = field(default_factory=list)
    properties: list[int] = field(default_factory=list)
    no_property: bool = False
    date_from: date | None = None
    date_to: date | None = None


@dataclass
class Line:
    category_id: int | None
    name: str
    income: int = 0
    expenses: int = 0  # negative cents
    count: int = 0
    children: list["Line"] = field(default_factory=list)

    @property
    def net(self) -> int:
        return self.income + self.expenses


@dataclass
class Summary:
    income: int
    expenses: int
    count: int
    groups: list[Line]

    @property
    def net(self) -> int:
        return self.income + self.expenses


def _conditions(f: SpendingFilters) -> list:
    conds = [Transaction.transfer_id.is_(None)]  # moves between your own accounts aren't spending
    if f.accounts:
        conds.append(Transaction.account_id.in_(f.accounts))
    if f.account_types:
        conds.append(
            Transaction.account_id.in_(select(Account.id).where(Account.type.in_(f.account_types)))
        )
    if f.years:
        conds.append(func.strftime("%Y", Transaction.date).in_([f"{y:04d}" for y in f.years]))
    if f.months:
        conds.append(func.strftime("%m", Transaction.date).in_([f"{m:02d}" for m in f.months]))
    if f.date_from:
        conds.append(Transaction.date >= f.date_from)
    if f.date_to:
        conds.append(Transaction.date <= f.date_to)
    if f.groups or f.categories:
        wanted = f.groups + f.categories
        conds.append(or_(Category.id.in_(wanted), Category.parent_id.in_(f.groups or [-1])))
    if f.not_groups or f.not_categories:
        out = f.not_groups + f.not_categories
        conds.append(
            or_(
                Transaction.category_id.is_(None),
                and_(
                    Category.id.not_in(out),
                    or_(Category.parent_id.is_(None), Category.parent_id.not_in(f.not_groups)),
                ),
            )
        )
    if f.properties or f.no_property:
        house = []
        if f.properties:
            house.append(Transaction.property_id.in_(f.properties))
        if f.no_property:
            house.append(Transaction.property_id.is_(None))
        conds.append(or_(*house))
    return conds


def spending_summary(session: Session, f: SpendingFilters) -> Summary:
    rows = session.execute(
        select(
            Transaction.category_id,
            func.sum(case((Transaction.amount > 0, Transaction.amount), else_=0)),
            func.sum(case((Transaction.amount < 0, Transaction.amount), else_=0)),
            func.count(),
        )
        .outerjoin(Category, Transaction.category_id == Category.id)
        .where(*_conditions(f))
        .group_by(Transaction.category_id)
    ).all()
    categories = {c.id: c for c in session.scalars(select(Category))}

    groups: dict[int | None, Line] = {}
    for category_id, money_in, money_out, count in rows:
        # Within one category, money back (a refund, a returned salary) nets against the
        # rest: a salary category stays income, a shop with a refund stays an expense.
        net = money_in + money_out
        income, expenses = (net, 0) if net >= 0 else (0, net)
        if category_id is None:  # no category: keep both sides visible
            income, expenses = money_in, money_out
        cat = categories.get(category_id)
        top = cat.parent if cat and cat.parent else cat
        key = top.id if top else None
        group = groups.setdefault(key, Line(key, top.name if top else _("No category")))
        group.income += income
        group.expenses += expenses
        group.count += count
        if cat is not None:
            name = cat.name if cat.parent else f"{cat.name} (group)"
            group.children.append(Line(cat.id, name, income, expenses, count))

    ordered = sorted(groups.values(), key=lambda g: (g.expenses, -g.income))
    for g in ordered:
        g.children.sort(key=lambda c: (c.expenses, -c.income))
    return Summary(
        income=sum(g.income for g in ordered),
        expenses=sum(g.expenses for g in ordered),
        count=sum(g.count for g in ordered),
        groups=ordered,
    )


def years_with_data(session: Session) -> list[int]:
    years = session.scalars(
        select(func.strftime("%Y", Transaction.date)).distinct().order_by(Transaction.date.desc())
    ).all()
    return sorted({int(y) for y in years if y}, reverse=True)


def rolling_twelve_months(session: Session, f: SpendingFilters) -> list[dict]:
    """Per month: that month's income/expenses and the sum of the 12 months up to it.

    Year and month filters are ignored here (a rolling window needs the full history);
    account and category filters apply. Money in and out net per category per month,
    as in the table.
    """
    timeless = SpendingFilters(
        **{**f.__dict__, "years": [], "months": [], "date_from": None, "date_to": None}
    )
    month = func.strftime("%Y-%m", Transaction.date)
    rows = session.execute(
        select(month, Transaction.category_id, func.sum(Transaction.amount))
        .outerjoin(Category, Transaction.category_id == Category.id)
        .where(*_conditions(timeless))
        .group_by(month, Transaction.category_id)
    ).all()
    if not rows:
        return []
    per_month: dict[str, list[int]] = {}
    for ym, _category_id, net in rows:
        income_expense = per_month.setdefault(ym, [0, 0])
        if net >= 0:
            income_expense[0] += net
        else:
            income_expense[1] += net
    first, last = min(per_month), max(per_month)
    months, (y, m) = [], (int(first[:4]), int(first[5:]))
    while f"{y:04d}-{m:02d}" <= last:
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    out = []
    for i, ym in enumerate(months):
        income, expenses = per_month.get(ym, [0, 0])
        window = months[max(0, i - 11) : i + 1]
        roll_in = sum(per_month.get(w, [0, 0])[0] for w in window)
        roll_out = sum(per_month.get(w, [0, 0])[1] for w in window)
        out.append(
            {
                "month": ym,
                "income": income,
                "expenses": expenses,
                "full_year": len(window) == 12,
                "roll_income": roll_in,
                "roll_expenses": roll_out,
                "roll_net": roll_in + roll_out,
            }
        )
    return out


INCOME_SLICES = [  # (label, match on group name, match on sub-category name)
    ("Ordenado André", None, "ordenado andre"),
    ("Ordenado Natalina", None, "ordenado natalina"),
    ("Imobiliário", ("imobiliario",), None),
    ("Heranças", ("herancas", "herencas"), None),  # your category is spelled "Herenças"
]


def income_slices(summary: Summary) -> list[dict]:
    """Income of the period for the pie: named slices plus "Others".

    Only sub-categories whose money in/out nets positive count (that is what the table
    shows as income).
    """
    totals = {label: 0 for label, _, _ in INCOME_SLICES}
    others = 0
    for group in summary.groups:
        for leaf in group.children or [group]:
            if leaf.income <= 0:
                continue
            for label, group_name, sub_name in INCOME_SLICES:
                if (group_name and normalise(group.name) in group_name) or (
                    sub_name and normalise(leaf.name) == sub_name
                ):
                    totals[label] += leaf.income
                    break
            else:
                others += leaf.income
    slices = [{"label": k, "value": v} for k, v in totals.items() if v > 0]
    if others > 0:
        slices.append({"label": "Others", "value": others, "other": True})
    return slices


# Whole groups that belong to the income chart, so they stay out of the expenses chart.
# Imobiliario stays in: its costs (condomínio, mortgages, IMI…) are real expenses.
INCOME_GROUPS = {"herancas", "herencas", "rendimento", "rendimentos"}


def expense_slices(summary: Summary, top: int = 7) -> list[dict]:
    """Expenses of the period per category group (biggest first), the rest as "Others"."""
    groups = sorted(
        (
            {"label": g.name, "value": -g.expenses}
            for g in summary.groups
            if g.expenses < 0 and normalise(g.name) not in INCOME_GROUPS
        ),
        key=lambda s: -s["value"],
    )
    if len(groups) > top + 1:
        rest = sum(s["value"] for s in groups[top:])
        groups = groups[:top] + [{"label": "Others", "value": rest, "other": True}]
    return groups


def category_months(session: Session, f: SpendingFilters, category_id: int, before: str) -> dict:
    """One category per month, from its first transaction to the month before ``before``.

    A group (top-level category) includes all its sub-categories.

    Account filters apply; dates don't. Months with nothing count as zero, so the
    12-month average is a true trailing average. Returns the kind ("expense" when the
    category nets negative overall) and points with ``value`` (positive cents: spent for
    an expense category, received otherwise), ``avg`` and ``full`` (12 months behind it).
    """
    scoped = SpendingFilters(accounts=f.accounts, account_types=f.account_types)
    month = func.strftime("%Y-%m", Transaction.date)
    rows = session.execute(
        select(month, func.sum(Transaction.amount))
        .join(Category, Transaction.category_id == Category.id)
        .where(
            *_conditions(scoped),
            or_(Category.id == category_id, Category.parent_id == category_id),
            month < before,
        )
        .group_by(month)
    ).all()
    per_month = {ym: net for ym, net in rows}
    if not per_month:
        return {"kind": "expense", "points": []}
    sign = -1 if sum(per_month.values()) < 0 else 1
    last = f"{int(before[:4]) - (before[5:] == '01'):04d}-{(int(before[5:]) - 2) % 12 + 1:02d}"
    months, (y, m) = [], (int(min(per_month)[:4]), int(min(per_month)[5:]))
    while f"{y:04d}-{m:02d}" <= last:
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    values = [sign * per_month.get(ym, 0) for ym in months]
    points = []
    for i, ym in enumerate(months):
        window = values[max(0, i - 11) : i + 1]
        points.append(
            {
                "month": ym,
                "value": values[i],
                "avg": round(sum(window) / len(window)),
                "full": len(window) == 12,
            }
        )
    return {"kind": "expense" if sign < 0 else "income", "points": points}
