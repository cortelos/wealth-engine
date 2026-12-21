"""Rent contracts: which bank line paid which month, the deposit, and who is late.

How a contract's lines are matched (refresh):

1. Candidates are money-in lines in a rent or deposit category (by role) that contain the
   contract's payer words, or, when it has none, that are tagged to its house; from the
   first payment date (else 15 days before the start) to 40 days after the end.
2. The deposit fills first. A line that is only deposit moves to the deposit category
   (Caução); a line that is deposit plus rent is split: the bank line keeps its id, import
   reference and the rent share, and a second line on the same day holds the deposit share.
   Deposit lines carry transfer_id "deposit-<bank line id>", so Spending, income and net
   rent leave them out, and a re-import still recognises the bank line.
3. Then each line pays the oldest unpaid month whose due date is at most 10 days after it
   (2× or 3× the rent pays that many months). Paid one month ahead: a month is due on the
   due day of the month before. A discounted payment still counts as paid.
4. Links you set by hand stay; the automatic ones are worked out again on each refresh.

Nothing here changes how much money is in an account: splits keep the bank line's total.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.models import (
    Category,
    Lease,
    LeaseMonth,
    LeasePayment,
    Transaction,
)
from wealth_engine.models.leases import DEPOSIT, DEPOSIT_RETURN, SKIP
from wealth_engine.services import categories as cats
from wealth_engine.services.properties import normalise

PREFIX = "deposit-"
KEPT = "deposit-kept-"  # notes of the two lines that turn a kept deposit into rent
SOURCE = "lease"
EARLY_DAYS = 10  # a payment can pay a month due up to this many days later
BEFORE_START = timedelta(days=15)  # without a first payment date: lines this early count
LATEST_EARLY = 40  # with nothing else open, a payment may pay a month due this much later
AFTER_END = timedelta(days=40)
MULTI = (2, 3, 4, 6, 12)  # transfers that pay several months at once
TOLERANCE = 0.05

PAID, NOT_OWED, DUE, LATE = "paid", "not_owed", "due", "late"


# ---- months --------------------------------------------------------------------------


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def add_months(key: str, n: int) -> str:
    y, m = int(key[:4]), int(key[5:7]) + n
    y += (m - 1) // 12
    m = (m - 1) % 12 + 1
    return f"{y:04d}-{m:02d}"


def _day_in(key: str, day: int) -> date:
    y, m = int(key[:4]), int(key[5:7])
    return date(y, m, min(day, calendar.monthrange(y, m)[1]))


def due_date(lease: Lease, month: str) -> date:
    """When a month's rent is due: the due day of the month before when paid ahead."""
    due = _day_in(add_months(month, -1) if lease.paid_ahead else month, lease.due_day)
    return max(due, lease.start)


def owed_months(lease: Lease, today: date) -> list[str]:
    """Months of the contract whose rent is due by today (plus the next one, if paid)."""
    first = month_key(lease.start)
    last = month_key(lease.end) if lease.end else None
    out, key = [], first
    while (last is None or key <= last) and due_date(lease, key) <= today + timedelta(days=31):
        out.append(key)
        key = add_months(key, 1)
    return out


# ---- the matching ----------------------------------------------------------------------


def _deposit_category(session: Session, near: Category | None) -> Category:
    """The Caução sub-category: one with the deposit role, else made next to the rent's."""
    found = [c for c in session.scalars(select(Category)) if cats.role_of(c) == cats.DEPOSIT]
    if found:
        same = [c for c in found if near is not None and c.parent_id == near.parent_id]
        return (same or found)[0]
    parent_id = near.parent_id if near is not None else None
    cat = Category(name=cats.DEPOSIT_NAME, parent_id=parent_id, role=cats.DEPOSIT)
    session.add(cat)
    session.flush()
    return cat


def _words(lease: Lease) -> list[str]:
    return normalise(lease.payer_words or "").split()


