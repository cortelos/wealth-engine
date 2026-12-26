"""Balances on past dates, for "vs a year ago" comparisons and the trend charts on Home."""

import bisect
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.i18n import _
from wealth_engine.models import Account, Category, Price, Transaction
from wealth_engine.models.accounts import ACCOUNT_TYPE_LABELS
from wealth_engine.services.categories import INCOME as INCOME_ROLE
from wealth_engine.services.categories import REAL_ESTATE, not_investment, role_of
from wealth_engine.services.investments import load_trades
from wealth_engine.services.portfolio import _last_before, _month_ends, _trades_at
from wealth_engine.services.smooth import between, house_points
from wealth_engine.services.spending import DAILY_TYPES


@dataclass
class Position:
    net_worth: int
    debts: int  # negative cents
    missing: list[Account]  # accounts with nothing recorded on or before that day
    values: dict[int, int] = field(default_factory=dict)  # account id -> value that day


class History:
    """Everything needed to rebuild balances on any past day, loaded once.

    Accounts with trades: holdings at the prices of that day plus their cash. Accounts with
    transactions (and not valued by hand): opening balance + transactions up to that day.
    Others (value only, houses, loans): the latest value entered on or before that day.
    """

    def __init__(self, session: Session):
        self.accounts = list(
            session.scalars(
                select(Account)
                .where(Account.archived.is_(False))
                .options(selectinload(Account.snapshots))
            )
        )
        self.trades = load_trades(session)
        self.trade_accounts = {t.account_id for t in self.trades}
        self.prices: dict[int, list[tuple[date, Decimal]]] = defaultdict(list)
        for p in session.scalars(select(Price).order_by(Price.date)):
            self.prices[p.asset_id].append((p.date, p.price))
        self.txs: dict[int, list[Transaction]] = defaultdict(list)
        for t in session.scalars(select(Transaction).order_by(Transaction.date)):
            self.txs[t.account_id].append(t)
        # running totals per account, for "sum of transactions up to a day"
        self._dates: dict[int, list[date]] = {}
        self._sums: dict[int, list[int]] = {}
        for acc_id, txs in self.txs.items():
            total, sums = 0, []
            for t in txs:
                total += t.amount
                sums.append(total)
            self._dates[acc_id] = [t.date for t in txs]
            self._sums[acc_id] = sums
        self.snaps = {a.id: sorted((s.date, s.value) for s in a.snapshots) for a in self.accounts}
        self.first_trade: dict[int, date] = {}
        for t in self.trades:
            if t.account_id not in self.first_trade or t.date < self.first_trade[t.account_id]:
                self.first_trade[t.account_id] = t.date

    def _tx_total(self, acc_id: int, day: date) -> int:
        dates = self._dates.get(acc_id)
        if not dates:
            return 0
        i = bisect.bisect_right(dates, day)
        return self._sums[acc_id][i - 1] if i else 0

    def first_day(self) -> date | None:
        days = [d for dates in self._dates.values() for d in dates[:1]]
        days += [s[0][0] for s in self.snaps.values() if s]
        days += list(self.first_trade.values())
        return min(days, default=None)

    def position(self, day: date, smooth: bool = False) -> Position:
        """smooth: houses read on a straight line between their entered values (charts only;
        card values keep the latest value entered)."""
        net = debts = 0
        missing: list[Account] = []
        values: dict[int, int] = {}
        for acc in self.accounts:
            started = acc.opened_on is None or acc.opened_on <= day
            snaps = self.snaps[acc.id]
            dates = self._dates.get(acc.id)
            recorded = (
                (snaps and snaps[0][0] <= day)
                or (dates and dates[0] <= day)
                or (acc.id in self.first_trade and self.first_trade[acc.id] <= day)
            )
            if not started and not recorded:
                missing.append(acc)
            details = acc.property_details
            if details is not None and details.sold_on and details.sold_on <= day:
                value = 0
            elif acc.id in self.trade_accounts:
                value, _ = _trades_at(acc, self.trades, self.prices, self.txs[acc.id], day, started)
            elif dates and not (acc.valued_by_hand and snaps):
                earlier = None if started else _last_before(snaps, day)
                if earlier is not None:  # a balance noted for before the account was opened
                    value = earlier
                else:
                    value = (acc.opening_balance if started else 0) + self._tx_total(acc.id, day)
            else:
                if smooth and acc.type == "real_estate":
                    value = between(house_points(acc, snaps), day)
                else:
                    value = _last_before(snaps, day)
                if value is None:
                    value = acc.opening_balance if started else 0
            net += value
            values[acc.id] = value
            if acc.is_debt:
                debts += value
        return Position(net, debts, missing, values)

    def by_type(self, position: Position, top: int = 5) -> list[dict]:
        """What you own (debts left out) per account type, biggest first; the rest in Other."""
        totals: dict[str, int] = defaultdict(int)
        held = 0
        for acc in self.accounts:
            value = position.values.get(acc.id, 0)
            if acc.type == "held":
                held += value  # negative: money that isn't yours comes off your current accounts
            elif not acc.is_debt and value > 0:
                totals[acc.type_label] += value
        current = str(ACCOUNT_TYPE_LABELS["current"])
        if held and current in totals:
            totals[current] = max(totals[current] + held, 0)
        ranked = sorted(totals.items(), key=lambda kv: -kv[1])
        out = [{"label": label, "value": value} for label, value in ranked[:top]]
        rest = sum(value for _label, value in ranked[top:])
        if rest:
            out.append({"label": _("Other"), "value": rest, "other": True})
        return out


