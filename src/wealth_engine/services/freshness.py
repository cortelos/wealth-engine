"""When each account (and each held asset's price) was last updated, to flag what's out of date."""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from wealth_engine.i18n import gettext
from wealth_engine.models import (
    Account,
    AccountType,
    BalanceSnapshot,
    TrackingMode,
    Trade,
    Transaction,
)
from wealth_engine.services import loans
from wealth_engine.services.investments import book

# (green up to, yellow up to) in days; older is red. Everything is updated monthly.
MONTHLY = (35, 60)
# Backups run daily: the row only shows once the last good one is over 2 days old.
BACKUP = (2, 7)


@dataclass
class Freshness:
    name: str
    href: str
    last: date | None
    status: str  # "green" | "yellow" | "red"
    days: int | None


def _status(last: date | None, today: date, limits: tuple[int, int]) -> tuple[str, int | None]:
    if last is None:
        return "red", None
    days = max((today - last).days, 0)  # a date in the future counts as today
    if days <= limits[0]:
        return "green", days
    return ("yellow" if days <= limits[1] else "red"), days


def _max_dates(session: Session, model, column) -> dict[int, date]:
    rows = session.execute(select(model.account_id, func.max(column)).group_by(model.account_id))
    return {acc: d for acc, d in rows if d}


def freshness(session: Session, today: date) -> list[Freshness]:
    """Every open account plus every asset you hold, most overdue first. Houses are left out,
    and so are accounts valued by the assets they hold (their price rows cover them)."""
    tx = _max_dates(session, Transaction, Transaction.date)
    snaps = _max_dates(session, BalanceSnapshot, BalanceSnapshot.date)
    trades = _max_dates(session, Trade, Trade.date)
    inactive = set(session.scalars(select(Account.id).where(Account.inactive.is_(True))))
    held = {}
    holds_assets: set[int] = set()  # accounts whose value comes from asset prices
    for holding in book(session).holdings.values():
        if holding.lots and holding.quantity > 0 and holding.account_id not in inactive:
            held.setdefault(holding.asset.id, holding)
            holds_assets.add(holding.account_id)
            if holding.price:  # a price update also counts as updating the account holding it
                d = trades.get(holding.account_id)
                trades[holding.account_id] = max(d, holding.price.date) if d else holding.price.date
    # loans whose installment waits for that month's value (only once the split is on)
    waiting = (
        {p.loan.id for p in loans.payments(session) if p.state == loans.WAITING}
        if loans.enabled(session)
        else set()
    )
    rows: list[Freshness] = []
    for acc in session.scalars(select(Account).where(Account.archived.is_(False))):
        if acc.type in (AccountType.REAL_ESTATE, AccountType.HELD):  # rarely change: left out
            continue
        if acc.inactive:  # you marked it as not in use
            continue
        if acc.id in holds_assets and acc.tracking_mode != TrackingMode.BALANCE_ONLY:
            continue  # its "<asset> price" rows say it all; the same date would show twice
        if acc.type == AccountType.LOAN:  # its capital lines don't count: the value entered does
            dates = [snaps.get(acc.id)]
        else:
            dates = [tx.get(acc.id), snaps.get(acc.id), trades.get(acc.id)]
        dates.append(acc.checked_on)  # "Checked today" on the account page
        known = [d for d in dates if d] or ([acc.opened_on] if acc.opened_on else [])
        last = max(known, default=None)
        status, days = _status(last, today, MONTHLY)
        if acc.id in waiting and status == "green":
            status = "yellow"  # an installment can't be split until this month's value is in
        rows.append(Freshness(acc.name, f"/accounts/{acc.id}", last, status, days))
    for holding in held.values():
        last = holding.price.date if holding.price else None
        status, days = _status(last, today, MONTHLY)
        rows.append(
            Freshness(
                gettext("%(asset)s price", asset=holding.asset.name),
                f"/investments/assets/{holding.asset.id}",
                last,
                status,
                days,
            )
        )
    rows.sort(key=lambda r: (r.days is not None, -(r.days or 0), r.name.lower()))
    return rows


def backup_freshness(settings, today: date) -> Freshness | None:
    """A "Backup" row when the last good backup is more than 2 days old (or never made)."""
    from wealth_engine.services.backup import last_ok

    last = last_ok(settings)
    status, days = _status(last.date() if last else None, today, BACKUP)
    if status == "green":
        return None
    return Freshness(gettext("Backup"), "/backups", last.date() if last else None, status, days)