def _is_mine(lease: Lease, tx: Transaction, others: list[list[str]] = ()) -> bool:
    """A line is this contract's when it has its payer words; a line without bank text (or
    a contract without words) goes by the house, unless another contract's words are in it."""
    words = _words(lease)
    # lines you typed in have no bank text: their notes count instead
    raw = tx.description or (tx.notes if tx.source == "manual" else None)
    text = normalise(raw or "")
    if words and raw:  # old lines without bank text: by house only
        return all(w in text for w in words)
    if text and any(o and all(w in text for w in o) for o in others):
        return False  # another contract of the house names this payer
    return tx.property_id == lease.property_id


def window_start(lease: Lease) -> date:
    return lease.first_payment or (lease.start - BEFORE_START)


def candidates(session: Session, lease: Lease, money_in: bool = True) -> list[Transaction]:
    roles = cats.roles(session)
    wanted = [cid for cid, r in roles.items() if r in (cats.RENT, cats.DEPOSIT)]
    if not wanted:
        return []
    stmt = select(Transaction).where(
        Transaction.category_id.in_(wanted),
        Transaction.date >= window_start(lease),
        (Transaction.amount > 0) if money_in else (Transaction.amount < 0),
    )
    if lease.end:
        stmt = stmt.where(Transaction.date <= lease.end + AFTER_END)
    lines = session.scalars(stmt.order_by(Transaction.date, Transaction.id)).all()
    others = [
        normalise(o.payer_words or "").split()
        for o in session.scalars(
            select(Lease).where(Lease.property_id == lease.property_id, Lease.id != lease.id)
        )
    ]
    return [t for t in lines if _is_mine(lease, t, others) and not (t.notes or "").startswith(KEPT)]


def _taken_elsewhere(session: Session, lease: Lease) -> set[int]:
    """Lines another contract already counts (so two contracts never share a line)."""
    return set(
        session.scalars(
            select(LeasePayment.transaction_id).where(
                LeasePayment.lease_id != lease.id, LeasePayment.slot != SKIP
            )
        )
    )


def _mark_deposit(tx: Transaction, deposit_cat: Category, own_id: int) -> None:
    tx.category_id = deposit_cat.id
    tx.transfer_id = f"{PREFIX}{own_id}"


def _fill_deposit(session: Session, lease: Lease, lines: list[Transaction]) -> None:
    """Take the deposit from the contract's first money in, splitting a line if needed."""
    have = sum(p.amount for p in lease.links if p.slot == DEPOSIT)
    need = lease.deposit_amount - have
    if need <= 0:
        return
    linked = {p.transaction_id for p in lease.links}
    window_end = lease.start + timedelta(days=45)
    for tx in lines:
        if need <= 0 or tx.date > window_end:
            break
        if tx.id in linked or (tx.transfer_id and not tx.transfer_id.startswith(PREFIX)):
            continue
        deposit_cat = _deposit_category(session, tx.category)
        if tx.amount <= need:  # the whole line is deposit
            _mark_deposit(tx, deposit_cat, tx.id)
            piece = tx
        else:  # deposit + rent: split off the deposit share
            tx.amount -= need
            piece = Transaction(
                account_id=tx.account_id,
                date=tx.date,
                amount=need,
                category_id=deposit_cat.id,
                property_id=tx.property_id or lease.property_id,
                description=tx.description,
                notes=tx.notes,
                transfer_id=f"{PREFIX}{tx.id}",
                source=SOURCE,
            )
            session.add(piece)
            session.flush()
        lease.links.append(LeasePayment(transaction_id=piece.id, slot=DEPOSIT, amount=piece.amount))
        need -= piece.amount
        linked.add(piece.id)