def position_at(session: Session, day: date) -> Position:
    return History(session).position(day)


def monthly_positions(history: History, today: date) -> dict:
    """Month-end net worth and debt from the first recorded month to today."""
    first = history.first_day()
    if first is None:
        return {"months": [], "net_worth": [], "debts": []}
    months = _month_ends(first, today)
    months[-1] = today  # this month: as of today
    points = [history.position(m, smooth=True) for m in months]
    return {
        "months": [m.strftime("%Y-%m") for m in months],
        "net_worth": [p.net_worth for p in points],
        "debts": [p.debts for p in points],
    }


def _moving_avg(values: list[int], months: int = 12) -> list[int | None]:
    out: list[int | None] = []
    for i in range(len(values)):
        window = values[max(0, i - months + 1) : i + 1]
        out.append(round(sum(window) / len(window)) if len(window) == months else None)
    return out


def monthly_flows(session: Session, today: date) -> dict:
    """Income, expenses and balance per complete month on daily accounts, transfers excluded.

    Each category is netted per month: a negative total is an expense, a positive one income.
    Expenses are positive cents here; balance = income - expenses. Each series comes with a
    trailing 12-month average (None until there are 12 months). The current month is left out.
    """
    month = func.strftime("%Y-%m", Transaction.date)
    rows = session.execute(
        select(month, Transaction.category_id, func.sum(Transaction.amount))
        .join(Account, Transaction.account_id == Account.id)
        .where(Account.type.in_(DAILY_TYPES), Transaction.transfer_id.is_(None), not_investment())
        .group_by(month, Transaction.category_id)
    ).all()
    income: dict[str, int] = defaultdict(int)
    spent: dict[str, int] = defaultdict(int)
    for ym, _cat, total in rows:
        if total and total < 0:
            spent[ym] += -int(total)
        elif total and total > 0:
            income[ym] += int(total)
    current = today.strftime("%Y-%m")
    keys = sorted(k for k in {*income, *spent} if k < current)
    if not keys:
        return {"months": [], "income": [], "expenses": [], "balance": []}
    months = [m.strftime("%Y-%m") for m in _month_ends(date.fromisoformat(keys[0] + "-01"), today)]
    months = [m for m in months if m < current]
    inc = [income.get(m, 0) for m in months]
    exp = [spent.get(m, 0) for m in months]
    bal = [i - e for i, e in zip(inc, exp, strict=True)]
    return {
        "months": months,
        "income": inc,
        "income_avg": _moving_avg(inc),
        "expenses": exp,
        "expenses_avg": _moving_avg(exp),
        "balance": bal,
        "balance_avg": _moving_avg(bal),
    }


