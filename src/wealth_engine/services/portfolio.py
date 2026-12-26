"""The portfolio: investment accounts and real estate, with value, money put in and P/L.

- Unrealised P/L = value now - what the part you still hold cost you.
- Realised P/L = gain locked in by a sale (FIFO), a cash-out from a broker/PPR (its share of
  the gain) or the sale of a property.
- Income = net rent of each property and interest on savings, kept apart from P/L.
"""

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.i18n import L_, _, format_date
from wealth_engine.models import Account, Price, Side, TrackingMode, Transaction
from wealth_engine.services import categories as cats
from wealth_engine.services.accounts import (
    AccountBalance,
    _value_only_txs,
    list_balances,
    value_only_flows,
)
from wealth_engine.services.investments import book, build_book, cents, load_trades
from wealth_engine.services.smooth import between, house_points

CLASSES = [
    ("real_estate", L_("Real estate")),
    ("brokers", L_("Brokers & PPRs")),
    ("crypto", L_("Crypto")),
    ("metals", L_("Metals")),
]
CLASS_LABELS = dict(CLASSES)
CLASS_OF_TYPE = {
    "real_estate": "real_estate",
    "brokerage": "brokers",
    "savings": "brokers",
    "crypto_exchange": "crypto",
    "crypto_wallet": "crypto",
    "metals": "metals",
}


def in_portfolio(account: Account) -> bool:
    if account.type == "real_estate":
        return True
    return account.purpose == "investment" and account.type in CLASS_OF_TYPE


@dataclass
class Row:
    account: Account
    cls: str
    value: int
    as_of: date | None
    put_in: int | None = None  # None: unknown (a house without its purchase price)
    cash: int = 0  # euros sitting in the account (exchange cash), no P/L
    realised: dict[int, int] = field(default_factory=dict)  # year -> cents
    income: dict[int, int] = field(default_factory=dict)  # year -> cents
    income_12m: int = 0  # net income over the last 365 days (houses)
    holdings: list = field(default_factory=list)
    mortgage: AccountBalance | None = None
    improvements: int = 0
    sold: bool = False
    own_home: bool = False  # lived in, not rented: left out of net rent and yield
    value_ago: int | None = None  # value 365 days ago (houses), from purchase and entered values
    improvements_12m: int = 0  # Manutenção over the last 365 days
    bought_on: date | None = None
    rent_since: date | None = None  # first rent or running cost line in the app
    note: str | None = None

    @property
    def unrealised(self) -> int | None:
        if self.put_in is None or self.sold:
            return None
        return self.value - self.cash - self.put_in

    @property
    def unrealised_pct(self) -> float | None:
        u = self.unrealised
        return u / self.put_in * 100 if u is not None and self.put_in else None

    @property
    def equity(self) -> int | None:
        return None if self.mortgage is None else self.value + self.mortgage.balance

    def realised_in(self, year: int) -> int:
        return self.realised.get(year, 0)

    def income_in(self, year: int) -> int:
        return self.income.get(year, 0)

    @property
    def yield_12m(self) -> float | None:
        """Net income over the last 365 days as a % of the money put in."""
        if not self.put_in or self.sold or self.own_home:
            return None
        return self.income_12m / self.put_in * 100

    @property
    def years_held(self) -> float | None:
        if self.bought_on is None:
            return None
        return max((date.today() - self.bought_on).days / 365.25, 1 / 12)

    @property
    def made(self) -> int | None:
        """Money made since purchase: rise over the cost (incl. Manutenção) + all net rent."""
        if self.unrealised is None or self.own_home or self.bought_on is None:
            return None
        return self.unrealised + self.income_total

    @property
    def made_pct(self) -> float | None:
        return self.made / self.put_in * 100 if self.made is not None and self.put_in else None

    @property
    def invested_cash(self) -> int | None:
        """Own money in: cost (price, costs, Manutenção) - the mortgage still owed.
        = down payment + Manutenção + mortgage capital repaid so far."""
        if self.put_in is None or self.sold or self.own_home:
            return None
        owed = -self.mortgage.balance if self.mortgage else 0
        return self.put_in - owed

    @property
    def recovered_pct(self) -> float | None:
        inv = self.invested_cash
        return self.income_total / inv * 100 if inv and inv > 0 else None

    @property
    def to_recover(self) -> int | None:
        inv = self.invested_cash
        return None if inv is None else max(inv - self.income_total, 0)

    @property
    def years_to_recover(self) -> float | None:
        left = self.to_recover
        if not left or self.income_12m <= 0:
            return None
        return left / self.income_12m

    @property
    def rent_pct(self) -> float | None:
        return self.income_total / self.put_in * 100 if self.put_in else None

    @property
    def made_yearly(self) -> int | None:
        return None if self.made is None else round(self.made / self.years_held)

    @property
    def made_yearly_pct(self) -> float | None:
        """Compound yearly rate (CAGR): the steady rate that grows the cost into cost + made."""
        if self.made_pct is None or self.made_pct <= -100:
            return None
        return ((1 + self.made_pct / 100) ** (1 / self.years_held) - 1) * 100

    @property
    def rent_missing(self) -> bool:
        """The app's rent lines start well after the purchase (older years not imported)."""
        if self.bought_on is None:
            return False
        return self.rent_since is None or (self.rent_since - self.bought_on).days > 62

    @property
    def return_12m(self) -> int | None:
        """Net rent + rise in value - Manutenção paid, over the last 365 days."""
        if self.value_ago is None or self.sold or self.own_home:
            return None
        return self.income_12m + self.value - self.value_ago - self.improvements_12m

    @property
    def return_12m_pct(self) -> float | None:
        r = self.return_12m
        return r / self.value_ago * 100 if r is not None and self.value_ago else None

    @property
    def value_yield_12m(self) -> float | None:
        """Net income over the last 365 days as a % of the value today."""
        if not self.value or self.value <= 0 or self.sold or self.own_home or not self.income_12m:
            return None
        return self.income_12m / self.value * 100

    def yield_in(self, year: int) -> float | None:
        """Net income that year as a % of the money put in (purchase, costs, improvements)."""
        if not self.put_in or self.sold or self.own_home:
            return None
        return self.income_in(year) / self.put_in * 100

    @property
    def realised_total(self) -> int:
        return sum(self.realised.values())

    @property
    def income_total(self) -> int:
        return sum(self.income.values())


