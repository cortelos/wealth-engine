"""Balances and totals for accounts.

Until transactions exist (Milestone 3), an account's current balance is its latest balance
snapshot, or its opening balance when no snapshot has been recorded.
"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.models import Account, Purpose


@dataclass
class AccountBalance:
    account: Account
    balance: int  # cents
    as_of: date | None
    change: int | None  # cents, vs the previous snapshot


def account_balance(account: Account) -> AccountBalance:
    snaps = account.snapshots  # newest first
    if not snaps:
        return AccountBalance(account, account.opening_balance, account.opened_on, None)
    change = snaps[0].value - snaps[1].value if len(snaps) > 1 else None
    return AccountBalance(account, snaps[0].value, snaps[0].date, change)


def list_balances(session: Session, include_archived: bool = False) -> list[AccountBalance]:
    query = (
        select(Account)
        .options(selectinload(Account.snapshots), selectinload(Account.institution))
        .order_by(Account.name)
    )
    if not include_archived:
        query = query.where(Account.archived.is_(False))
    return [account_balance(a) for a in session.scalars(query)]


@dataclass
class Totals:
    net_worth: int
    daily: int
    investments: int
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
    return Totals(
        net_worth=sum(b.balance for b in active),
        daily=daily,
        investments=investments,
        debts=debts,
        account_count=len(active),
    )
