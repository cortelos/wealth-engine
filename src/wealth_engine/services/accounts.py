"""Balances and totals for accounts.

An account with transactions has balance = opening balance + sum of its transactions.
An account without transactions uses its latest balance snapshot, or its opening balance when
no snapshot has been recorded. A balance-only account (e.g. a broker valued monthly) always uses
its latest snapshot when it has one, even after transfers into it.
An account with trades (gold, crypto) adds the value of what it holds at the latest prices.
"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.models import Account, Purpose, TrackingMode, Transaction
from wealth_engine.services.investments import AccountInvestments, account_values


@dataclass
class AccountBalance:
    account: Account
    balance: int  # cents
    as_of: date | None
    change: int | None  # cents, vs the previous snapshot
    # Balance-only investment accounts: money you put in (opening balance + deposits -
    # withdrawals), so the gain is balance - invested.
    invested: int | None = None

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


def account_balance(
    account: Account, tx_stats: tuple | None = None, inv: AccountInvestments | None = None
) -> AccountBalance:
    snaps = account.snapshots  # newest first
    balance_only = account.tracking_mode == TrackingMode.BALANCE_ONLY and snaps
    if inv is not None and not balance_only:
        count, total, last_date = tx_stats or (0, 0, None)
        as_of = max((d for d in (last_date, inv.as_of) if d), default=None)
        value = account.opening_balance + total + inv.cash_flow + inv.holdings_value
        return AccountBalance(account, value, as_of, None)
    if tx_stats and tx_stats[0] > 0 and not balance_only:
        _count, total, last_date = tx_stats
        return AccountBalance(account, account.opening_balance + total, last_date, None)
    if not snaps:
        return AccountBalance(account, account.opening_balance, account.opened_on, None)
    change = snaps[0].value - snaps[1].value if len(snaps) > 1 else None
    invested = None
    if balance_only and account.purpose == Purpose.INVESTMENT:
        invested = account.opening_balance + (tx_stats[1] if tx_stats else 0)
    return AccountBalance(account, snaps[0].value, snaps[0].date, change, invested)


def balance_for(session: Session, account: Account) -> AccountBalance:
    inv = account_values(session).get(account.id)
    return account_balance(account, _tx_stats(session, [account.id]).get(account.id), inv)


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
    return [account_balance(a, stats.get(a.id), inv.get(a.id)) for a in session.scalars(query)]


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
            Transaction.amount < 0,
        )
    )
    return int(total or 0)
