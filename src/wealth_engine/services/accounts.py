"""Balances and totals for accounts.

An account with transactions has balance = opening balance + sum of its transactions.
An account without transactions uses its latest balance snapshot, or its opening balance when
no snapshot has been recorded. A balance-only account (e.g. a broker valued monthly) always uses
its latest snapshot when it has one, even after transfers into it.
An account with trades (gold, crypto) adds the value of what it holds at the latest prices.
"""

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.models import Account, Purpose, TrackingMode, Transaction
from wealth_engine.services.categories import not_investment
from wealth_engine.services.investments import (
    AccountInvestments,
    account_values,
    yearly_return,
)


@dataclass
class AccountBalance:
    account: Account
    balance: int  # cents
    as_of: date | None
    change: int | None  # cents, vs the previous snapshot
    # Balance-only investment accounts: money you put in (opening balance + deposits -
    # withdrawals), so the gain is balance - invested.
    invested: int | None = None
    realised: list[tuple[date, int]] = field(default_factory=list)  # cash-outs: (date, gain)
    # value-only investments: yearly return since the money first went in (fraction) and
    # since when; only filled in on the account's own page
    yearly: float | None = None
    since: date | None = None

    @property
    def gain(self) -> int | None:
        return None if self.invested is None else self.balance - self.invested

    @property
    def gain_pct(self) -> float | None:
        return self.gain / self.invested * 100 if self.invested and self.gain is not None else None


def _tx_stats(session: Session, account_ids: list[int] | None = None) -> dict[int, tuple]:
    query = select(
        Transaction.account_id,
        func.count(Transaction.id),
        func.sum(Transaction.amount),
        func.max(Transaction.date),
    ).group_by(Transaction.account_id)
    if account_ids is not None:
        query = query.where(Transaction.account_id.in_(account_ids))
    return {row[0]: (row[1], row[2] or 0, row[3]) for row in session.execute(query)}


@dataclass
class ValueOnlyFlows:
    basis: int  # money still "in" the account (cents)
    realised: list[tuple[date, int]]  # (date, gain realised by a withdrawal)
    timeline: list[tuple[date, int]]  # (date, basis after that day's events)


def value_only_flows(account: Account, txs: list[Transaction]) -> ValueOnlyFlows:
    """Money put in and gains realised for an account valued by snapshots (brokers, PPRs).

    Deposits add to what you put in. A withdrawal takes out its share of the gain: with the
    account worth V and C put in, withdrawing W realises W x (V - C) / V and leaves
    C x (1 - W / V) put in. V is the latest value you entered, plus deposits and minus
    withdrawals since. On the same day, money moves are applied before the value.
    """
    events = [(t.date, 0, t.amount) for t in txs]
    events += [(s.date, 1, s.value) for s in account.snapshots]
    basis = value = account.opening_balance
    realised: list[tuple[date, int]] = []
    timeline: list[tuple[date, int]] = []
    if account.opened_on:
        timeline.append((account.opened_on, basis))
    for day, kind, amount in sorted(events, key=lambda e: (e[0], e[1])):
        if kind == 1:
            value = amount
        elif amount > 0:
            basis += amount
            value += amount
        else:
            out = -amount
            if value > 0:
                share = min(out / value, 1)
                gain = round(out - basis * share)
                basis = round(basis * (1 - share))
                realised.append((day, gain))
            else:
                basis -= out
            value -= out
        timeline.append((day, basis))
    return ValueOnlyFlows(basis, realised, timeline)


def _value_only_txs(session: Session, account_ids: list[int]) -> dict[int, list[Transaction]]:
    out: dict[int, list[Transaction]] = {i: [] for i in account_ids}
    if account_ids:
        for t in session.scalars(
            select(Transaction).where(Transaction.account_id.in_(account_ids))
        ):
            out[t.account_id].append(t)
    return out


def _is_value_only(account: Account) -> bool:
    return (
        account.tracking_mode == TrackingMode.BALANCE_ONLY
        and account.purpose == Purpose.INVESTMENT
        and bool(account.snapshots)
    )