def _house_lines(session: Session, ids: list[int]) -> dict[int, list[tuple[date, int, str]]]:
    """Property id -> (date, amount, kind) for transactions tagged to it.

    kind: 'improvement' (Manutenção or Investimento), 'loan' (Prestação) or 'income'
    (rent and running costs).
    """
    out: dict[int, list] = defaultdict(list)
    if not ids:
        return out
    rows = session.execute(
        select(
            Transaction.property_id, Transaction.date, Transaction.amount, Transaction.category_id
        ).where(Transaction.property_id.in_(ids), Transaction.transfer_id.is_(None))
    ).all()
    roles = cats.roles(session)
    for pid, day, amount, cid in rows:
        role = roles.get(cid)
        kind = (
            "improvement"
            if role in (cats.IMPROVEMENT, cats.INVESTMENT)
            else ("loan" if role == cats.INSTALLMENT else "income")
        )
        out[pid].append((day, amount, kind))
    return out


def build_rows(session: Session) -> list[Row]:
    balances = [b for b in list_balances(session) if in_portfolio(b.account)]
    by_id = {b.account.id: b for b in list_balances(session)}
    b = book(session)
    trade_accounts = {t.account_id for t in load_trades(session)}
    houses = [x.account.id for x in balances if x.account.type == "real_estate"]
    house_lines = _house_lines(session, houses)
    plain_ids = [
        x.account.id
        for x in balances
        if x.account.type != "real_estate"
        and x.account.id not in trade_accounts
        and x.account.tracking_mode != TrackingMode.BALANCE_ONLY
    ]
    plain_txs = _value_only_txs(session, plain_ids)

    rows: list[Row] = []
    for bal in balances:
        acc = bal.account
        row = Row(acc, CLASS_OF_TYPE.get(acc.type, "brokers"), bal.balance, bal.as_of)
        if acc.type == "real_estate":
            _house(row, acc, house_lines.get(acc.id, []), by_id)
        elif acc.id in trade_accounts:
            row.holdings = b.for_account(acc.id)
            held = sum(h.value if h.value is not None else h.cost for h in row.holdings)
            row.cash = bal.balance - held
            row.put_in = sum(h.cost for h in row.holdings)
            for s in b.sales:
                if s.trade.account_id == acc.id:
                    y = s.trade.date.year
                    row.realised[y] = row.realised.get(y, 0) + s.gain
        elif bal.invested is not None:  # value only, with values entered
            row.put_in = bal.invested
            for day, gain in bal.realised:
                row.realised[day.year] = row.realised.get(day.year, 0) + gain
        elif acc.tracking_mode == TrackingMode.BALANCE_ONLY:
            row.put_in = bal.balance
            row.note = _("No value entered yet.")
        else:  # e.g. savings: interest and fees are income
            for t in plain_txs.get(acc.id, []):
                if not t.transfer_id:
                    row.income[t.date.year] = row.income.get(t.date.year, 0) + t.amount
            row.put_in = bal.balance - row.income_total
        rows.append(row)
    order = {key: i for i, (key, _) in enumerate(CLASSES)}
    return sorted(rows, key=lambda r: (order[r.cls], r.account.name.lower()))