def monthly_expenses(session: Session, today: date) -> dict:
    """Money out per complete month (positive cents) with a trailing 12-month average."""
    flows = monthly_flows(session, today)
    return {
        "months": flows["months"],
        "values": flows.get("expenses", []),
        "avg": flows.get("expenses_avg", []),
    }


def income_sources(
    session: Session,
    start: date,
    end: date,
    top: int = 5,
    expenses: bool = False,
    by_group: bool = False,
) -> list[dict]:
    """Where income came from (or, with expenses=True, where money went) between start and
    end, largest first, in positive cents. by_group=True labels by main category.

    Same rules as monthly_flows (daily accounts, no transfers, each category netted per month,
    positive totals are income), grouped by subcategory; every real estate category is one
    "Real estate" source. The top sources are kept and the rest is folded into "Other".
    """
    month = func.strftime("%Y-%m", Transaction.date)
    rows = session.execute(
        select(month, Transaction.category_id, func.sum(Transaction.amount))
        .join(Account, Transaction.account_id == Account.id)
        .where(
            Account.type.in_(DAILY_TYPES),
            Transaction.transfer_id.is_(None),
            not_investment(),
            Transaction.date >= start,
            Transaction.date <= end,
        )
        .group_by(month, Transaction.category_id)
    ).all()
    cats = {c.id: c for c in session.scalars(select(Category))}
    totals: dict[str, int] = defaultdict(int)
    for _ym, cid, total in rows:
        if not total or (total >= 0 if expenses else total <= 0):
            continue
        total = abs(total)
        cat = cats.get(cid)
        if cat is None:
            label = _("No category")
        elif role_of(cat.parent) == REAL_ESTATE or role_of(cat) == REAL_ESTATE:
            label = _("Real estate")
        elif by_group:  # main category level (e.g. "Casa", "Lazer")
            label = cat.parent.name if cat.parent else cat.name
        elif cat.parent and role_of(cat.parent) != INCOME_ROLE:
            label = cat.full_name
        else:
            label = cat.name
        totals[label] += int(total)
    ranked = sorted(totals.items(), key=lambda kv: -kv[1])
    out = [{"label": k, "value": v} for k, v in ranked[:top]]
    rest = sum(v for _, v in ranked[top:])
    if rest:
        out.append({"label": _("Other"), "value": rest, "other": True})
    return out


def window_total(flows: dict, key: str, first: str, last: str) -> int:
    """Sum of a monthly series for the months first..last ('YYYY-MM', inclusive)."""
    return sum(v for m, v in zip(flows["months"], flows[key], strict=True) if first <= m <= last)


def expenses_between(session: Session, start: date, end: date) -> int:
    """Money out of daily accounts (current, cash, credit card) from start to end inclusive,
    net of refunds within the same category, excluding transfers. Negative cents."""
    rows = session.execute(
        select(Transaction.category_id, func.sum(Transaction.amount))
        .join(Account, Transaction.account_id == Account.id)
        .where(
            Account.type.in_(DAILY_TYPES),
            Transaction.transfer_id.is_(None),
            not_investment(),
            Transaction.date >= start,
            Transaction.date <= end,
        )
        .group_by(Transaction.category_id)
    ).all()
    return sum(int(total) for _, total in rows if total and total < 0)


def year_ago(day: date) -> date:
    try:
        return day.replace(year=day.year - 1)
    except ValueError:  # 29 February
        return day - timedelta(days=365)