def _months_for(lease: Lease, tx: Transaction, open_months: list[str]) -> list[str]:
    """Which unpaid months a payment pays (oldest first)."""
    if tx.date <= lease.start:  # paid at signing: the first months
        eligible = list(open_months)
    else:
        eligible = [m for m in open_months if due_date(lease, m) <= tx.date + timedelta(EARLY_DAYS)]
    if not eligible:  # paid well ahead: the next month, if it's due soon enough
        eligible = [
            m for m in open_months[:1] if due_date(lease, m) <= tx.date + timedelta(LATEST_EARLY)
        ]
    if not eligible:
        return []
    rent = lease.rent_for(eligible[0]) or 1
    count = 1
    for n in MULTI:
        if abs(tx.amount - n * rent) <= TOLERANCE * n * rent:
            count = n
            break
    if count > 1:  # a transfer for several months may pay ahead, beyond the early window
        later = [m for m in open_months if m not in eligible]
        eligible = eligible + later
    return eligible[:count]


def match(session: Session, lease: Lease, today: date | None = None) -> None:
    today = today or date.today()
    session.execute(
        delete(LeasePayment).where(
            LeasePayment.lease_id == lease.id,
            LeasePayment.manual.is_(False),
            LeasePayment.slot.not_in([DEPOSIT, DEPOSIT_RETURN, SKIP]),
        )
    )
    session.expire(lease, ["links"])
    taken = _taken_elsewhere(session, lease)
    lines = [t for t in candidates(session, lease) if t.id not in taken]
    _fill_deposit(session, lease, lines)
    _match_return(session, lease, taken)
    linked = {p.transaction_id for p in lease.links}
    not_owed = {m.month for m in lease.months if m.not_owed or m.paid_by_hand}
    paid = {p.slot for p in lease.links}
    months = owed_months(lease, max(today, *(t.date for t in lines)) if lines else today)
    open_months = [m for m in months if m not in not_owed and m not in paid]
    for tx in lines:
        if tx.id in linked or (tx.transfer_id and tx.transfer_id.startswith(PREFIX)):
            continue
        if tx.transfer_id:
            continue
        chosen = _months_for(lease, tx, open_months)
        for m in chosen:
            share = tx.amount // len(chosen)
            lease.links.append(LeasePayment(transaction_id=tx.id, slot=m, amount=share))
            open_months.remove(m)
    session.flush()


def _match_return(session: Session, lease: Lease, taken: set[int]) -> None:
    """Money out to the tenant around the end is the deposit coming back (needs payer words)."""
    if not lease.end or not _words(lease) or any(p.slot == DEPOSIT_RETURN for p in lease.links):
        return
    for tx in candidates(session, lease, money_in=False):
        if tx.id in taken or tx.date < lease.end - timedelta(days=30):
            continue
        if tx.transfer_id and not tx.transfer_id.startswith(PREFIX):
            continue
        _mark_deposit(tx, _deposit_category(session, tx.category), tx.id)
        lease.links.append(
            LeasePayment(transaction_id=tx.id, slot=DEPOSIT_RETURN, amount=tx.amount)
        )
        return


def refresh(session: Session, today: date | None = None) -> None:
    """Match every contract again (after an import, an edit or a contract change)."""
    for lease in session.scalars(select(Lease).options(selectinload(Lease.links))):
        match(session, lease, today)


# ---- by hand ---------------------------------------------------------------------------


def link(session: Session, lease: Lease, tx: Transaction, slot: str) -> None:
    """Link a line to a month (or the deposit) by hand. It moves off any other slot."""
    session.execute(delete(LeasePayment).where(LeasePayment.transaction_id == tx.id))
    if slot in (DEPOSIT, DEPOSIT_RETURN):
        _mark_deposit(tx, _deposit_category(session, tx.category), tx.id)
    session.add(
        LeasePayment(
            lease_id=lease.id, transaction_id=tx.id, slot=slot, amount=tx.amount, manual=True
        )
    )
    session.flush()
    session.expire(lease, ["links"])