def value_on(acc: Account, day: date) -> int | None:
    """A house's value on a day, read in a straight line between its purchase and its entered
    values. Bought after that day: its purchase price. None when nothing dates from before."""
    details = acc.property_details
    points = sorted((sn.date, sn.value) for sn in acc.snapshots)
    if details and details.purchase_date and details.purchase_price is not None:
        points = [(d, v) for d, v in points if d > details.purchase_date]
        points.insert(0, (details.purchase_date, details.purchase_price))
        if details.purchase_date >= day:
            return details.purchase_price
    if not points or points[0][0] > day:
        return None
    before = [p for p in points if p[0] <= day][-1]
    after = next((p for p in points if p[0] > day), None)
    if after is None:
        return before[1]
    share = (day - before[0]).days / (after[0] - before[0]).days
    return round(before[1] + (after[1] - before[1]) * share)


def _house(row: Row, acc: Account, lines, by_id: dict[int, AccountBalance]) -> None:
    details = acc.property_details
    row.improvements = -sum(a for _, a, k in lines if k == "improvement")
    since = date.today() - timedelta(days=365)
    row.own_home = bool(details and details.own_home)
    row.improvements_12m = -sum(a for d, a, k in lines if k == "improvement" and d > since)
    row.value_ago = value_on(acc, since)
    row.bought_on = details.purchase_date if details else None
    row.rent_since = min((d for d, _a, k in lines if k == "income"), default=None)
    for day, amount, kind in lines:
        if kind == "income" and not row.own_home:
            row.income[day.year] = row.income.get(day.year, 0) + amount
            if day > since:
                row.income_12m += amount
    if details and details.mortgage_account_id in by_id:
        row.mortgage = by_id[details.mortgage_account_id]
    if details is None or details.purchase_price is None:
        row.note = _("Add the purchase price to see its gain.")
        return
    cost = details.purchase_price + (details.purchase_costs or 0) + row.improvements
    if details.sold_on:
        row.sold = True
        gain = (details.sale_price or 0) - (details.sale_costs or 0) - cost
        row.realised[details.sold_on.year] = gain
        row.put_in = None
        row.note = _("Sold on %(date)s.", date=format_date(details.sold_on))
    else:
        row.put_in = cost