def account_balance(
    account: Account,
    tx_stats: tuple | None = None,
    inv: AccountInvestments | None = None,
    flows: ValueOnlyFlows | None = None,
) -> AccountBalance:
    snaps = account.snapshots  # newest first
    # a value entered ahead (e.g. next month's loan statement) only counts from its date
    today = date.today()
    if any(sn.date <= today for sn in snaps):
        snaps = [sn for sn in snaps if sn.date <= today]
    balance_only = account.valued_by_hand and snaps
    if inv is not None and not balance_only:
        count, total, last_date = tx_stats or (0, 0, None)
        as_of = max((d for d in (last_date, inv.as_of) if d), default=None)
        value = account.opening_balance + total + inv.cash_flow + inv.holdings_value
        return AccountBalance(account, value, as_of, None)
    if tx_stats and tx_stats[0] > 0 and not balance_only:
        _count, total, last_date = tx_stats
        return AccountBalance(account, account.opening_balance + total, last_date, None)
    if not snaps:
        details = account.property_details
        if details is not None and details.sold_on:
            return AccountBalance(account, 0, details.sold_on, None)
        return AccountBalance(account, account.opening_balance, account.opened_on, None)
    change = snaps[0].value - snaps[1].value if len(snaps) > 1 else None
    invested, realised = None, []
    if flows is not None:
        invested, realised = flows.basis, flows.realised
    details = account.property_details
    if details is not None and details.sold_on:  # a sold property is worth nothing to you now
        return AccountBalance(account, 0, details.sold_on, None)
    return AccountBalance(account, snaps[0].value, snaps[0].date, change, invested, realised)


def balance_for(session: Session, account: Account) -> AccountBalance:
    inv = account_values(session).get(account.id)
    flows = None
    if _is_value_only(account):
        txs = _value_only_txs(session, [account.id])[account.id]
        flows = value_only_flows(account, txs)
    result = account_balance(account, _tx_stats(session, [account.id]).get(account.id), inv, flows)
    if flows is not None and result.as_of:
        # money in is negative, money out and today's value positive, each on its own date
        start = account.opened_on or min((t.date for t in txs), default=result.as_of)
        cash = [(start, -account.opening_balance)] + [(t.date, -t.amount) for t in txs]
        result.yearly = yearly_return(cash + [(result.as_of, result.balance)])
        result.since = min(d for d, c in cash if c) if any(c for _d, c in cash) else None
    return result


def list_balances(session: Session, include_archived: bool = False) -> list[AccountBalance]:
    query = (
        select(Account)
        .options(selectinload(Account.snapshots), selectinload(Account.institution))
        .order_by(Account.name)
    )
    if not include_archived:
        query = query.where(Account.archived.is_(False))
    stats = _tx_stats(session)
    inv = account_values(session)
    accounts = list(session.scalars(query))
    value_only = [a for a in accounts if _is_value_only(a)]
    txs = _value_only_txs(session, [a.id for a in value_only])
    flows = {a.id: value_only_flows(a, txs[a.id]) for a in value_only}
    return [account_balance(a, stats.get(a.id), inv.get(a.id), flows.get(a.id)) for a in accounts]


@dataclass
class Totals:
    net_worth: int
    daily: int
    investments: int  # including real estate
    real_estate: int
    debts: int
    account_count: int


def totals(balances: list[AccountBalance]) -> Totals:
    active = [b for b in balances if not b.account.archived]
    debts = sum(b.balance for b in active if b.account.is_debt)
    daily = sum(
        b.balance for b in active if b.account.purpose == Purpose.DAILY and not b.account.is_debt
    )
    investments = sum(
        b.balance
        for b in active
        if b.account.purpose == Purpose.INVESTMENT and not b.account.is_debt
    )
    real_estate = sum(b.balance for b in active if b.account.type == "real_estate")
    return Totals(
        net_worth=sum(b.balance for b in active),
        daily=daily,
        investments=investments,
        real_estate=real_estate,
        debts=debts,
        account_count=len(active),
    )


def month_spending(session: Session, day: date) -> int:
    """Money out this month (cents, negative), net of refunds, excluding transfers."""
    start = day.replace(day=1)
    end = date(start.year + 1, 1, 1) if start.month == 12 else date(start.year, start.month + 1, 1)
    total = session.scalar(
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.date >= start,
            Transaction.date < end,
            Transaction.transfer_id.is_(None),
            not_investment(),
            Transaction.amount < 0,
        )
    )
    return int(total or 0)