def unlink(session: Session, lease: Lease, payment: LeasePayment) -> None:
    """Take a line off a contract. It is remembered as "not for this contract" (slot skip),
    so the automatic matching doesn't take it back; count_again() undoes that. A deposit
    line goes back to rent, and a split deposit share goes back into its bank line."""
    tx = payment.transaction
    if payment.slot in (DEPOSIT, DEPOSIT_RETURN) and (tx.transfer_id or "").startswith(PREFIX):
        own = tx.transfer_id[len(PREFIX) :]
        if own.isdigit() and int(own) != tx.id:  # a split share: join it back
            bank = session.get(Transaction, int(own))
            if bank is not None:
                bank.amount += tx.amount
                session.delete(payment)
                session.delete(tx)
                session.flush()
                tx = bank
                payment = None
        else:
            rent = next(
                (c for c in session.scalars(select(Category)) if cats.role_of(c) == cats.RENT),
                None,
            )
            tx.transfer_id = None
            tx.category_id = rent.id if rent else tx.category_id
    if payment is not None:
        session.delete(payment)
        session.flush()
    session.add(
        LeasePayment(lease_id=lease.id, transaction_id=tx.id, slot=SKIP, amount=0, manual=True)
    )
    session.flush()
    session.expire(lease, ["links"])


def count_again(session: Session, lease: Lease, payment: LeasePayment) -> None:
    if payment.slot == SKIP:
        session.delete(payment)
        session.flush()
        session.expire(lease, ["links"])


NOT_OWED_MARK, PAID_MARK = "not_owed", "paid"


def set_mark(session: Session, lease: Lease, month: str, kind: str | None, note: str | None):
    """Mark a month not owed, or paid without a bank line; kind None clears the mark."""
    row = next((m for m in lease.months if m.month == month), None)
    if kind in (NOT_OWED_MARK, PAID_MARK):
        if row is None:
            row = LeaseMonth(month=month)
            lease.months.append(row)
        row.not_owed = kind == NOT_OWED_MARK
        row.paid_by_hand = kind == PAID_MARK
        row.note = note or None
    elif row is not None:
        lease.months.remove(row)
    session.flush()


def set_not_owed(session: Session, lease: Lease, month: str, on: bool, note: str | None) -> None:
    set_mark(session, lease, month, NOT_OWED_MARK if on else None, note)


def paid_until(session: Session, lease: Lease, last: str, note: str | None) -> int:
    """Mark every unpaid month up to `last` as paid without a bank line. Returns how many."""
    st = status(session, lease)
    count = 0
    for m in st.months:
        if m.month <= last and m.state in (DUE, LATE):
            set_mark(session, lease, m.month, PAID_MARK, note)
            count += 1
    return count


# ---- what the pages show ---------------------------------------------------------------


@dataclass
class MonthStatus:
    month: str
    due: date
    rent: int
    state: str  # paid | not_owed | due | late
    days_late: int = 0
    paid: int = 0  # money linked to it
    payments: list[LeasePayment] = field(default_factory=list)
    note: str | None = None
    by_hand: bool = False  # paid without a bank line

    @property
    def difference(self) -> int:
        return self.paid - self.rent if self.state == PAID else 0


@dataclass
class Deposit:
    amount: int
    received: int
    returned: int  # positive cents given back
    kept: int
    ended: bool

    @property
    def to_return(self) -> int:
        if not self.ended:
            return 0
        return max(self.received - self.returned - self.kept, 0)

    @property
    def state(self) -> str:
        if self.received == 0:
            return "missing" if self.amount else "none"
        if not self.ended:
            return "held"
        if self.to_return:
            return "to_return"
        return "kept" if self.kept and not self.returned else "settled"


@dataclass
class Status:
    lease: Lease
    months: list[MonthStatus]
    deposit: Deposit
    unmatched: list[Transaction]
    skipped: list[LeasePayment] = field(default_factory=list)

    @property
    def late(self) -> list[MonthStatus]:
        return [m for m in self.months if m.state == LATE]

    @property
    def days_late(self) -> int:
        return max((m.days_late for m in self.late), default=0)

    @property
    def next_due(self) -> MonthStatus | None:
        return next((m for m in self.months if m.state == DUE), None)

    @property
    def paid_until(self) -> str | None:
        paid = [m.month for m in self.months if m.state in (PAID, NOT_OWED)]
        return paid[-1] if paid else None

    @property
    def active(self) -> bool:
        return self.lease.end is None or self.lease.end >= date.today()