@dataclass
class Summary:
    rows: list[Row]
    year: int

    def _sum(self, attr: str, rows=None) -> int:
        rows = self.rows if rows is None else rows
        return sum(getattr(r, attr) or 0 for r in rows)

    @property
    def value(self) -> int:
        return self._sum("value")

    @property
    def with_cost(self) -> list[Row]:
        return [r for r in self.rows if r.unrealised is not None]

    @property
    def put_in(self) -> int:
        return sum(r.put_in for r in self.with_cost)

    @property
    def unrealised(self) -> int:
        return sum(r.unrealised for r in self.with_cost)

    @property
    def unrealised_pct(self) -> float | None:
        return self.unrealised / self.put_in * 100 if self.put_in else None

    @property
    def without_cost(self) -> list[Row]:
        return [r for r in self.rows if r.unrealised is None and not r.sold]

    def realised(self, year: int | None = None) -> int:
        if year is None:
            return sum(r.realised_total for r in self.rows)
        return sum(r.realised_in(year) for r in self.rows)

    def yield_in(self, year: int) -> float | None:
        """Net income of the rows with a known cost, as a % of their money put in."""
        rows = [r for r in self.with_cost if not r.sold and not r.own_home]
        base = sum(r.put_in for r in rows)
        return sum(r.income_in(year) for r in rows) / base * 100 if base else None

    @property
    def income_12m(self) -> int:
        return sum(r.income_12m for r in self.rows)

    @property
    def yield_12m(self) -> float | None:
        rows = [r for r in self.with_cost if not r.sold and not r.own_home]
        base = sum(r.put_in for r in rows)
        return sum(r.income_12m for r in rows) / base * 100 if base else None

    @property
    def made(self) -> int | None:
        rows = [r for r in self.rows if r.made is not None]
        return sum(r.made for r in rows) if rows else None

    @property
    def made_pct(self) -> float | None:
        rows = [r for r in self.rows if r.made is not None]
        base = sum(r.put_in for r in rows)
        return self.made / base * 100 if base else None

    def _rented(self) -> list[Row]:
        return [r for r in self.rows if r.invested_cash is not None]

    @property
    def invested_cash(self) -> int | None:
        rows = self._rented()
        return sum(r.invested_cash for r in rows) if rows else None

    @property
    def recovered(self) -> int | None:
        rows = self._rented()
        return sum(r.income_total for r in rows) if rows else None

    @property
    def recovered_pct(self) -> float | None:
        inv = self.invested_cash
        return self.recovered / inv * 100 if inv and inv > 0 else None

    @property
    def to_recover(self) -> int | None:
        rows = self._rented()
        return sum(r.to_recover for r in rows) if rows else None

    @property
    def years_to_recover(self) -> float | None:
        rows = self._rented()
        yearly = sum(r.income_12m for r in rows)
        return self.to_recover / yearly if rows and self.to_recover and yearly > 0 else None

    @property
    def rent_total(self) -> int | None:
        rows = [r for r in self.rows if r.made is not None]
        return sum(r.income_total for r in rows) if rows else None

    @property
    def rent_pct(self) -> float | None:
        rows = [r for r in self.rows if r.made is not None]
        base = sum(r.put_in for r in rows)
        return self.rent_total / base * 100 if base else None

    @property
    def made_yearly(self) -> int | None:
        rows = [r for r in self.rows if r.made is not None]
        return sum(r.made_yearly for r in rows) if rows else None

    @property
    def made_yearly_pct(self) -> float | None:
        """Compound yearly rate of all houses, over their cost-weighted years held."""
        rows = [r for r in self.rows if r.made is not None]
        base = sum(r.put_in for r in rows)
        if not base or self.made_pct is None or self.made_pct <= -100:
            return None
        years = sum(r.put_in * r.years_held for r in rows) / base
        return ((1 + self.made_pct / 100) ** (1 / years) - 1) * 100

    @property
    def return_12m(self) -> int | None:
        rows = [r for r in self.rows if r.return_12m is not None]
        return sum(r.return_12m for r in rows) if rows else None

    @property
    def return_12m_pct(self) -> float | None:
        rows = [r for r in self.rows if r.return_12m is not None]
        base = sum(r.value_ago for r in rows)
        return sum(r.return_12m for r in rows) / base * 100 if base else None

    @property
    def value_yield_12m(self) -> float | None:
        rows = [r for r in self.rows if r.value_yield_12m is not None]
        base = sum(r.value for r in rows)
        return sum(r.income_12m for r in rows) / base * 100 if base else None

    def income(self, year: int | None = None) -> int:
        if year is None:
            return sum(r.income_total for r in self.rows)
        return sum(r.income_in(year) for r in self.rows)

    @property
    def houses(self) -> "Summary":
        return Summary([r for r in self.rows if r.cls == "real_estate"], self.year)

    @property
    def investments(self) -> "Summary":
        return Summary([r for r in self.rows if r.cls != "real_estate"], self.year)

    @property
    def mortgages(self) -> int:
        return sum(r.mortgage.balance for r in self.rows if r.mortgage)

    def allocation(self) -> list[dict]:
        total = self.value or 1
        out = []
        for key, label in CLASSES:
            v = sum(r.value for r in self.rows if r.cls == key)
            if v:
                out.append({"key": key, "label": label, "value": v, "pct": v / total * 100})
        return out

    def groups(self) -> list[dict]:
        out = []
        for key, label in CLASSES:
            rows = [r for r in self.rows if r.cls == key]
            if rows:
                out.append(
                    {"key": key, "label": label, "rows": rows, "sub": Summary(rows, self.year)}
                )
        return out

    def years(self) -> list[int]:
        ys = {y for r in self.rows for y in (*r.realised, *r.income)}
        return sorted(ys, reverse=True)

    def by_year(self) -> list[dict]:
        out = []
        for y in self.years():
            cells = {}
            for key, _label in CLASSES:
                rows = [r for r in self.rows if r.cls == key]
                cells[key] = (
                    sum(r.realised_in(y) for r in rows),
                    sum(r.income_in(y) for r in rows),
                )
            out.append(
                {"year": y, "cells": cells, "realised": self.realised(y), "income": self.income(y)}
            )
        return out


def summary(session: Session, classes: list[str] | None = None) -> Summary:
    rows = build_rows(session)
    if classes:
        rows = [r for r in rows if r.cls in classes]
    return Summary(rows, date.today().year)


# --- value over time -----------------------------------------------------------------------


def _month_ends(start: date, end: date) -> list[date]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append(date(y, m, calendar.monthrange(y, m)[1]))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _last_before(points: list[tuple[date, int]], day: date) -> int | None:
    value = None
    for d, v in points:  # sorted by date
        if d > day:
            break
        value = v
    return value


