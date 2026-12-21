"""Compare the bank's balance in an uploaded file with the app's, and find where they part.

Nothing is ever adjusted: this only explains a difference. The app's balance on a day is the
opening balance plus every transaction up to that day, plus the rows of this upload still to
review (they will count once approved). The bank's balance per day comes from the running
balance printed on each line of the file.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from wealth_engine.models import ImportBatch, RowStatus, StagedRow, Transaction


@dataclass
class DayGap:
    day: date
    bank: int
    app: int

    @property
    def diff(self) -> int:
        return self.bank - self.app


@dataclass
class Reconciliation:
    day: date
    bank: int
    app: int  # transactions in the app up to that day
    pending: int  # rows of this upload still to review, up to that day
    first_gap: DayGap | None = None  # the first day of the file where the two differ
    ignored: int = 0  # money in rows you ignored in this upload (not in the app)

    @property
    def diff(self) -> int:
        return self.bank - (self.app + self.pending)


def _app_balance(session: Session, account, day: date) -> int:
    total = session.scalar(
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.account_id == account.id, Transaction.date <= day
        )
    )
    started = account.opened_on is None or account.opened_on <= day
    return (account.opening_balance if started else 0) + int(total)


def _bank_end_of_day(rows: list[StagedRow]) -> int | None:
    """The bank's balance at the end of a day, from its lines' running balances.

    Files list lines in different orders, so the closing one is the balance that, minus the
    day's total, equals some line's balance before it (balance after − amount).
    """
    if any(r.balance_after is None for r in rows):
        return None
    day_total = sum(r.amount for r in rows)
    starts = {r.balance_after - r.amount for r in rows}
    ends = [r.balance_after for r in rows if r.balance_after - day_total in starts]
    return ends[0] if len(set(ends)) == 1 else None


def reconcile(session: Session, batch: ImportBatch) -> Reconciliation | None:
    account = batch.account
    if batch.bank_balance is None or batch.bank_balance_date is None or account.valued_by_hand:
        return None
    rows = sorted(batch.rows, key=lambda r: (r.date, r.id))
    pending = [r for r in rows if r.status == RowStatus.PENDING]

    def pending_upto(day: date) -> int:
        return sum(r.amount for r in pending if r.date <= day)

    day = batch.bank_balance_date
    result = Reconciliation(
        day=day,
        bank=batch.bank_balance,
        app=_app_balance(session, account, day),
        pending=pending_upto(day),
        ignored=sum(r.amount for r in rows if r.status == RowStatus.IGNORED),
    )
    by_day: dict[date, list[StagedRow]] = defaultdict(list)
    for r in rows:
        by_day[r.date].append(r)
    ends = {d: _bank_end_of_day(by_day[d]) for d in sorted(by_day)}
    if not _consistent(ends, by_day, batch):
        return result  # the file's running balances don't add up: no day-by-day check
    for d, bank in ends.items():
        app = _app_balance(session, account, d) + pending_upto(d)
        if bank != app:
            result.first_gap = DayGap(d, bank, app)
            break
    return result


def _consistent(ends: dict, by_day: dict, batch: ImportBatch) -> bool:
    """Each day's closing balance = the previous one + that day's lines, ending on the file's."""
    days = list(ends)
    if not days or any(ends[d] is None for d in days):
        return False
    for prev, d in zip(days, days[1:], strict=False):
        if ends[d] - ends[prev] != sum(r.amount for r in by_day[d]):
            return False
    return batch.bank_balance_date != days[-1] or ends[days[-1]] == batch.bank_balance