def status(session: Session, lease: Lease, today: date | None = None) -> Status:
    today = today or date.today()
    by_slot: dict[str, list[LeasePayment]] = {}
    for p in lease.links:  # SKIP lines are in by_slot["skip"]: shown as "not counted"
        by_slot.setdefault(p.slot, []).append(p)
    marks = {m.month: m for m in lease.months}
    months = []
    for key in owed_months(lease, today):
        due = due_date(lease, key)
        pays = by_slot.get(key, [])
        mark = marks.get(key)
        if pays or (mark and mark.paid_by_hand):
            state, late = PAID, 0
        elif mark and mark.not_owed:
            state, late = NOT_OWED, 0
        elif today > due + timedelta(days=lease.grace_days):
            state, late = LATE, (today - due).days
        else:
            state, late = DUE, 0
        if not pays and state == DUE and due > today + timedelta(days=lease.grace_days + 20):
            continue  # next month, not paid yet and not due soon: leave it out
        months.append(
            MonthStatus(
                key,
                due,
                lease.rent_for(key),
                state,
                late,
                sum(p.amount for p in pays) if pays else lease.rent_for(key),
                pays,
                mark.note if mark else None,
                bool(mark and mark.paid_by_hand and not pays),
            )
        )
    deposit = Deposit(
        amount=lease.deposit_amount,
        received=sum(p.amount for p in by_slot.get(DEPOSIT, [])),
        returned=-sum(p.amount for p in by_slot.get(DEPOSIT_RETURN, [])),
        kept=lease.deposit_kept,
        ended=lease.end is not None and lease.end < today,
    )
    linked = {p.transaction_id for p in lease.links}
    taken = _taken_elsewhere(session, lease)
    unmatched = [
        t
        for t in candidates(session, lease)
        if t.id not in linked and t.id not in taken and not t.transfer_id
    ]
    skipped = [p for p in by_slot.get(SKIP, [])]
    return Status(lease, months, deposit, unmatched, skipped)


def all_status(session: Session, today: date | None = None) -> list[Status]:
    leases = session.scalars(
        select(Lease).options(
            selectinload(Lease.links).selectinload(LeasePayment.transaction),
            selectinload(Lease.rents),
            selectinload(Lease.months),
            selectinload(Lease.house),
        )
    ).all()
    out = [status(session, lease, today) for lease in leases]
    out.sort(key=lambda s: (not s.active, -s.days_late, s.lease.house.name, s.lease.start))
    return out


def held_deposits(statuses: list[Status]) -> int:
    return sum(max(s.deposit.received - s.deposit.returned - s.deposit.kept, 0) for s in statuses)


def apply_kept(session: Session, lease: Lease) -> None:
    """Deposit you kept is income: on the end date it moves from Caução to rent, with two
    lines on the same day that add up to zero (the bank balance doesn't change)."""
    tag = f"{KEPT}{lease.id}"
    for old in session.scalars(
        select(Transaction).where(Transaction.source == SOURCE, Transaction.notes == tag)
    ):
        session.delete(old)
    session.flush()
    if not lease.deposit_kept or not lease.end:
        return
    deposit_link = next((p for p in lease.links if p.slot == DEPOSIT), None)
    if deposit_link is None:
        return
    base = deposit_link.transaction
    rent = next(
        (c for c in session.scalars(select(Category)) if cats.role_of(c) == cats.RENT), None
    )
    common = dict(
        account_id=base.account_id,
        date=lease.end,
        property_id=lease.property_id,
        description=lease.deposit_note or None,
        source=SOURCE,
        notes=tag,
    )
    session.add(
        Transaction(
            amount=-lease.deposit_kept,
            category_id=base.category_id,
            transfer_id=tag[:36],
            **common,
        )
    )
    session.add(
        Transaction(amount=lease.deposit_kept, category_id=rent.id if rent else None, **common)
    )
    session.flush()