def timeline(session: Session, rows: list[Row], years: int = 10) -> dict:
    """Month-end value per class and the money put in, for the chart."""
    accounts = {r.account.id: r for r in rows}
    if not accounts:
        return {"months": [], "classes": [], "put_in": []}
    today = date.today()
    trades = [t for t in load_trades(session) if t.account_id in accounts]
    prices: dict[int, list[tuple[date, Decimal]]] = defaultdict(list)
    for p in session.scalars(select(Price).order_by(Price.date)):
        prices[p.asset_id].append((p.date, p.price))
    tx_by_account: dict[int, list[Transaction]] = defaultdict(list)
    for t in session.scalars(select(Transaction).where(Transaction.account_id.in_(list(accounts)))):
        tx_by_account[t.account_id].append(t)
    house_lines = _house_lines(session, [i for i, r in accounts.items() if r.cls == "real_estate"])

    starts = [t.date for t in trades]
    for r in rows:
        acc = r.account
        starts += [s.date for s in acc.snapshots]
        if acc.opened_on:
            starts.append(acc.opened_on)
        if acc.property_details and acc.property_details.purchase_date:
            starts.append(acc.property_details.purchase_date)
    start = max(min(starts, default=today), date(today.year - years, today.month, 1))
    months = _month_ends(start, today)

    series = {key: [0] * len(months) for key, _ in CLASSES}
    put_in = [0] * len(months)
    for r in rows:
        acc = r.account
        snaps = sorted((s.date, s.value) for s in acc.snapshots)
        opened = acc.opened_on
        for i, m in enumerate(months):
            started = opened is None or opened <= m
            if r.cls == "real_estate":
                v, p = _house_at(acc, snaps, house_lines.get(acc.id, []), m, started)
            elif acc.id in {t.account_id for t in trades}:
                v, p = _trades_at(acc, trades, prices, tx_by_account[acc.id], m, started)
            elif acc.tracking_mode == TrackingMode.BALANCE_ONLY:
                v = _last_before(snaps, m)
                if v is None:
                    v = acc.opening_balance if started else 0
                flows = value_only_flows(acc, tx_by_account[acc.id]).timeline
                p = _last_before(sorted(flows), m)
                if p is None:
                    p = acc.opening_balance if opened is None else 0
            else:
                txs = [t for t in tx_by_account[acc.id] if t.date <= m]
                v = (acc.opening_balance + sum(t.amount for t in txs)) if started else 0
                p = v - sum(t.amount for t in txs if not t.transfer_id)
            series[r.cls][i] += v
            put_in[i] += p
    return {
        "months": [m.strftime("%Y-%m") for m in months],
        "classes": [
            {"key": k, "label": label, "values": series[k]}
            for k, label in CLASSES
            if any(series[k])
        ],
        "put_in": put_in,
    }


def _house_at(acc, snaps, lines, m: date, started: bool) -> tuple[int, int]:
    d = acc.property_details
    if d and d.sold_on and d.sold_on <= m:
        return 0, 0
    v = between(house_points(acc, snaps), m)  # chart: a straight line between the values entered
    if v is None:
        v = acc.opening_balance if started else 0
    if d is None or d.purchase_price is None:
        return v, v  # cost unknown: no gain shown
    if d.purchase_date and d.purchase_date > m:
        return 0, 0
    improvements = -sum(a for day, a, k in lines if k == "improvement" and day <= m)
    return v, d.purchase_price + (d.purchase_costs or 0) + improvements


def _trades_at(acc, trades, prices, txs, m: date, started: bool) -> tuple[int, int]:
    upto = [t for t in trades if t.date <= m]
    bk = build_book(upto)
    value = cost = 0
    for (account_id, asset_id), h in bk.holdings.items():
        if account_id != acc.id or not h.lots:
            continue
        price = None
        for d, p in prices.get(asset_id, []):
            if d > m:
                break
            price = p
        cost += h.cost
        value += cents(h.quantity * price * 100) if price is not None else h.cost
    cash = 0
    if started:
        cash = acc.opening_balance + sum(t.amount for t in txs if t.date <= m)
    for t in upto:
        if t.account_id == acc.id and t.uses_cash:
            cash += -t.total_cents if t.side == Side.BUY else t.total_cents
    return value + cash, cost


def mortgage_choices(session: Session) -> list[Account]:
    return list(
        session.scalars(
            select(Account)
            .where(Account.type == "loan", Account.archived.is_(False))
            .options(selectinload(Account.institution))
            .order_by(Account.name)
        )
    )
